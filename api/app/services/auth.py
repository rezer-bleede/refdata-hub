"""API token identity, scopes, and access enforcement."""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session, select

from ..config import Settings
from ..database import get_session
from ..models import ApiToken

SCOPES: tuple[str, ...] = ("read", "write", "propose", "approve", "admin")
TOKEN_PREFIX = "rdh_"

# Broader scopes imply the narrower capabilities they depend on.
_SCOPE_IMPLIES: dict[str, frozenset[str]] = {
    "read": frozenset({"read"}),
    "write": frozenset({"read", "write"}),
    "propose": frozenset({"read", "propose"}),
    "approve": frozenset({"read", "write", "propose", "approve"}),
    "admin": frozenset(SCOPES),
}


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller attributed to API mutations."""

    name: str
    actor_type: str
    scopes: frozenset[str]
    token_id: Optional[int] = None


def all_scopes() -> frozenset[str]:
    return frozenset(SCOPES)


def effective_scopes(scopes: Iterable[str]) -> frozenset[str]:
    """Expand granted scopes with the capabilities they imply."""

    expanded: set[str] = set()
    for scope in scopes:
        expanded.update(_SCOPE_IMPLIES.get(scope, frozenset({scope})))
    return frozenset(expanded)


def has_scope(scopes: Iterable[str], required: str) -> bool:
    return required in effective_scopes(scopes)


def hash_token(token: str) -> str:
    """Return the SHA-256 digest stored for a bearer token."""

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token() -> str:
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def display_prefix(token: str) -> str:
    return f"{token[:12]}…"


def normalize_scopes(scopes: Iterable[str]) -> list[str]:
    """Validate and de-duplicate scope names while preserving order."""

    normalized: list[str] = []
    for raw in scopes:
        scope = str(raw).strip().lower()
        if scope and scope not in normalized:
            normalized.append(scope)
    unknown = set(normalized) - set(SCOPES)
    if unknown:
        raise ValueError(f"Unknown scope(s): {', '.join(sorted(unknown))}")
    return normalized


def parse_scopes(value: str | Iterable[str]) -> frozenset[str]:
    if isinstance(value, str):
        items = [item for item in value.split(",") if item.strip()]
    else:
        items = list(value)
    return frozenset(normalize_scopes(items))


def create_token_record(
    session: Session,
    *,
    name: str,
    actor_type: str = "agent",
    scopes: Iterable[str] = ("read",),
    expires_at: Optional[datetime] = None,
) -> tuple[ApiToken, str]:
    """Persist a new token and return the row plus the plaintext token once."""

    normalized = normalize_scopes(scopes)
    token = generate_token()
    record = ApiToken(
        name=name,
        token_hash=hash_token(token),
        token_prefix=display_prefix(token),
        actor_type=actor_type,
        scopes=normalized,
        expires_at=expires_at,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record, token


def authenticate_token(session: Session, token: str) -> Optional[ApiToken]:
    record = session.exec(
        select(ApiToken).where(ApiToken.token_hash == hash_token(token))
    ).first()
    if not record or not record.active:
        return None
    if record.expires_at and record.expires_at <= datetime.now(timezone.utc):
        return None
    return record


def resolve_principal(request: Request, session: Session) -> Principal:
    """Resolve the caller from the Authorization header and auth mode."""

    settings: Settings = request.app.state.settings
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""

    record = authenticate_token(session, token) if token else None
    if token and record is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired API token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if record is not None:
        record.last_used_at = datetime.now(timezone.utc)
        session.add(record)
        session.commit()
        return Principal(
            name=record.name,
            actor_type=record.actor_type,
            scopes=frozenset(record.scopes),
            token_id=record.id,
        )

    if settings.auth_mode == "required":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Principal(name="anonymous", actor_type="human", scopes=all_scopes())


def get_principal(
    request: Request, session: Session = Depends(get_session)
) -> Principal:
    principal = resolve_principal(request, session)
    request.state.principal = principal
    return principal


_APPROVE_HINTS = (
    "/approve",
    "/reject",
    "/merge",
    "/unmerge",
    "/review-cluster",
    "/resume",
)


def required_scope(method: str, path: str) -> str:
    """Map an API operation to the scope it needs."""

    method = method.upper()
    normalized = path.rstrip("/") or "/"

    if method in {"GET", "HEAD", "OPTIONS"}:
        return "read"
    if normalized.endswith("/preview") or "/preview/" in normalized:
        return "read"
    if normalized.endswith("/test"):
        return "read"
    if normalized.startswith("/api/auth/tokens"):
        return "admin"
    if normalized.startswith("/api/config"):
        return "admin"
    if any(hint in normalized for hint in _APPROVE_HINTS):
        return "approve"
    if method == "DELETE":
        return "admin"
    if normalized.startswith(("/api/agent/analytics", "/api/agent/copilot")):
        return "read"
    if normalized.startswith(("/api/agent/harmonize", "/api/agent/mdm", "/api/agent/runs")):
        return "propose"
    return "write"


def enforce_access(
    request: Request, principal: Principal = Depends(get_principal)
) -> Principal:
    """Router-level dependency enforcing the scope for the matched operation."""

    settings: Settings = request.app.state.settings
    if settings.auth_mode == "off":
        return principal

    scope = required_scope(request.method, request.url.path)
    if not has_scope(principal.scopes, scope):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Principal '{principal.name}' lacks the '{scope}' scope "
                f"required for {request.method} {request.url.path}."
            ),
        )
    return principal


_LLM_WINDOW_SECONDS = 60
_LLM_LIMIT = 30
_llm_hits: dict[str, tuple[float, int]] = {}


def require_llm_access(principal: Principal = Depends(get_principal)) -> Principal:
    """Gate LLM-spending endpoints: authenticate the caller, then throttle.

    Inference is never anonymous, even when ``REFDATA_AUTH_MODE=off``: a token
    must be presented. The limiter is a process-local fixed window per
    principal; a gateway rate limit is the real ceiling across workers.
    """
    if principal.name == "anonymous":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API token required for LLM endpoints.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    key = f"{principal.actor_type}:{principal.token_id or principal.name}"
    now = time.monotonic()
    start, count = _llm_hits.get(key, (now, 0))
    if now - start > _LLM_WINDOW_SECONDS:
        start, count = now, 0
    count += 1
    _llm_hits[key] = (start, count)
    if count > _LLM_LIMIT:
        retry = max(1, int(_LLM_WINDOW_SECONDS - (now - start)) + 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="LLM rate limit exceeded; retry shortly.",
            headers={"Retry-After": str(retry)},
        )
    return principal
