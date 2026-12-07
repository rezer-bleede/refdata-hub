"""Tests for token identity, audit, agent parity, and agent-grade API surfaces."""

from __future__ import annotations

import os
import sys
from typing import Any, Iterator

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
from api.app.models import (
    AuditEvent,
    CanonicalValue,
    SourceConnection,
    SystemConfig,
    ValueMapping,
)
from api.app.schemas import AgentToolCall
from api.app.services import agent as agent_service
from api.app.services.agent import AgentEngine
from api.app.services.auth import Principal, create_token_record, required_scope
from conftest import seed_test_data


def build_client(
    *,
    auth_mode: str = "off",
    agent_scopes: str = "read,write,propose",
) -> tuple[TestClient, Any, Settings]:
    settings = Settings(
        database_url="sqlite:///:memory:",
        match_threshold=0.55,
        auth_mode=auth_mode,
        agent_scopes=agent_scopes,
    )
    app = create_app(settings)
    engine = create_db_engine(settings)
    app.state.engine = engine
    init_db(engine, settings=settings)
    seed_test_data(engine)

    def session_override() -> Iterator[Session]:
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    return TestClient(app), engine, settings


def make_token(
    engine: Any,
    *,
    name: str,
    scopes: list[str],
    actor_type: str = "agent",
) -> str:
    with Session(engine) as session:
        _, token = create_token_record(
            session, name=name, actor_type=actor_type, scopes=scopes
        )
    return token


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class ScriptedLLM:
    def __init__(self, turns: list[tuple[AgentToolCall, str]]) -> None:
        self.turns = list(turns)

    def __call__(self, *args: Any) -> tuple[AgentToolCall, str]:
        return self.turns.pop(0)


def call(name: str, **arguments: Any) -> tuple[AgentToolCall, str]:
    return AgentToolCall(name=name, arguments=arguments), ""


def test_auth_off_allows_anonymous_with_all_scopes() -> None:
    client, _, _ = build_client()
    assert client.get("/api/config").status_code == 200

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["name"] == "anonymous"
    assert set(me.json()["scopes"]) == {"read", "write", "propose", "approve", "admin"}


def test_required_auth_enforces_token_scopes() -> None:
    client, engine, _ = build_client(auth_mode="required")

    assert client.get("/api/config").status_code == 401

    read_token = make_token(engine, name="reader", scopes=["read"])
    assert client.get("/api/config", headers=auth_header(read_token)).status_code == 200
    denied = client.post(
        "/api/reference/dimensions",
        headers=auth_header(read_token),
        json={"code": "denied", "label": "Denied"},
    )
    assert denied.status_code == 403

    admin_token = make_token(engine, name="admin", scopes=["admin"])
    created = client.post(
        "/api/reference/dimensions",
        headers=auth_header(admin_token),
        json={"code": "allowed", "label": "Allowed"},
    )
    assert created.status_code == 201

    me = client.get("/api/auth/me", headers=auth_header(admin_token)).json()
    assert me["name"] == "admin"
    assert me["scopes"] == ["admin"]


def test_config_update_is_attributed_in_audit_log() -> None:
    client, engine, _ = build_client(auth_mode="required")
    admin_token = make_token(engine, name="config-admin", scopes=["admin"])

    response = client.put(
        "/api/config",
        headers=auth_header(admin_token),
        json={"match_threshold": 0.88},
    )
    assert response.status_code == 200

    events = client.get(
        "/api/audit/events", headers=auth_header(admin_token)
    ).json()
    assert any(
        event["action"] == "config.update"
        and event["actor_id"] == "config-admin"
        and event["actor_type"] == "agent"
        for event in events
    )


def test_required_scope_mapping() -> None:
    assert required_scope("GET", "/api/reference/canonical") == "read"
    assert required_scope("POST", "/api/reference/canonical") == "write"
    assert required_scope("POST", "/api/mdm/source-records/1/approve") == "approve"
    assert required_scope("POST", "/api/mdm/records/1/merge") == "approve"
    assert required_scope("POST", "/api/agent/resume") == "approve"
    assert required_scope("POST", "/api/agent/harmonize") == "propose"
    assert required_scope("PUT", "/api/config") == "admin"
    assert required_scope("DELETE", "/api/reference/dimensions/x") == "admin"


def _pending_mapping(engine: Any) -> int:
    with Session(engine) as session:
        connection = session.exec(select(SourceConnection)).first()
        assert connection is not None
        canonical = session.exec(
            select(CanonicalValue).where(CanonicalValue.canonical_label == "Married")
        ).first()
        assert canonical is not None
        mapping = ValueMapping(
            source_connection_id=connection.id or 0,
            source_table="customers",
            source_field="marital",
            raw_value="Wed",
            canonical_id=canonical.id or 0,
            status="pending",
            confidence=0.5,
        )
        session.add(mapping)
        session.commit()
        session.refresh(mapping)
        return mapping.id or 0


def _run_agent(engine: Any, scopes: frozenset[str]) -> Any:
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        assert config is not None
        agent = AgentEngine(
            session=session,
            config=config,
            principal=Principal(
                name="test-agent", actor_type="agent", scopes=scopes
            ),
        )
        return agent.run("Wed", dimension="marital_status")


def test_agent_with_approve_scope_approves_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine, _ = build_client()
    mapping_id = _pending_mapping(engine)
    monkeypatch.setattr(
        agent_service,
        "request_llm_turn",
        ScriptedLLM(
            turns=[
                call("approve_mapping", mapping_id=mapping_id),
                call("finish", summary="Approved."),
            ]
        ),
    )

    result = _run_agent(
        engine,
        frozenset({"read", "write", "propose", "approve"}),
    )
    assert result.status == "completed"

    with Session(engine) as session:
        mapping = session.get(ValueMapping, mapping_id)
        assert mapping is not None
        assert mapping.status == "approved"
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == "mapping.approve")
        ).first()
        assert event is not None
        assert event.actor_id == "test-agent"
        assert event.run_id == result.thread_id


def test_agent_without_approve_scope_cannot_approve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, engine, _ = build_client()
    mapping_id = _pending_mapping(engine)
    monkeypatch.setattr(
        agent_service,
        "request_llm_turn",
        ScriptedLLM(
            turns=[
                call("approve_mapping", mapping_id=mapping_id),
                call("finish", summary="Blocked."),
            ]
        ),
    )

    result = _run_agent(engine, frozenset({"read", "write", "propose"}))
    assert result.status == "completed"
    assert any(
        "requires the 'approve' scope" in str(step.observation)
        for step in result.steps
    )

    with Session(engine) as session:
        mapping = session.get(ValueMapping, mapping_id)
        assert mapping is not None
        assert mapping.status == "pending"


def test_manifest_and_mcp_route_are_exposed() -> None:
    client, _, _ = build_client()

    manifest = client.get("/api/agent/manifest").json()
    assert manifest["mcp_url"] == "/mcp"
    assert manifest["auth_mode"] == "off"
    value_tools = {tool["name"] for tool in manifest["tools"]["values"]}
    mdm_tools = {tool["name"] for tool in manifest["tools"]["mdm"]}
    assert "approve_mapping" in value_tools
    assert "merge_master_records" in mdm_tools
    assert any(
        getattr(route, "path", "") == "/mcp" for route in client.app.routes
    )

    tools = client.get("/api/agent/tools").json()
    approve = next(tool for tool in tools if tool["name"] == "approve_mapping")
    assert approve["scope"] == "approve"


def test_json_bulk_imports() -> None:
    client, _, _ = build_client()

    canonical_payload = {
        "rows": [
            {
                "dimension": "marital_status",
                "canonical_label": "Widowed",
                "attributes": {"code": "W"},
            }
        ]
    }
    first = client.post(
        "/api/reference/canonical/import-json", json=canonical_payload
    )
    assert first.status_code == 201
    assert len(first.json()["created"]) == 1

    duplicate = client.post(
        "/api/reference/canonical/import-json", json=canonical_payload
    )
    assert duplicate.json()["duplicates"]

    updated = client.post(
        "/api/reference/canonical/import-json",
        json={**canonical_payload, "duplicate_strategy": "update"},
    )
    assert updated.json()["updated"]

    connection_id = client.get("/api/source/connections").json()[0]["id"]
    canonical_id = next(
        value["id"]
        for value in client.get("/api/reference/canonical").json()
        if value["canonical_label"] == "Married"
    )
    mapping_payload = {
        "default_connection_id": connection_id,
        "rows": [
            {
                "source_table": "customers",
                "source_field": "marital",
                "raw_value": "Wed",
                "canonical_id": canonical_id,
                "status": "approved",
            }
        ],
    }
    created = client.post(
        "/api/source/value-mappings/import-json", json=mapping_payload
    )
    assert created.status_code == 200
    assert created.json()["created"] == 1

    again = client.post(
        "/api/source/value-mappings/import-json", json=mapping_payload
    )
    assert again.json()["updated"] == 1


def test_mcp_lists_and_calls_tools() -> None:
    client, _, _ = build_client()
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }

    with client:
        response = client.post("/mcp", json=initialize, headers=headers)
        assert response.status_code == 200
        session_headers = {
            **headers,
            "mcp-session-id": response.headers["mcp-session-id"],
        }
        client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session_headers,
        )

        tools = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=session_headers,
        ).json()
        names = {tool["name"] for tool in tools["result"]["tools"]}
        assert "reference_list_canonical_values" in names
        assert "master_data_management_approve_source_record" in names

        called = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "reference_list_canonical_values",
                    "arguments": {},
                },
            },
            headers=session_headers,
        ).json()
        assert "canonical_label" in called["result"]["content"][0]["text"]
