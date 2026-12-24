"""Append-only security audit trail helpers.

Audit rows are written inside the caller's request transaction (so the audit
trail and the mutation commit or roll back together), but each insert runs in
a SAVEPOINT: an audit-only failure is logged and swallowed so it cannot break
the core mutation.  Callers must never put secrets (passwords, session
tokens, full API keys, credentials embedded in URLs) into ``metadata``; the
:func:`_safe_metadata` guard is a defence-in-depth backstop, not a licence to
pass secrets.

See docs/API.md §12 for the action catalogue and the read endpoint.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import get_settings
from .models import AuditEvent, Membership
from .redaction import is_sensitive_key
from .timeutil import utcnow

logger = logging.getLogger("opensmith.audit")

#: Metadata keys that look sensitive to the redaction guard but are *not*
#: secrets and are intentionally retained in the admin-only audit trail.
_ALLOWED_SENSITIVE_METADATA_KEYS = frozenset({"email"})

_MAX_METADATA_STRING = 500
_MAX_METADATA_ITEMS = 40
_MAX_METADATA_DEPTH = 4


def client_ip(request: Request | None) -> str:
    """Best-effort client IP for login throttling and audit attribution.

    Order: ``X-Real-IP`` -> first hop of ``X-Forwarded-For`` -> the socket
    peer.  The shipped nginx edge sets ``X-Real-IP $remote_addr`` (overwriting
    any client-supplied value) and appends to ``X-Forwarded-For``.  These
    headers are only trustworthy when the API is not directly reachable;
    deployments that expose the API port directly must set
    ``OPENSMITH_TRUST_PROXY_HEADERS=false`` (see docs/API.md §11).
    """

    if request is None:
        return "unknown"
    if get_settings().trust_proxy_headers:
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip[:64]
        forwarded = (request.headers.get("x-forwarded-for") or "").strip()
        if forwarded:
            first_hop = forwarded.split(",")[0].strip()
            if first_hop:
                return first_hop[:64]
    host = request.client.host if request.client else "unknown"
    return (host or "unknown")[:64]


def primary_org_id(db: Session, user_id: uuid.UUID | None) -> uuid.UUID | None:
    """Organisation used to attribute user-level events (login/logout/...).

    A user may belong to several organisations; the audit trail attributes
    such events to their earliest membership so org owners/admins can see
    them.  Events for users without any membership keep ``organization_id``
    NULL (not visible through the org-scoped endpoint).
    """

    if user_id is None:
        return None
    return db.execute(
        select(Membership.organization_id)
        .where(Membership.user_id == user_id)
        .order_by(Membership.created_at.asc(), Membership.organization_id.asc())
        .limit(1)
    ).scalar_one_or_none()


def _safe_metadata(value: Any, *, depth: int = 0) -> Any:
    """Return a JSON-safe, secret-free, size-bounded copy of ``metadata``."""

    if depth > _MAX_METADATA_DEPTH:
        return "[truncated]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:_MAX_METADATA_STRING]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_METADATA_ITEMS:
                break
            key_text = str(key)
            if is_sensitive_key(key_text) and key_text.lower() not in _ALLOWED_SENSITIVE_METADATA_KEYS:
                result[key_text] = "[REDACTED]"
            else:
                result[key_text] = _safe_metadata(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        return [_safe_metadata(item, depth=depth + 1) for item in list(value)[:_MAX_METADATA_ITEMS]]
    return str(value)[:_MAX_METADATA_STRING]


def record_audit(
    db: Session,
    *,
    action: str,
    actor_type: str = "system",
    actor_user_id: uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    ip: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Insert one audit row in a SAVEPOINT inside the current transaction.

    The caller is responsible for committing the surrounding transaction.
    If the audit insert itself fails, only the savepoint is rolled back and
    the failure is logged (without payload values); the core mutation can
    still commit.  The exception is connection-level failures, where the
    caller's commit will surface ``database_unavailable`` as usual.
    """

    event = AuditEvent(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_type=actor_type,
        action=action[:64],
        target_type=(target_type[:32] if target_type else None),
        target_id=(str(target_id)[:128] if target_id is not None else None),
        ip=(ip[:64] if ip else None),
        metadata_=_safe_metadata(metadata or {}),
        created_at=utcnow(),
    )
    # Flush the caller's pending mutation *before* opening the audit savepoint.
    # A constraint violation in the core mutation must surface to the caller's
    # own error handling (e.g. 409 slug_taken), never be swallowed as an
    # "audit failure".  With autoflush disabled this is the only place that
    # guarantees it happens before the savepoint.
    db.flush()
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
    except SQLAlchemyError as exc:
        logger.warning("audit event insert failed action=%s error=%s", action[:64], type(exc).__name__)


def audit_event_dict(event: AuditEvent) -> dict[str, Any]:
    from .timeutil import iso

    return {
        "id": int(event.id),
        "organization_id": str(event.organization_id) if event.organization_id else None,
        "actor_user_id": str(event.actor_user_id) if event.actor_user_id else None,
        "actor_type": event.actor_type,
        "action": event.action,
        "target_type": event.target_type,
        "target_id": event.target_id,
        "ip": event.ip,
        "metadata": event.metadata_ or {},
        "created_at": iso(event.created_at),
    }
