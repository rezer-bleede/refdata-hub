"""Attributed audit trail for API decisions."""

from __future__ import annotations

from typing import Any, Optional

from sqlmodel import Session

from ..models import AuditEvent
from .auth import Principal


def record_event(
    session: Session,
    principal: Principal,
    action: str,
    *,
    resource_type: Optional[str] = None,
    resource_id: Optional[int | str] = None,
    detail: Optional[dict[str, Any]] = None,
    run_id: Optional[str] = None,
    commit: bool = True,
) -> AuditEvent:
    """Append an audit event for a decision made by ``principal``."""

    event = AuditEvent(
        actor_type=principal.actor_type,
        actor_id=principal.name,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        detail=detail or {},
        run_id=run_id,
    )
    session.add(event)
    if commit:
        session.commit()
        session.refresh(event)
    return event
