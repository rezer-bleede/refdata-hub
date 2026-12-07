"""API token administration endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlmodel import Session, select

from ..database import get_session
from ..models import ApiToken
from ..schemas import ApiTokenCreate, ApiTokenCreated, ApiTokenRead, PrincipalRead
from ..services.audit import record_event
from ..services.auth import Principal, create_token_record, get_principal, normalize_scopes

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me", response_model=PrincipalRead)
def read_principal(principal: Principal = Depends(get_principal)) -> PrincipalRead:
    """Return the caller identity resolved from the bearer token."""

    return PrincipalRead(
        name=principal.name,
        actor_type=principal.actor_type,
        scopes=sorted(principal.scopes),
    )


@router.get("/tokens", response_model=list[ApiTokenRead])
def list_tokens(session: Session = Depends(get_session)) -> list[ApiToken]:
    return list(session.exec(select(ApiToken).order_by(ApiToken.name)).all())


@router.post(
    "/tokens", response_model=ApiTokenCreated, status_code=status.HTTP_201_CREATED
)
def create_token(
    payload: ApiTokenCreate,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> ApiTokenCreated:
    """Create a token. The plaintext value is returned exactly once."""

    try:
        scopes = normalize_scopes(payload.scopes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    existing = session.exec(select(ApiToken).where(ApiToken.name == payload.name)).first()
    if existing:
        raise HTTPException(status_code=409, detail="A token with that name already exists")

    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=payload.expires_days)
        if payload.expires_days
        else None
    )
    record, token = create_token_record(
        session,
        name=payload.name,
        actor_type=payload.actor_type,
        scopes=scopes,
        expires_at=expires_at,
    )
    record_event(
        session,
        principal,
        "auth.token.create",
        resource_type="api_token",
        resource_id=record.id,
        detail={"name": record.name, "actor_type": record.actor_type, "scopes": scopes},
    )
    return ApiTokenCreated(
        **ApiTokenRead.model_validate(record).model_dump(), token=token
    )


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(
    token_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
) -> Response:
    record = session.get(ApiToken, token_id)
    if not record:
        raise HTTPException(status_code=404, detail="API token not found")

    record.active = False
    session.add(record)
    session.commit()
    record_event(
        session,
        principal,
        "auth.token.revoke",
        resource_type="api_token",
        resource_id=record.id,
        detail={"name": record.name},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
