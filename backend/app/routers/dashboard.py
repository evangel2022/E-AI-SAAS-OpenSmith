"""Dashboard analytics endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..access import accessible_project_ids, get_project_access
from ..auth import SessionContext, require_session
from ..dashboard import compute_dashboard
from ..db import get_db
from ..ratelimit import enforce_query_limit

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard")
def dashboard(
    project_id: str | None = Query(default=None),
    range_: str | None = Query(default="24h", alias="range"),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    if project_id is not None and project_id != "":
        project, _role = get_project_access(db, ctx.user, project_id)
        ids = [project.id]
        pid = project.id
    else:
        ids = accessible_project_ids(db, ctx.user)
        pid = None
    return compute_dashboard(
        db,
        ids,
        project_id_param=pid,
        range_preset=range_,
        from_raw=from_,
        to_raw=to,
    )
