"""Tests for LangGraph-backed approval, copilot, and analytics flows."""

from __future__ import annotations

import os
import sys
from typing import Any, Iterator, Optional

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("REFDATA_DATABASE_URL", "sqlite:///:memory:")

from api.app.config import Settings
from api.app.database import create_db_engine, get_session, init_db
from api.app.main import create_app
from api.app.models import CanonicalValue, RawValue, SystemConfig
from api.app.schemas import AgentToolCall
from api.app.services import agent as agent_service
from api.app.services import analytics_agent as analytics_service
from api.app.services import copilot as copilot_service
from api.app.services.agent import AgentEngine
from api.app.services.analytics_agent import AnalyticsEngine, validate_sql
from api.app.services.copilot import CopilotEngine
from conftest import seed_test_data


def build_test_client() -> tuple[TestClient, Any]:
    settings = Settings(database_url="sqlite:///:memory:", match_threshold=0.55)
    app = create_app(settings)
    engine = create_db_engine(settings)
    app.state.engine = engine
    init_db(engine, settings=settings)
    seed_test_data(engine)

    def session_override() -> Iterator[Session]:
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    return TestClient(app), engine


@pytest.fixture()
def engine_setup():
    settings = Settings(database_url="sqlite:///:memory:", match_threshold=0.55)
    engine = create_db_engine(settings)
    init_db(engine, settings=settings)
    seed_test_data(engine, include_source_connection=False)
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
    return engine, config


class ScriptedLLM:
    def __init__(self, turns: list[tuple[AgentToolCall, str]]) -> None:
        self.turns = list(turns)

    def __call__(self, *args: Any) -> tuple[AgentToolCall, str]:
        return self.turns.pop(0)


def call(name: str, **arguments: Any) -> tuple[AgentToolCall, str]:
    return AgentToolCall(name=name, arguments=arguments), ""


def test_approval_interrupt_pauses_then_resume_executes(
    engine_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, config = engine_setup
    monkeypatch.setenv("REFDATA_AGENT_APPROVAL", "on")
    with Session(engine) as session:
        single = session.exec(
            select(CanonicalValue).where(CanonicalValue.canonical_label == "Single")
        ).first()
        assert single is not None
        canonical_id = single.id

    monkeypatch.setattr(
        agent_service,
        "request_llm_turn",
        ScriptedLLM(
            turns=[
                call(
                    "propose_mapping",
                    raw_value="never married",
                    canonical_id=canonical_id,
                    confidence=0.9,
                ),
                call("finish", summary="Proposed Single."),
            ]
        ),
    )

    with Session(engine) as session:
        agent = AgentEngine(session=session, config=config)
        paused = agent.run("never married", dimension="marital_status")
        assert paused.status == "interrupted"
        assert paused.thread_id
        assert paused.pending_interrupt is not None
        assert paused.pending_interrupt["tool"] == "propose_mapping"
        assert paused.steps == []

        resumed = agent.resume(paused.thread_id or "", approved=True)

    assert resumed.status == "completed"
    assert [step.tool for step in resumed.steps] == ["propose_mapping", "finish"]
    with Session(engine) as session:
        created = session.exec(select(RawValue)).all()
        assert len(created) == 1
        assert created[0].status == "suggested"


def _stub_probes(engine: CopilotEngine) -> None:
    engine._probe_workbench = lambda: {"ok": True, "recent_runs": [{"id": 1, "status": "failed"}]}  # type: ignore[method-assign]
    engine._probe_dagu = lambda: {"ok": False, "error": "not configured"}  # type: ignore[method-assign]
    engine._probe_clickhouse = lambda: {"ok": True, "tables": ["fct_sale"]}  # type: ignore[method-assign]


def test_copilot_finish_diagnosis(
    engine_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, config = engine_setup
    monkeypatch.setattr(
        copilot_service,
        "request_llm_turn",
        ScriptedLLM([call("finish", summary="Workbench run 1 failed.")]),
    )
    copilot = CopilotEngine(config=config)
    _stub_probes(copilot)

    result = copilot.run("Why did the nightly run fail?")

    assert result.status == "completed"
    assert result.summary == "Workbench run 1 failed."
    assert result.observations["workbench"]["ok"] is True
    assert result.observations["dagu"]["ok"] is False


def test_copilot_proposal_interrupts_and_rejection_skips_execution(
    engine_setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, config = engine_setup
    monkeypatch.setattr(
        copilot_service,
        "request_llm_turn",
        ScriptedLLM(
            [
                call(
                    "propose_action",
                    action="cancel_workbench_run",
                    target="run-123",
                    reason="Stuck run.",
                )
            ]
        ),
    )
    copilot = CopilotEngine(config=config)
    _stub_probes(copilot)
    executed_calls: list[tuple[str, str]] = []
    copilot._execute_action = lambda action, target: executed_calls.append(  # type: ignore[method-assign]
        (action, target)
    ) or "done"

    paused = copilot.run("Cancel the stuck run if needed.")
    assert paused.status == "interrupted"
    assert paused.proposals[0]["action"] == "cancel_workbench_run"

    resumed = copilot.resume(paused.thread_id or "", approved=False)
    assert resumed.status == "completed"
    assert executed_calls == []
    assert resumed.executed[0]["result"] == "not approved by reviewer"


def test_analytics_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REFDATA_ANALYTICS_AGENT", raising=False)
    client, _ = build_test_client()

    response = client.post("/api/agent/analytics", json={"question": "Top areas?"})

    assert response.status_code == 403


def test_analytics_executes_validated_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REFDATA_ANALYTICS_AGENT", "on")
    monkeypatch.setattr(
        analytics_service,
        "request_llm_turn",
        ScriptedLLM(
            [
                call(
                    "run_sql",
                    sql="SELECT area_name FROM dim_area LIMIT 5",
                    summary="Sample areas.",
                )
            ]
        ),
    )
    monkeypatch.setattr(
        AnalyticsEngine,
        "_schema_hint",
        lambda self: ("dim_area(area_name:String)", {"dim_area"}),
    )
    monkeypatch.setattr(
        AnalyticsEngine,
        "_run_clickhouse",
        lambda self, sql: [{"area_name": "Marina"}],
    )
    client, _ = build_test_client()

    response = client.post(
        "/api/agent/analytics", json={"question": "List some areas."}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["rows"] == [{"area_name": "Marina"}]
    assert body["sql"].startswith("SELECT area_name FROM dim_area")


def test_validate_sql_rejects_writes_unknown_tables_and_multi_statements() -> None:
    allowed = {"dim_area", "fct_sale"}
    assert validate_sql("SELECT * FROM dim_area", allowed)[0] is True
    assert validate_sql("WITH x AS (SELECT * FROM fct_sale) SELECT * FROM x", allowed)[0] is True
    assert validate_sql("DELETE FROM dim_area", allowed)[0] is False
    assert validate_sql("SELECT * FROM dim_area; DROP TABLE dim_area", allowed)[0] is False
    assert validate_sql("SELECT * FROM secrets", allowed)[0] is False
    assert validate_sql("INSERT INTO dim_area SELECT * FROM fct_sale", allowed)[0] is False
