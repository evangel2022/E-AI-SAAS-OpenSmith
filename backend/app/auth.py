"""Authentication dependencies: cookie sessions (+ CSRF) and project API keys."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import get_memberships
from .config import Settings, get_settings
from .db import get_db
from .errors import ApiError
from .models import ApiKey, Membership, Organization, Project, User, UserSession
from .security import (
    csrf_token_hash,
    hash_api_key,
    session_token_hash,
)
from .timeutil import utcnow

SESSION_COOKIE = "opensmith_session"
CSRF_COOKIE = "opensmith_csrf"
CSRF_HEADER = "X-CSRF-Token"
UNSAFE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})


@dataclass
class SessionContext:
    user: User
    session: UserSession
    memberships: list[tuple[Membership, Organization]] = field(default_factory=list)

    @property
    def is_instance_admin(self) -> bool:
        return bool(self.user.is_instance_admin)


@dataclass
class ApiKeyContext:
    key: ApiKey
    project: Project

    @property
    def project_id(self) -> uuid.UUID:
        return self.project.id


def _extract_session_token(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        return token
    # Also accept a bearer session token for non-browser clients?  No: the
    # contract defines cookie sessions for web callers and API keys for agents.
    return None


def verify_csrf(request: Request, session: UserSession) -> None:
    """Double-submit + server-side binding check for cookie-auth unsafe calls."""

    if request.method.upper() not in UNSAFE_METHODS:
        return
    cookie_token = request.cookies.get(CSRF_COOKIE)
    header_token = request.headers.get(CSRF_HEADER)
    if not cookie_token or not header_token:
        raise ApiError(
            403,
            "csrf_failed",
            "CSRF token is missing; send X-CSRF-Token equal to the opensmith_csrf cookie",
        )
    if not _const_eq(header_token, cookie_token):
        raise ApiError(403, "csrf_failed", "CSRF token does not match the CSRF cookie")
    if not _const_eq(csrf_token_hash(cookie_token), session.csrf_token_hash):
        raise ApiError(403, "csrf_failed", "CSRF token is not valid for this session")


def _const_eq(a: str, b: str) -> bool:
    import hmac

    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def authenticate_session(
    db: Session, request: Request, *, settings: Settings | None = None
) -> SessionContext:
    """Resolve the session cookie, validate the session and CSRF token."""

    settings = settings or get_settings()
    token = _extract_session_token(request)
    if not token:
        raise ApiError(401, "unauthorized", "Authentication required")
    token_hash = session_token_hash(token, settings.secret_key)
    row = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == token_hash)
    ).first()
    if row is None:
        raise ApiError(401, "unauthorized", "Session is invalid or has expired")
    session, user = row
    now = utcnow()
    if session.revoked_at is not None:
        raise ApiError(401, "unauthorized", "Session is invalid or has expired")
    if session.expires_at <= now:
        raise ApiError(401, "unauthorized", "Session is invalid or has expired")
    if not user.is_active:
        raise ApiError(401, "unauthorized", "Session is invalid or has expired")

    verify_csrf(request, session)

    # Throttled last_seen_at update (not security critical).
    if session.last_seen_at is None or (now - session.last_seen_at).total_seconds() > 60:
        session.last_seen_at = now
        try:
            db.commit()
        except Exception:  # pragma: no cover - non-critical bookkeeping
            db.rollback()

    memberships = get_memberships(db, user.id)
    return SessionContext(user=user, session=session, memberships=memberships)


def authenticate_api_key(db: Session, request: Request) -> ApiKeyContext:
    """Authenticate a project-scoped API key (Authorization: Bearer or X-API-Key)."""

    token: str | None = None
    auth_header = request.headers.get("authorization")
    if auth_header is not None:
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            token = parts[1].strip()
        else:
            raise ApiError(401, "invalid_api_key", "Invalid API key")
    if token is None:
        header_key = request.headers.get("x-api-key")
        if header_key is not None:
            token = header_key.strip() or None
    if not token:
        raise ApiError(
            401,
            "invalid_api_key",
            "Missing API key; send Authorization: Bearer <key> or X-API-Key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    row = db.execute(
        select(ApiKey, Project)
        .join(Project, Project.id == ApiKey.project_id)
        .where(ApiKey.key_hash == hash_api_key(token))
    ).first()
    if row is None:
        raise ApiError(
            401,
            "invalid_api_key",
            "Invalid or revoked API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    key, project = row
    if key.status != "active":
        raise ApiError(
            401,
            "invalid_api_key",
            "Invalid or revoked API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if "ingest" not in (key.scopes or []):
        raise ApiError(403, "api_key_scope", "API key lacks the required 'ingest' scope")
    # Updated in the request transaction (committed by the endpoint on success).
    key.last_used_at = utcnow()
    return ApiKeyContext(key=key, project=project)


def require_session(
    request: Request, db: Session = Depends(get_db)
) -> SessionContext:
    return authenticate_session(db, request)


def require_api_key(
    request: Request, db: Session = Depends(get_db)
) -> ApiKeyContext:
    return authenticate_api_key(db, request)


def require_instance_admin(
    ctx: SessionContext = Depends(require_session),
) -> SessionContext:
    if not ctx.user.is_instance_admin:
        raise ApiError(
            403,
            "forbidden",
            "This action requires an instance administrator",
        )
    return ctx


def ensure_project_writable(project: Project) -> None:
    if project.status != "active":
        raise ApiError(
            409,
            "project_archived",
            "This project is archived and does not accept ingestion writes",
        )
