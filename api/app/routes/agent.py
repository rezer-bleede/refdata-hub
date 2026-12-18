"""Agentic harmonization endpoints."""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlmodel import Session, select

from ..database import get_session
from ..models import (
    AgentRun,
    Dimension,
    MasterEntity,
    SourceConnection,
    SourceRecord,
    SystemConfig,
)
from ..schemas import (
    AgentHarmonizeRequest,
    AgentResumeRequest,
    AgentRunRead,
    AgentRunResult,
    AgentToolInfo,
    AnalyticsRequest,
    AnalyticsResult,
    CopilotRequest,
    CopilotResult,
    MDMAgentRequest,
)
from ..services.agent import (
    AGENT_TOOLS,
    MDM_AGENT_TOOLS,
    AgentEngine,
    AgentSourceContext,
    agent_principal,
)
from ..services.auth import SCOPES, require_llm_access
from ..services.analytics_agent import AnalyticsEngine, analytics_enabled
from ..services.copilot import CopilotEngine

router = APIRouter(prefix="/agent", tags=["agent"])


def _get_config(session: Session) -> SystemConfig:
    config = session.exec(select(SystemConfig)).first()
    if not config:
        raise HTTPException(status_code=500, detail="System configuration missing")
    return config


@router.get("/tools", response_model=List[AgentToolInfo])
def list_agent_tools() -> List[AgentToolInfo]:
    """Expose the catalog of tools available to the harmonization agent."""

    return [
        AgentToolInfo(
            name=tool["name"],
            description=tool["description"],
            parameters=tool["parameters"],
            scope=tool.get("scope"),
        )
        for tool in AGENT_TOOLS
    ]


@router.get("/mdm/tools", response_model=List[AgentToolInfo])
def list_mdm_agent_tools() -> List[AgentToolInfo]:
    """List advisory tools available to the master-data agent."""

    return [
        AgentToolInfo(
            name=tool["name"],
            description=tool["description"],
            parameters=tool["parameters"],
            scope=tool.get("scope"),
        )
        for tool in MDM_AGENT_TOOLS
    ]


@router.post("/mdm/harmonize", response_model=AgentRunResult, dependencies=[Depends(require_llm_access)])
def harmonize_master_record(
    payload: MDMAgentRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentRunResult:
    """Run an LLM tool loop for a source-record crosswalk row."""

    source = session.get(SourceRecord, payload.source_record_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source record not found")
    if source.status == "approved":
        raise HTTPException(status_code=409, detail="Approved source records cannot be re-matched")
    if not session.exec(
        select(MasterEntity).where(MasterEntity.code == source.entity_code)
    ).first():
        raise HTTPException(status_code=404, detail="Master entity type not found")
    return AgentEngine(
        session=session,
        config=_get_config(session),
        principal=agent_principal(request.app.state.settings),
    ).run_master_record(source.id or 0, max_steps=payload.max_steps)


@router.post("/resume", response_model=AgentRunResult, dependencies=[Depends(require_llm_access)])
def resume_agent_run(
    payload: AgentResumeRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> AgentRunResult:
    """Resume a harmonization run paused at a reviewer-approval interrupt."""

    return AgentEngine(
        session=session,
        config=_get_config(session),
        principal=agent_principal(request.app.state.settings),
    ).resume(payload.thread_id, approved=payload.approved)


@router.post("/copilot", response_model=CopilotResult, dependencies=[Depends(require_llm_access)])
def ops_copilot(
    payload: CopilotRequest, session: Session = Depends(get_session)
) -> CopilotResult:
    """Diagnose ops state from Workbench/Dagu/ClickHouse probes (read-only
    unless a proposed action is approved via /agent/copilot/resume)."""

    return CopilotEngine(config=_get_config(session)).run(payload.question)


@router.post("/copilot/resume", response_model=CopilotResult, dependencies=[Depends(require_llm_access)])
def resume_copilot(
    payload: AgentResumeRequest, session: Session = Depends(get_session)
) -> CopilotResult:
    """Approve or reject a copilot action proposed in an interrupted run."""

    return CopilotEngine(config=_get_config(session)).resume(
        payload.thread_id, approved=payload.approved
    )


@router.post("/analytics", response_model=AnalyticsResult, dependencies=[Depends(require_llm_access)])
def analytics_chat(
    payload: AnalyticsRequest, session: Session = Depends(get_session)
) -> AnalyticsResult:
    """Natural-language query over the gold schema (flag-gated, read-only)."""

    if not analytics_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Analytics agent is disabled (set REFDATA_ANALYTICS_AGENT=on).",
        )
    return AnalyticsEngine(config=_get_config(session)).run(payload.question)


@router.post("/harmonize", response_model=List[AgentRunResult], dependencies=[Depends(require_llm_access)])
def harmonize_values(
    payload: AgentHarmonizeRequest,
    request: Request,
    session: Session = Depends(get_session),
) -> List[AgentRunResult]:
    """Run the advisory harmonization agent over one or more raw values."""

    candidates: List[str] = []
    if payload.raw_text:
        candidates.append(payload.raw_text)
    candidates.extend(payload.values)

    values: list[str] = []
    for candidate in candidates:
        text = (candidate or "").strip()
        if text and text not in values:
            values.append(text)

    if not values:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide 'raw_text' or at least one entry in 'values'.",
        )

    config = _get_config(session)

    if payload.dimension:
        exists = session.exec(
            select(Dimension).where(Dimension.code == payload.dimension)
        ).first()
        if not exists:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dimension '{payload.dimension}' does not exist.",
            )

    source_context = _resolve_source_context(session, payload)

    engine = AgentEngine(
        session=session,
        config=config,
        principal=agent_principal(request.app.state.settings),
    )
    return [
        engine.run(
            value,
            dimension=payload.dimension,
            max_steps=payload.max_steps,
            source_context=source_context,
        )
        for value in values
    ]


def _resolve_source_context(
    session: Session, payload: AgentHarmonizeRequest
) -> AgentSourceContext | None:
    provided = [
        payload.source_connection_id is not None,
        bool(payload.source_table),
        bool(payload.source_field),
    ]
    if not any(provided):
        return None
    if not all(provided):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "source_connection_id, source_table, and source_field must be "
                "provided together."
            ),
        )

    connection = session.get(SourceConnection, payload.source_connection_id)
    if not connection:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found"
        )

    return AgentSourceContext(
        source_connection_id=payload.source_connection_id or 0,
        source_table=payload.source_table or "",
        source_field=payload.source_field or "",
    )


@router.get("/manifest")
def agent_manifest(
    request: Request, session: Session = Depends(get_session)
) -> dict:
    """Machine-readable capability description for external agents."""

    settings = request.app.state.settings
    principal = agent_principal(settings)
    return {
        "name": "RefData Hub",
        "version": "0.1.0",
        "auth_mode": settings.auth_mode,
        "scopes": sorted(SCOPES),
        "mcp_url": "/mcp",
        "openapi_url": "/openapi.json",
        "agent": {
            "name": principal.name,
            "scopes": sorted(principal.scopes),
        },
        "tools": {
            "values": [
                {
                    "name": tool["name"],
                    "scope": tool.get("scope"),
                    "description": tool["description"],
                }
                for tool in AGENT_TOOLS
            ],
            "mdm": [
                {
                    "name": tool["name"],
                    "scope": tool.get("scope"),
                    "description": tool["description"],
                }
                for tool in MDM_AGENT_TOOLS
            ],
        },
    }


@router.get("/runs", response_model=List[AgentRunRead])
def list_agent_runs(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
) -> List[AgentRun]:
    query = (
        select(AgentRun)
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(session.exec(query).all())


@router.get("/runs/{thread_id}", response_model=AgentRunRead)
def get_agent_run(
    thread_id: str, session: Session = Depends(get_session)
) -> AgentRun:
    run = session.exec(
        select(AgentRun).where(AgentRun.thread_id == thread_id)
    ).first()
    if not run:
        raise HTTPException(status_code=404, detail="Agent run not found")
    return run
