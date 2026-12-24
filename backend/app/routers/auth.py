"""Session authentication: bootstrap, login, logout, me, change-password."""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..access import get_memberships
from ..audit import client_ip, primary_org_id, record_audit
from ..auth import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    SessionContext,
    require_session,
)
from ..config import get_settings
from ..db import get_db
from ..errors import ApiError
from ..models import Membership, Organization, User, UserSession, Workspace
from ..ratelimit import (
    consume as consume_rate_limit,
    login_bucket_key,
    reset_bucket,
)
from ..schemas import BootstrapIn, ChangePasswordIn, LoginIn, MePatchIn
from ..security import (
    DUMMY_PASSWORD_HASH,
    csrf_token_hash,
    hash_password,
    new_uuid,
    normalise_email,
    password_policy_error,
    random_token,
    session_token_hash,
    slugify,
    verify_password,
)
from ..serializers import (
    membership_dict,
    organization_dict,
    user_dict,
    workspace_dict,
)
from ..timeutil import iso, utcnow

logger = logging.getLogger("opensmith.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

BOOTSTRAP_LOCK_KEY = 865_530_9001


def _me_body(ctx: SessionContext) -> dict:
    return {
        "user": user_dict(ctx.user),
        "memberships": [membership_dict(m, o) for m, o in ctx.memberships],
    }


def _unique_org_slug(db: Session, name: str) -> str:
    base = slugify(name, fallback="org")
    candidate = base
    suffix = 2
    while db.execute(select(Organization.id).where(Organization.slug == candidate)).first() is not None:
        candidate = f"{base[:74]}-{suffix}"
        suffix += 1
    return candidate


def _set_cookies(response: Response, *, token: str, csrf: str, settings) -> None:
    max_age = int(settings.session_ttl_seconds)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=bool(settings.cookie_secure),
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        httponly=False,
        samesite="lax",
        secure=bool(settings.cookie_secure),
        path="/",
    )


@router.post("/bootstrap", status_code=201)
def bootstrap(
    payload: BootstrapIn, request: Request, db: Session = Depends(get_db)
) -> dict:
    """First-run admin initialisation; available only while no user exists."""

    policy_error = password_policy_error(payload.password, email=payload.email)
    if policy_error is not None:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid value for 'password': {policy_error}",
            fields={"password": policy_error},
        )
    try:
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BOOTSTRAP_LOCK_KEY})
        existing = int(db.execute(select(func.count()).select_from(User)).scalar_one())
        if existing > 0:
            db.rollback()
            raise ApiError(
                409,
                "bootstrap_completed",
                "OpenSmith has already been bootstrapped; sign in instead",
            )
        now = utcnow()
        org = Organization(
            id=new_uuid(),
            name=payload.organization_name,
            slug=_unique_org_slug(db, payload.organization_name),
            created_at=now,
            updated_at=now,
        )
        db.add(org)
        db.flush()
        workspace = Workspace(
            id=new_uuid(),
            organization_id=org.id,
            name="Default",
            slug="default",
            created_at=now,
        )
        db.add(workspace)
        user = User(
            id=new_uuid(),
            email=payload.email,
            name=payload.name,
            password_hash=hash_password(payload.password),
            is_instance_admin=True,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        db.add(user)
        db.flush()
        db.add(
            Membership(
                organization_id=org.id,
                user_id=user.id,
                role="owner",
                created_at=now,
            )
        )
        record_audit(
            db,
            action="bootstrap",
            actor_type="user",
            actor_user_id=user.id,
            organization_id=org.id,
            target_type="organization",
            target_id=str(org.id),
            ip=client_ip(request),
            metadata={
                "email": user.email,
                "organization_name": org.name,
                "workspace_id": str(workspace.id),
            },
        )
        db.commit()
    except ApiError:
        raise
    except IntegrityError:
        db.rollback()
        raise ApiError(
            409,
            "bootstrap_completed",
            "OpenSmith has already been bootstrapped; sign in instead",
        )
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {
        "user": user_dict(user),
        "organization": organization_dict(org),
        "workspace": workspace_dict(workspace),
    }


@router.post("/login")
def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    email = normalise_email(payload.email or "")
    ip = client_ip(request)
    limiter_key = login_bucket_key(ip, email)
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    org_id = primary_org_id(db, user.id) if user is not None else None
    target_id = str(user.id) if user is not None else None
    actor_type = "user" if user is not None else "anonymous"

    # Every attempt increments the shared DB counter before the password is
    # checked.  A successful login deletes the bucket; otherwise the increment
    # is committed together with the audit row (even on 401/429).
    decision = consume_rate_limit(
        db,
        limiter_key,
        limit=settings.login_max_attempts,
        window_seconds=settings.login_window_seconds,
        commit=False,
    )
    if not decision.allowed:
        request.state.rate_limit_headers = decision.headers()
        try:
            record_audit(
                db,
                action="login_throttled",
                actor_type=actor_type,
                actor_user_id=user.id if user is not None else None,
                organization_id=org_id,
                target_type="user" if user is not None else None,
                target_id=target_id,
                ip=ip,
                metadata={
                    "email": email[:320],
                    "reason": "login_rate_limited",
                    "retry_after_seconds": decision.retry_after,
                },
            )
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
        raise ApiError(
            429,
            "login_throttled",
            "Too many failed login attempts; try again later",
            headers=decision.headers(),
        )

    stored_hash = user.password_hash if user is not None else DUMMY_PASSWORD_HASH
    password_ok = verify_password(payload.password, stored_hash)
    if user is None or not password_ok or not user.is_active:
        try:
            record_audit(
                db,
                action="login_failure",
                actor_type=actor_type,
                actor_user_id=user.id if user is not None else None,
                organization_id=org_id,
                target_type="user" if user is not None else None,
                target_id=target_id,
                ip=ip,
                metadata={"email": email[:320], "reason": "invalid_credentials"},
            )
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
        raise ApiError(401, "unauthorized", "Invalid email or password")

    # Successful login clears only this (IP, email) failure bucket.
    reset_bucket(db, limiter_key, commit=False)
    now = utcnow()
    token = random_token(32)
    csrf = random_token(32)
    session = UserSession(
        id=new_uuid(),
        user_id=user.id,
        token_hash=session_token_hash(token, settings.secret_key),
        csrf_token_hash=csrf_token_hash(csrf),
        created_at=now,
        expires_at=now + timedelta(seconds=int(settings.session_ttl_seconds)),
        last_seen_at=now,
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
    )
    try:
        db.add(session)
        user.last_login_at = now
        user.updated_at = now
        record_audit(
            db,
            action="login_success",
            actor_type="user",
            actor_user_id=user.id,
            organization_id=org_id,
            target_type="user",
            target_id=str(user.id),
            ip=ip,
            metadata={"email": user.email},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")

    _set_cookies(response, token=token, csrf=csrf, settings=settings)
    memberships = get_memberships(db, user.id)
    return {
        "user": user_dict(user),
        "memberships": [membership_dict(m, o) for m, o in memberships],
    }


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    ip = client_ip(request)
    org_id = primary_org_id(db, ctx.user.id)
    try:
        ctx.session.revoked_at = utcnow()
        record_audit(
            db,
            action="logout",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=org_id,
            target_type="user",
            target_id=str(ctx.user.id),
            ip=ip,
            metadata={},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    resp = Response(status_code=204)
    resp.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=bool(settings.cookie_secure),
    )
    resp.delete_cookie(
        CSRF_COOKIE,
        path="/",
        httponly=False,
        samesite="lax",
        secure=bool(settings.cookie_secure),
    )
    return resp


@router.get("/me")
def me(ctx: SessionContext = Depends(require_session)) -> dict:
    return _me_body(ctx)


@router.patch("/me")
def patch_me(
    payload: MePatchIn,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    try:
        ctx.user.name = payload.name
        ctx.user.updated_at = utcnow()
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"user": user_dict(ctx.user)}


@router.post("/change-password", status_code=204)
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.current_password, ctx.user.password_hash):
        raise ApiError(
            400,
            "validation_error",
            "Current password is incorrect",
            fields={"current_password": "Current password is incorrect"},
        )
    if payload.new_password == payload.current_password:
        raise ApiError(
            422,
            "validation_error",
            "New password must be different from the current password",
            fields={"new_password": "must differ from the current password"},
        )
    policy_error = password_policy_error(payload.new_password, email=ctx.user.email)
    if policy_error is not None:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid value for 'new_password': {policy_error}",
            fields={"new_password": policy_error},
        )
    ip = client_ip(request)
    org_id = primary_org_id(db, ctx.user.id)
    now = utcnow()
    try:
        ctx.user.password_hash = hash_password(payload.new_password)
        ctx.user.updated_at = now
        # Revoke every other session; keep the current session signed in.
        revoked = db.execute(
            update(UserSession)
            .where(
                UserSession.user_id == ctx.user.id,
                UserSession.id != ctx.session.id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        record_audit(
            db,
            action="password_change",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=org_id,
            target_type="user",
            target_id=str(ctx.user.id),
            ip=ip,
            metadata={"other_sessions_revoked": int(revoked.rowcount or 0)},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return Response(status_code=204)
