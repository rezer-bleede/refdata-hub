"""Tests for the shared OpenAI-compatible LLM client."""

from __future__ import annotations

import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api.app.models import SystemConfig
from api.app.services import agent as agent_service
from api.app.services import llm_client


def _config(**overrides) -> SystemConfig:
    values = {
        "llm_api_base": "http://config.example/v1",
        "llm_model": "config-model",
        "llm_api_key": "config-key",
    }
    values.update(overrides)
    return SystemConfig(**values)


def test_resolution_prefers_app_env_then_shared_then_config(monkeypatch):
    for name in ("REFDATA_LLM_API_BASE", "REFDATA_LLM_API_KEY", "REFDATA_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("LLM_API_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)

    assert llm_client.resolve_endpoint(_config()) == (
        "http://config.example/v1",
        "config-key",
        "config-model",
    )

    monkeypatch.setenv("LLM_API_BASE_URL", "http://shared.example/v1")
    monkeypatch.setenv("LLM_API_KEY", "shared-key")
    monkeypatch.setenv("LLM_MODEL", "shared-model")
    assert llm_client.resolve_endpoint(_config()) == (
        "http://shared.example/v1",
        "shared-key",
        "shared-model",
    )

    monkeypatch.setenv("REFDATA_LLM_API_BASE", "http://app.example/v1/")
    assert llm_client.resolve_endpoint(_config())[0] == "http://app.example/v1"


def test_resolution_falls_back_to_shared_contract(monkeypatch):
    monkeypatch.setenv("LLM_API_BASE_URL", "http://shared.example/v1")
    monkeypatch.setenv("LLM_API_KEY", "shared-key")
    monkeypatch.setenv("LLM_MODEL", "shared-model")
    for name in ("REFDATA_LLM_API_BASE", "REFDATA_LLM_API_KEY", "REFDATA_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)

    assert llm_client.resolve_endpoint(_config(llm_api_base=None, llm_model=None, llm_api_key=None)) == (
        "http://shared.example/v1",
        "shared-key",
        "shared-model",
    )


def test_chat_completion_sends_modern_tools(monkeypatch):
    captured: dict = {}

    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {"function": {"name": "rank_matches", "arguments": "{}"}}
                            ],
                        }
                    }
                ]
            }

    class Client:
        def __init__(self, timeout):  # noqa: ARG002 - signature mirrors httpx
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured.update(url=url, headers=headers, json=json)
            return Response()

    monkeypatch.setattr(llm_client.httpx, "Client", Client)

    message = llm_client.chat_completion(
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "rank_matches"}}],
        config=_config(),
    )

    assert captured["url"] == "http://config.example/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer config-key"
    assert captured["json"]["tools"]
    assert "functions" not in captured["json"]
    assert message["tool_calls"][0]["function"]["name"] == "rank_matches"


def test_online_turn_parses_modern_tool_calls(monkeypatch):
    monkeypatch.setattr(
        llm_client,
        "chat_completion",
        lambda **_kwargs: {
            "content": "",
            "tool_calls": [
                {"function": {"name": "list_dimensions", "arguments": "{}"}}
            ],
        },
    )

    call, content = agent_service._request_online_turn(
        _config(), [{"role": "user", "content": "hi"}]
    )

    assert content == ""
    assert call is not None
    assert call.name == "list_dimensions"
