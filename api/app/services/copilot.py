"""Ops copilot graph: read-only probes + approval-gated actions.

Collects evidence from dbt-Workbench, Dagu, and ClickHouse, asks the LLM to
diagnose, and pauses (LangGraph ``interrupt``) before any mutating action.
Targets are configured by environment:

- ``WORKBENCH_API_BASE`` (default ``http://localhost:8080``), ``WORKBENCH_API_TOKEN``
- ``DAGU_API_BASE``, ``DAGU_DAGS_PATH`` (default ``/api/v1/dags``),
  ``DAGU_TRIGGER_PATH_TEMPLATE`` (default ``/api/v1/dags/{target}/runs/dag-run``)
- ``CLICKHOUSE_URL``, ``CLICKHOUSE_DB`` (default ``property_intel_gold``)
"""

from __future__ import annotations

import json
import logging
import operator
import os
import uuid
from typing import Any, Annotated, Optional, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..models import SystemConfig
from ..schemas import CopilotResult
from .agent import AgentError, get_checkpointer, request_llm_turn

LOGGER = logging.getLogger(__name__)

COPILOT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "propose_action",
        "description": (
            "Propose a mutating operational action for human approval. "
            "Nothing executes until a reviewer approves."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": "cancel_workbench_run or trigger_dagu_dag.",
                },
                "target": {"type": "string", "description": "Run id or DAG name."},
                "reason": {"type": "string"},
            },
            "required": ["action", "target"],
        },
    },
    {
        "name": "finish",
        "description": "Finish with a concise diagnosis summary.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]

SYSTEM_POLICY = (
    "You are the PropIntel ops copilot. Diagnose using only the observations "
    "provided. Never invent run ids, DAG names, or table stats that are not in "
    "the observations. Prefer finish with a summary; use propose_action only "
    "for a concrete, safe operational action a human should approve."
)


def clickhouse_query(sql: str, database: Optional[str] = None) -> list[dict[str, Any]]:
    """Run a read query against ClickHouse over HTTP, JSONEachRow output."""

    base = os.environ.get("CLICKHOUSE_URL", "").strip().rstrip("/")
    if not base:
        raise RuntimeError("CLICKHOUSE_URL is not configured")
    params: dict[str, Any] = {"default_format": "JSONEachRow"}
    if database:
        params["database"] = database
    with httpx.Client(timeout=30.0) as client:
        response = client.post(f"{base}/", params=params, content=sql.encode())
        response.raise_for_status()
    return [
        json.loads(line)
        for line in response.text.splitlines()
        if line.strip()
    ]


def _trim(value: Any, depth: int = 0) -> Any:
    if depth > 3:
        return "..."
    if isinstance(value, dict):
        return {k: _trim(v, depth + 1) for k, v in list(value.items())[:12]}
    if isinstance(value, list):
        return [_trim(v, depth + 1) for v in value[:5]]
    if isinstance(value, str) and len(value) > 300:
        return value[:300] + "..."
    return value


class _CopilotState(TypedDict, total=False):
    question: str
    observations: dict[str, Any]
    status: str
    summary: Optional[str]
    error: Optional[str]
    pending_action: Optional[dict[str, Any]]
    proposals: Annotated[list[dict[str, Any]], operator.add]
    executed: Annotated[list[dict[str, Any]], operator.add]


class CopilotEngine:
    """Read-only diagnosis graph with approval-gated action execution."""

    def __init__(self, config: SystemConfig):
        self.config = config
        self._graph = self._build_graph()

    def _build_graph(self) -> Any:
        graph: StateGraph = StateGraph(_CopilotState)
        graph.add_node("collect", self._node_collect)
        graph.add_node("diagnose", self._node_diagnose)
        graph.add_node("approve", self._node_approve)
        graph.add_edge(START, "collect")
        graph.add_edge("collect", "diagnose")
        graph.add_conditional_edges(
            "diagnose",
            self._route_after_diagnose,
            {"approve": "approve", END: END},
        )
        graph.add_edge("approve", END)
        return graph.compile(checkpointer=get_checkpointer())

    @staticmethod
    def _route_after_diagnose(state: _CopilotState) -> str:
        if state.get("status") in {"completed", "error"}:
            return END
        return "approve" if state.get("pending_action") else END

    # -- probes ---------------------------------------------------------

    def _probe_workbench(self) -> dict[str, Any]:
        base = os.environ.get("WORKBENCH_API_BASE", "http://localhost:8080").rstrip("/")
        headers = {}
        token = os.environ.get("WORKBENCH_API_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            with httpx.Client(timeout=5.0, headers=headers) as client:
                response = client.get(
                    f"{base}/execution/runs", params={"page": 1, "pageSize": 5}
                )
            return {
                "ok": response.is_success,
                "status_code": response.status_code,
                "recent_runs": _trim(response.json()) if response.is_success else response.text[:300],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _probe_dagu(self) -> dict[str, Any]:
        base = os.environ.get("DAGU_API_BASE", "").strip().rstrip("/")
        if not base:
            return {"ok": False, "error": "DAGU_API_BASE is not configured"}
        path = os.environ.get("DAGU_DAGS_PATH", "/api/v1/dags")
        try:
            with httpx.Client(timeout=5.0) as client:
                response = client.get(f"{base}{path}")
            return {
                "ok": response.is_success,
                "status_code": response.status_code,
                "payload": _trim(response.json()) if response.is_success else response.text[:300],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _probe_clickhouse(self) -> dict[str, Any]:
        database = os.environ.get("CLICKHOUSE_DB", "property_intel_gold")
        try:
            tables = clickhouse_query(
                "SELECT name FROM system.tables WHERE database = currentDatabase() "
                "AND name NOT LIKE '\\_%' ORDER BY name",
                database=database,
            )
            names = [row["name"] for row in tables]
            counts: dict[str, Any] = {}
            for name in [n for n in names if n.startswith("fct_")][:5]:
                try:
                    rows = clickhouse_query(f'SELECT count() AS n FROM "{name}"', database=database)
                    counts[name] = rows[0]["n"] if rows else None
                except Exception as exc:  # per-table failure must not sink the probe
                    counts[name] = f"error: {exc}"
            return {"ok": True, "database": database, "tables": names, "fact_row_counts": counts}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # -- graph nodes ----------------------------------------------------

    def _node_collect(self, state: _CopilotState) -> dict[str, Any]:
        return {
            "observations": {
                "workbench": self._probe_workbench(),
                "dagu": self._probe_dagu(),
                "clickhouse": self._probe_clickhouse(),
            },
            "status": "running",
        }

    def _node_diagnose(self, state: _CopilotState) -> dict[str, Any]:
        messages = [
            {"role": "system", "content": SYSTEM_POLICY},
            {
                "role": "user",
                "content": (
                    f"Question: {state['question']}\n\nObservations:\n"
                    + json.dumps(state.get("observations", {}), default=str)[:8000]
                ),
            },
        ]
        try:
            call, content = request_llm_turn(self.config, messages, COPILOT_TOOLS)
        except AgentError as exc:
            return {"status": "error", "error": str(exc)}
        if call is None:
            failing = [
                name
                for name, obs in (state.get("observations") or {}).items()
                if not obs.get("ok")
            ]
            summary = (
                "No LLM diagnosis was available. Unreachable sources: "
                f"{', '.join(failing) or 'none'}. See observations for details."
            )
            return {"status": "completed", "summary": summary}
        if call.name == "propose_action":
            proposal = {
                "action": str(call.arguments.get("action") or ""),
                "target": str(call.arguments.get("target") or ""),
                "reason": str(call.arguments.get("reason") or content or ""),
            }
            return {
                "status": "running",
                "pending_action": proposal,
                "proposals": [proposal],
            }
        summary = str(call.arguments.get("summary") or content or "Diagnosis complete.")
        return {"status": "completed", "summary": summary}

    def _node_approve(self, state: _CopilotState) -> dict[str, Any]:
        proposal = state.get("pending_action") or {}
        decision = interrupt({"proposal": proposal})
        approved = (
            decision.get("approved", True) if isinstance(decision, dict) else bool(decision)
        )
        if approved:
            result = self._execute_action(
                str(proposal.get("action") or ""), str(proposal.get("target") or "")
            )
        else:
            result = "not approved by reviewer"
        entry = {**proposal, "result": result}
        return {
            "status": "completed",
            "summary": f"Action {proposal.get('action')} on {proposal.get('target')}: {result}",
            "executed": [entry],
            "pending_action": None,
        }

    def _execute_action(self, action: str, target: str) -> str:
        try:
            with httpx.Client(timeout=10.0) as client:
                if action == "cancel_workbench_run":
                    base = os.environ.get(
                        "WORKBENCH_API_BASE", "http://localhost:8080"
                    ).rstrip("/")
                    headers = {}
                    token = os.environ.get("WORKBENCH_API_TOKEN", "").strip()
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    response = client.post(
                        f"{base}/execution/runs/{target}/cancel", json={}, headers=headers
                    )
                elif action == "trigger_dagu_dag":
                    base = os.environ.get("DAGU_API_BASE", "").strip().rstrip("/")
                    if not base:
                        return "DAGU_API_BASE is not configured"
                    template = os.environ.get(
                        "DAGU_TRIGGER_PATH_TEMPLATE", "/api/v1/dags/{target}/runs/dag-run"
                    )
                    response = client.post(base + template.format(target=target))
                else:
                    return f"unknown action '{action}'"
            return f"HTTP {response.status_code}: {response.text[:200]}"
        except Exception as exc:
            return f"error: {exc}"

    # -- entry points -----------------------------------------------------

    def run(self, question: str) -> CopilotResult:
        thread_id = f"copilot-{uuid.uuid4().hex}"
        final = self._graph.invoke(
            {"question": question, "status": "running", "proposals": [], "executed": []},
            config={"configurable": {"thread_id": thread_id}, "recursion_limit": 20},
        )
        return self._result_from_state(final, thread_id)

    def resume(self, thread_id: str, approved: bool = True) -> CopilotResult:
        final = self._graph.invoke(
            Command(resume={"approved": approved}),
            config={"configurable": {"thread_id": thread_id}, "recursion_limit": 20},
        )
        return self._result_from_state(final, thread_id)

    @staticmethod
    def _result_from_state(state: dict[str, Any], thread_id: str) -> CopilotResult:
        interrupts = state.get("__interrupt__") or ()
        status = state.get("status") or "incomplete"
        pending: Optional[dict[str, Any]] = None
        if interrupts:
            status = "interrupted"
            value = getattr(interrupts[0], "value", None)
            pending = value if isinstance(value, dict) else {"value": value}
        elif status == "running":
            status = "incomplete"
        return CopilotResult(
            status=status,  # type: ignore[arg-type]
            summary=state.get("summary"),
            observations=state.get("observations") or {},
            proposals=state.get("proposals") or [],
            executed=state.get("executed") or [],
            error=state.get("error"),
            thread_id=thread_id,
            pending_interrupt=pending,
        )
