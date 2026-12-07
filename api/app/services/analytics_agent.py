"""Flag-gated natural-language analytics over the ClickHouse gold schema.

Disabled unless ``REFDATA_ANALYTICS_AGENT`` is on. When enabled, the LLM
proposes SQL through a tool; the SQL is validated (single read-only SELECT,
gold tables only) before execution against ClickHouse with ``readonly=1``
and row/time caps. There is no path from model output to DDL/DML.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from ..models import SystemConfig
from ..schemas import AnalyticsResult
from .agent import AgentError, get_checkpointer, request_llm_turn
from .copilot import clickhouse_query

LOGGER = logging.getLogger(__name__)

ANALYTICS_TOOLS: list[dict[str, Any]] = [
    {
        "name": "run_sql",
        "description": "Run one read-only SELECT against the gold schema.",
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "summary": {"type": "string", "description": "What the query answers."},
            },
            "required": ["sql"],
        },
    },
    {
        "name": "finish",
        "description": "Finish without (more) SQL and summarise.",
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]

SYSTEM_POLICY = (
    "You answer questions with ONE read-only SELECT over the gold schema "
    "listed in the user message. Use only those tables/columns. Aggregate "
    "where it helps. Never use DDL/DML, subqueries against system tables, "
    "or functions that read files/URLs. Call run_sql with the query, or "
    "finish if the schema cannot answer the question."
)

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|attach|detach|optimize|"
    r"system|kill|grant|revoke|rename|use|set|outfile|url|remote|file|mongodb|"
    r"mysql|postgresql|sqlite|hdfs|s3)\b",
    re.IGNORECASE,
)
_TABLE_REF = re.compile(
    r'\b(?:from|join)\s+(?:`?([a-zA-Z_][\w]*)`?\.)?`?([a-zA-Z_][\w]*)`?',
    re.IGNORECASE,
)


def analytics_enabled() -> bool:
    return os.environ.get("REFDATA_ANALYTICS_AGENT", "").strip().lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


def validate_sql(sql: str, allowed_tables: set[str]) -> tuple[bool, str]:
    """Allow exactly one SELECT/WITH whose tables are all in the gold schema."""

    cleaned = re.sub(r"'(?:[^']|'')*'", "''", sql or "")
    statement = cleaned.strip().rstrip(";").strip()
    if not statement:
        return False, "empty SQL"
    if ";" in statement:
        return False, "only a single statement is allowed"
    if not re.match(r"(select|with)\b", statement, re.IGNORECASE):
        return False, "only SELECT/WITH queries are allowed"
    if _FORBIDDEN.search(statement):
        return False, "forbidden keyword in SQL"
    refs = {m.group(2).lower() for m in _TABLE_REF.finditer(statement)}
    if not refs:
        return False, "no table reference found"
    cte_names = {
        m.group(1).lower()
        for m in re.finditer(
            r"\b(?:with|,)\s+`?([a-zA-Z_][\w]*)`?\s+as\s*\(", statement, re.IGNORECASE
        )
    }
    unknown = refs - {t.lower() for t in allowed_tables} - cte_names
    if unknown:
        return False, f"tables not in gold schema: {', '.join(sorted(unknown))}"
    return True, ""


class _AnalyticsState(TypedDict, total=False):
    question: str
    schema_hint: str
    tables: list[str]
    attempts: int
    max_attempts: int
    status: str
    summary: Optional[str]
    sql: Optional[str]
    candidate_sql: Optional[str]
    candidate_summary: Optional[str]
    rows: list[dict[str, Any]]
    error: Optional[str]


class AnalyticsEngine:
    def __init__(self, config: SystemConfig):
        self.config = config
        self._graph = self._build_graph()

    def _build_graph(self) -> Any:
        graph: StateGraph = StateGraph(_AnalyticsState)
        graph.add_node("schema", self._node_schema)
        graph.add_node("propose", self._node_propose)
        graph.add_node("execute", self._node_execute)
        graph.add_edge(START, "schema")
        graph.add_edge("schema", "propose")
        graph.add_conditional_edges(
            "propose",
            self._route_after_propose,
            {"execute": "execute", "propose": "propose", END: END},
        )
        graph.add_conditional_edges(
            "execute",
            self._route_after_execute,
            {"propose": "propose", END: END},
        )
        return graph.compile(checkpointer=get_checkpointer())

    def _schema_hint(self) -> tuple[str, set[str]]:
        database = os.environ.get("CLICKHOUSE_DB", "property_intel_gold")
        tables = {
            row["name"]
            for row in clickhouse_query(
                "SELECT name FROM system.tables WHERE database = currentDatabase() "
                "AND name NOT LIKE '\\_%' ORDER BY name",
                database=database,
            )
        }
        columns = clickhouse_query(
            "SELECT table, name, type FROM system.columns "
            "WHERE database = currentDatabase() ORDER BY table, position LIMIT 300",
            database=database,
        )
        grouped: dict[str, list[str]] = {}
        for col in columns:
            grouped.setdefault(col["table"], []).append(f"{col['name']}:{col['type']}")
        hint = "\n".join(
            f"{table}({', '.join(cols)})" for table, cols in sorted(grouped.items())
        )
        return hint, tables

    def _run_clickhouse(self, sql: str) -> list[dict[str, Any]]:
        database = os.environ.get("CLICKHOUSE_DB", "property_intel_gold")
        bounded = (
            sql.strip().rstrip(";").strip()
            + " SETTINGS readonly=1, max_result_rows=200, max_execution_time=30"
        )
        return clickhouse_query(bounded, database=database)

    @staticmethod
    def _route_after_propose(state: _AnalyticsState) -> str:
        if state.get("status") in {"completed", "error"}:
            return END
        if state.get("candidate_sql"):
            return "execute"
        if state.get("attempts", 0) >= state.get("max_attempts", 3):
            return END
        return "propose"

    @staticmethod
    def _route_after_execute(state: _AnalyticsState) -> str:
        if state.get("status") == "completed":
            return END
        if state.get("attempts", 0) >= state.get("max_attempts", 3):
            return END
        return "propose"

    def _node_schema(self, state: _AnalyticsState) -> dict[str, Any]:
        try:
            hint, tables = self._schema_hint()
            return {"schema_hint": hint, "tables": sorted(tables), "status": "running"}
        except Exception as exc:
            return {
                "status": "error",
                "error": f"Could not load gold schema: {exc}",
                "schema_hint": "",
                "tables": [],
            }

    def _node_propose(self, state: _AnalyticsState) -> dict[str, Any]:
        attempts = state.get("attempts", 0) + 1
        feedback = state.get("error") or ""
        messages = [
            {"role": "system", "content": SYSTEM_POLICY},
            {
                "role": "user",
                "content": (
                    f"Question: {state['question']}\n\nGold schema:\n"
                    f"{state.get('schema_hint') or '(unavailable)'}\n"
                    + (f"\nPrevious attempt failed: {feedback}\nFix the query." if feedback else "")
                ),
            },
        ]
        try:
            call, content = request_llm_turn(self.config, messages, ANALYTICS_TOOLS)
        except AgentError as exc:
            return {"attempts": attempts, "status": "error", "error": str(exc)}
        if call is None:
            return {
                "attempts": attempts,
                "status": "running",
                "error": "Reply with a run_sql tool call containing one SELECT, or finish.",
            }
        if call.name == "finish":
            return {
                "attempts": attempts,
                "status": "completed",
                "summary": str(call.arguments.get("summary") or content or "Done."),
                "error": None,
            }
        if call.name == "run_sql":
            return {
                "attempts": attempts,
                "status": "running",
                "candidate_sql": str(call.arguments.get("sql") or ""),
                "candidate_summary": str(call.arguments.get("summary") or ""),
                "error": None,
            }
        return {
            "attempts": attempts,
            "status": "running",
            "error": f"Unknown tool '{call.name}'. Use run_sql or finish.",
        }

    def _node_execute(self, state: _AnalyticsState) -> dict[str, Any]:
        sql = state.get("candidate_sql") or ""
        ok, reason = validate_sql(sql, set(state.get("tables") or []))
        if not ok:
            return {"status": "running", "candidate_sql": None, "error": f"SQL rejected: {reason}"}
        try:
            rows = self._run_clickhouse(sql)
        except Exception as exc:
            return {
                "status": "running",
                "candidate_sql": None,
                "error": f"ClickHouse execution failed: {exc}",
            }
        summary = state.get("candidate_summary") or f"Query returned {len(rows)} row(s)."
        return {
            "status": "completed",
            "sql": sql,
            "rows": rows[:200],
            "summary": summary,
            "candidate_sql": None,
            "error": None,
        }

    def run(self, question: str, max_steps: int = 3) -> AnalyticsResult:
        final = self._graph.invoke(
            {
                "question": question,
                "attempts": 0,
                "max_attempts": max(1, min(max_steps, 5)),
                "status": "running",
                "rows": [],
            },
            config={
                "configurable": {"thread_id": f"analytics-{uuid.uuid4().hex}"},
                "recursion_limit": 30,
            },
        )
        status = final.get("status") or "incomplete"
        if status == "running":
            status = "incomplete"
        return AnalyticsResult(
            status=status,  # type: ignore[arg-type]
            summary=final.get("summary"),
            sql=final.get("sql"),
            rows=final.get("rows") or [],
            error=final.get("error"),
        )
