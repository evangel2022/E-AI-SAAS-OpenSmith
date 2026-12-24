"""Authorization helpers: organisation roles and project isolation.

A user without a membership in a project's organisation receives
``404 project_not_found`` (no existence leak).  A member whose role is
insufficient receives ``403 forbidden``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import Membership, Organization, Project, User, Workspace

WRITE_ROLES = ("owner", "admin")


def parse_uuid(value: str | uuid.UUID | None, *, field: str = "project_id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, "project_not_found", "Project not found")


def get_memberships(db: Session, user_id: uuid.UUID) -> list[tuple[Membership, Organization]]:
    rows = db.execute(
        select(Membership, Organization)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(Membership.user_id == user_id)
        .order_by(Membership.created_at.asc(), Organization.id.asc())
    ).all()
    return [(row[0], row[1]) for row in rows]


def get_project_access(
    db: Session,
    user: User,
    project_id: str | uuid.UUID,
    *,
    roles: tuple[str, ...] | None = None,
    not_found_code: str = "project_not_found",
) -> tuple[Project, str]:
    """Resolve a project visible to ``user`` and optionally enforce a role."""

    try:
        pid = project_id if isinstance(project_id, uuid.UUID) else uuid.UUID(str(project_id))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, not_found_code, "Project not found")
    project = db.get(Project, pid)
    if project is None:
        raise ApiError(404, not_found_code, "Project not found")
    membership = db.get(
        Membership, {"organization_id": project.organization_id, "user_id": user.id}
    )
    if membership is None:
        # No membership in the owning organisation: do not reveal existence.
        raise ApiError(404, not_found_code, "Project not found")
    if roles is not None and membership.role not in roles:
        raise ApiError(
            403,
            "forbidden",
            "This action requires an organization owner or admin role",
        )
    return project, membership.role


def get_org_access(
    db: Session,
    user: User,
    org_id: str | uuid.UUID,
    *,
    roles: tuple[str, ...] | None = None,
) -> tuple[Organization, str]:
    try:
        oid = org_id if isinstance(org_id, uuid.UUID) else uuid.UUID(str(org_id))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, "organization_not_found", "Organization not found")
    org = db.get(Organization, oid)
    if org is None:
        raise ApiError(404, "organization_not_found", "Organization not found")
    membership = db.get(Membership, {"organization_id": org.id, "user_id": user.id})
    if membership is None:
        raise ApiError(404, "organization_not_found", "Organization not found")
    if roles is not None and membership.role not in roles:
        raise ApiError(
            403,
            "forbidden",
            "This action requires an organization owner or admin role",
        )
    return org, membership.role


def accessible_project_ids(db: Session, user: User) -> list[uuid.UUID]:
    """All project IDs in organisations the user belongs to."""

    rows = db.execute(
        select(Project.id)
        .join(
            Membership,
            (Membership.organization_id == Project.organization_id)
            & (Membership.user_id == user.id),
        )
        .order_by(Project.created_at.asc(), Project.id.asc())
    ).all()
    return [row[0] for row in rows]


def accessible_project_map(db: Session, user: User) -> dict[uuid.UUID, uuid.UUID]:
    """Map ``project_id -> organization_id`` for every visible project."""

    rows = db.execute(
        select(Project.id, Project.organization_id)
        .join(
            Membership,
            (Membership.organization_id == Project.organization_id)
            & (Membership.user_id == user.id),
        )
        .order_by(Project.created_at.asc(), Project.id.asc())
    ).all()
    return {row[0]: row[1] for row in rows}


@dataclass
class OrgChoice:
    membership: Membership
    organization: Organization
    workspace: Workspace


def pick_writable_workspace(
    db: Session, user: User, workspace_id: str | None = None
) -> OrgChoice:
    """Choose the workspace for a new project (owner/admin memberships only)."""

    rows = db.execute(
        select(Membership, Organization, Workspace)
        .join(Organization, Organization.id == Membership.organization_id)
        .join(Workspace, Workspace.organization_id == Organization.id)
        .where(Membership.user_id == user.id, Membership.role.in_(WRITE_ROLES))
        .order_by(Membership.created_at.asc(), Organization.id.asc(), Workspace.created_at.asc())
    ).all()
    if not rows:
        raise ApiError(
            403,
            "forbidden",
            "Creating a project requires an organization owner or admin role",
        )
    if workspace_id is not None:
        try:
            wid = uuid.UUID(str(workspace_id))
        except (ValueError, AttributeError, TypeError):
            raise ApiError(422, "validation_error", "Invalid workspace_id", fields={"workspace_id": "must be a valid UUID"})
        for membership, org, workspace in rows:
            if workspace.id == wid:
                return OrgChoice(membership=membership, organization=org, workspace=workspace)
        raise ApiError(404, "workspace_not_found", "Workspace not found")
    membership, org, workspace = rows[0]
    return OrgChoice(membership=membership, organization=org, workspace=workspace)
