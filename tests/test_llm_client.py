"""Unit tests for the shared LLM model resolver and LLM access gate."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from api.app.services import auth
from api.app.services.auth import Principal, require_llm_access
from api.app.services.llm_client import DEFAULT_MODEL, _latest_from


def test_latest_from_prefers_newest_deepseek_flash_checkpoint() -> None:
    ids = [
        "deeprelay/deepseek-v4.1-flash",
        "deeprelay/deepseek-v4.1-flash-1017",
        "deeprelay/deepseek-v4.1-flash-1214",
        "deeprelay/qwen3.8-flash",
    ]
    assert _latest_from(ids) == "deeprelay/deepseek-v4.1-flash-1214"


def test_latest_from_prefers_higher_major_version() -> None:
    ids = ["deeprelay/deepseek-v4.1-flash-9999", "deeprelay/deepseek-v5-flash"]
    assert _latest_from(ids) == "deeprelay/deepseek-v5-flash"


def test_latest_from_falls_back_to_static_default() -> None:
    assert _latest_from([]) == DEFAULT_MODEL
    assert _latest_from(["deeprelay/qwen3.8-flash"]) == DEFAULT_MODEL


def _principal(token_id: int) -> Principal:
    return Principal(
        name="tester", actor_type="agent", scopes=frozenset({"propose"}), token_id=token_id
    )


def test_llm_access_rejects_anonymous() -> None:
    anonymous = Principal(name="anonymous", actor_type="human", scopes=auth.all_scopes())
    with pytest.raises(HTTPException) as exc:
        require_llm_access(anonymous)
    assert exc.value.status_code == 401


def test_llm_access_throttles_per_principal() -> None:
    auth._llm_hits.clear()
    principal = _principal(token_id=99)
    for _ in range(auth._LLM_LIMIT):
        assert require_llm_access(principal) is principal

    with pytest.raises(HTTPException) as exc:
        require_llm_access(principal)
    assert exc.value.status_code == 429

    # Another principal has its own bucket.
    assert require_llm_access(_principal(token_id=100)).token_id == 100
