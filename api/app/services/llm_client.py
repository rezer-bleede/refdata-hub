"""One OpenAI-compatible LLM client for the RefData Hub agents.

Every caller (agent tool loop, semantic matcher) goes through this module, so
the endpoint is configured in exactly one place. Resolution order:

1. app-specific env: ``REFDATA_LLM_API_BASE`` / ``REFDATA_LLM_API_KEY`` /
   ``REFDATA_LLM_MODEL``
2. the shared platform contract: ``LLM_API_BASE_URL`` / ``LLM_API_KEY`` /
   ``LLM_MODEL``
3. the persisted ``SystemConfig`` row (Settings UI)
4. the newest deepseek-flash checkpoint advertised by ``GET /models``
   (cached for an hour; static fallback if the probe fails)

The shared contract sits above the persisted row so a deployment-wide env
change is not shadowed by an old default stored in the database. Any explicit
model value (env or Settings) pins that checkpoint; leave it unset to follow
new checkpoints automatically.

DeepRelay is OpenAI-compatible and accepts modern ``tools`` / ``tool_calls``;
it rejects the legacy ``functions`` / ``function_call`` parameters, so this
client always speaks the modern shape.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from typing import Any, Optional

import httpx

LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.deeprelay.ai/v1"
DEFAULT_MODEL = "deeprelay/deepseek-v4.1-flash-1214"
DEFAULT_TIMEOUT_SECONDS = 60.0

_MODEL_TTL_SECONDS = 3600
_MODEL_CACHE: dict[str, tuple[str, float]] = {}


def _model_rank(model_id: str) -> tuple[tuple[int, ...], int]:
    """Order deepseek-flash ids: version first, then checkpoint suffix."""
    name = model_id.rsplit("/", 1)[-1]
    version = re.search(r"-v(\d+(?:\.\d+)*)-flash", name)
    checkpoint = re.search(r"-(\d+)$", name)
    return (
        tuple(int(part) for part in version.group(1).split(".")) if version else (),
        int(checkpoint.group(1)) if checkpoint else 0,
    )


def _latest_from(ids: list[str]) -> str:
    """Newest deepseek-flash checkpoint among advertised ids."""
    candidates = [
        model_id
        for model_id in ids
        if model_id.split("/")[-1].startswith("deepseek-") and "-flash" in model_id
    ]
    return max(candidates, key=_model_rank, default=DEFAULT_MODEL)


def latest_model(base_url: str, api_key: str) -> str:
    """Resolve the newest advertised deepseek-flash checkpoint, cached for 1h.

    Falls back to DEFAULT_MODEL on any failure so callers always get a usable
    id; set an explicit model env var to pin a checkpoint instead.
    """
    cached = _MODEL_CACHE.get(base_url)
    if cached and cached[1] > time.monotonic():
        return cached[0]

    model = DEFAULT_MODEL
    if api_key:
        try:
            request = urllib.request.Request(
                f"{base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read() or b"{}")
            entries = payload.get("data") if isinstance(payload, dict) else payload
            ids = [
                str(entry["id"])
                for entry in entries or []
                if isinstance(entry, dict) and entry.get("id") and entry.get("modality", "chat") == "chat"
            ]
            model = _latest_from(ids)
        except Exception:  # ponytail: any probe failure keeps the static fallback
            pass

    # ponytail: failures cached for the TTL too; retrying a 5s timeout per call is worse.
    _MODEL_CACHE[base_url] = (model, time.monotonic() + _MODEL_TTL_SECONDS)
    return model


def _config_value(config: Any, name: str) -> Optional[str]:
    value = getattr(config, name, None) if config is not None else None
    return str(value).strip() if value else None


def resolve_endpoint(config: Any = None) -> tuple[str, Optional[str], str]:
    """Return (base_url, api_key, model) for the current configuration."""

    base = (
        os.environ.get("REFDATA_LLM_API_BASE")
        or os.environ.get("LLM_API_BASE_URL")
        or _config_value(config, "llm_api_base")
        or DEFAULT_BASE_URL
    ).rstrip("/")
    key = (
        os.environ.get("REFDATA_LLM_API_KEY")
        or os.environ.get("LLM_API_KEY")
        or _config_value(config, "llm_api_key")
    )
    model = (
        os.environ.get("REFDATA_LLM_MODEL")
        or os.environ.get("LLM_MODEL")
        or _config_value(config, "llm_model")
        or latest_model(base, key or "")
    )
    return base, key, model


def chat_completion(
    *,
    messages: list[dict[str, Any]],
    tools: Optional[list[dict[str, Any]]] = None,
    tool_choice: str = "auto",
    config: Any = None,
    model: Optional[str] = None,
    temperature: float = 0.0,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Send one chat completion and return the assistant message.

    Raises ``RuntimeError`` when no key is configured and ``httpx.HTTPError``
    for transport/status failures; callers decide whether to fall back.
    """

    base, key, default_model = resolve_endpoint(config)
    if not key:
        raise RuntimeError("LLM API key is not configured")

    payload: dict[str, Any] = {
        "model": model or default_model,
        "messages": messages,
        "temperature": temperature,
    }
    if tools:
        # Tool catalogs in this repo use the flat {"name", "description",
        # "parameters"} shape; the chat API wants {"type": "function", ...}.
        payload["tools"] = [
            tool if "function" in tool else {"type": "function", "function": tool}
            for tool in tools
        ]
        payload["tool_choice"] = tool_choice

    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        data = response.json()

    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("LLM response contained no choices")
    return choices[0].get("message") or {}
