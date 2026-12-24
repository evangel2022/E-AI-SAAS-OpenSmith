"""Organisation members/rename and instance-admin user creation."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..access import WRITE_ROLES, get_org_access
from ..audit import audit_event_dict, client_ip, record_audit
from ..auth import SessionContext, require_instance_admin, require_session
from ..db import get_db
from ..errors import ApiError
from ..models import AuditEvent, Membership, Organization, User
from ..ratelimit import enforce_query_limit
from ..schemas import AdminUserIn, OrgPatchIn
from ..security import hash_password, new_uuid, normalise_email, password_policy_error
from ..serializers import (
    membership_dict,
    org_member_dict,
    organization_dict,
    user_dict,
)
from ..timeutil import utcnow

router = APIRouter(prefix="/organizations", tags=["organizations"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/{org_id}/members")
def list_members(
    org_id: str,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    org, _role = get_org_access(db, ctx.user, org_id)
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == org.id)
        .order_by(Membership.created_at.asc(), User.email.asc())
    ).all()
    return {"items": [org_member_dict(row[0], row[1]) for row in rows]}


@router.get("/{org_id}/audit-events")
def list_audit_events(
    org_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    action: str | None = Query(default=None, max_length=64),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    """Paginated, newest-first security audit trail for one organisation.

    Only organisation owners/admins may read it.  Members get 403; users
    without a membership in the organisation get 404 (no existence leak).
    Events that could not be attributed to the organisation (e.g. a failed
    login for an unknown email) have ``organization_id = NULL`` and are not
    returned here.
    """

    org, _role = get_org_access(db, ctx.user, org_id, roles=WRITE_ROLES)
    conditions = [AuditEvent.organization_id == org.id]
    action_filter = (action or "").strip()
    if action_filter:
        conditions.append(AuditEvent.action == action_filter)
    total = int(
        db.execute(
            select(func.count()).select_from(AuditEvent).where(*conditions)
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(AuditEvent)
            .where(*conditions)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    items = [audit_event_dict(event) for event in rows]
    return {
        "items": items,
        "limit": limit,
        "offset": offset,
        "total": total,
        "has_more": offset + len(items) < total,
    }


@router.patch("/{org_id}")
def patch_organization(
    org_id: str,
    payload: OrgPatchIn,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    org, _role = get_org_access(db, ctx.user, org_id, roles=WRITE_ROLES)
    old_name = org.name
    org.name = payload.name
    org.updated_at = utcnow()
    try:
        record_audit(
            db,
            action="org_rename",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=org.id,
            target_type="organization",
            target_id=str(org.id),
            ip=client_ip(request),
            metadata={"old_name": old_name, "new_name": org.name},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"organization": organization_dict(org)}


@admin_router.post("/users", status_code=201)
def admin_create_user(
    payload: AdminUserIn,
    request: Request,
    ctx: SessionContext = Depends(require_instance_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Instance administrator creates a user + an organisation membership.

    Instance admins do not automatically gain project access: access comes
    only from memberships.
    """

    policy_error = password_policy_error(payload.password, email=payload.email)
    if policy_error is not None:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid value for 'password': {policy_error}",
            fields={"password": policy_error},
        )

    # -- target organisation -------------------------------------------------
    if payload.organization_id is not None:
        try:
            oid = uuid.UUID(str(payload.organization_id))
        except (ValueError, AttributeError, TypeError):
            raise ApiError(
                422,
                "validation_error",
                "organization_id must be a valid UUID",
                fields={"organization_id": "must be a valid UUID"},
            )
        org = db.get(Organization, oid)
        if org is None:
            raise ApiError(404, "organization_not_found", "Organization not found")
    else:
        first = db.execute(
            select(Membership, Organization)
            .join(Organization, Organization.id == Membership.organization_id)
            .where(Membership.user_id == ctx.user.id)
            .order_by(Membership.created_at.asc())
            .limit(1)
        ).first()
        if first is None:
            raise ApiError(
                422,
                "validation_error",
                "organization_id is required (the admin is not a member of any organization)",
                fields={"organization_id": "required"},
            )
        org = first[1]

    existing = db.execute(select(User.id).where(User.email == payload.email)).first()
    if existing is not None:
        raise ApiError(
            409,
            "email_taken",
            "A user with this email already exists",
            fields={"email": "already registered"},
        )

    now = utcnow()
    user = User(
        id=new_uuid(),
        email=payload.email,
        name=payload.name,
        password_hash=hash_password(payload.password),
        is_instance_admin=False,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    membership = Membership(
        organization_id=org.id,
        user_id=user.id,
        role=payload.role,
        created_at=now,
    )
    try:
        db.add(user)
        db.flush()
        db.add(membership)
        record_audit(
            db,
            action="admin_user_create",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=org.id,
            target_type="user",
            target_id=str(user.id),
            ip=client_ip(request),
            metadata={
                "email": payload.email,
                "name": payload.name,
                "role": payload.role,
                "organization_id": str(org.id),
            },
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(
            409,
            "email_taken",
            "A user with this email already exists",
            fields={"email": "already registered"},
        )
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"user": user_dict(user), "membership": membership_dict(membership, org)}
