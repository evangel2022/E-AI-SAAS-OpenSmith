"""PostgreSQL-backed shared rate limiting (fixed-window counters).

Every limiter state lives in ``rate_limit_buckets`` and is mutated with a
single atomic ``INSERT ... ON CONFLICT (bucket_key) DO UPDATE``.  Because no
state is kept in process memory, the limits:

* are shared by every API instance and the worker,
* survive an API restart / redeploy,
* cannot be reset by reconnecting with a fresh TCP connection or a new
  browser session.

Semantics
---------
* **Login failures** are keyed by client IP + normalised email and use
  ``OPENSMITH_LOGIN_MAX_ATTEMPTS`` (default 10) per
  ``OPENSMITH_LOGIN_WINDOW_SECONDS`` (default 300).  Every login *attempt*
  increments the bucket before the password is checked; a successful login
  deletes the bucket.  The attempt that pushes the counter above the threshold
  (i.e. the (N+1)-th attempt after N failures) and every later attempt received
  before the window expires is rejected with ``429 login_throttled`` — even
  when the password is correct.  Other (IP, email) pairs are unaffected.
* **Per API key** request quotas use 60-second windows:
  ``ingest:{key_id}`` for ``POST /runs``, ``PATCH /runs/{id}``,
  ``POST /runs/{id}/end`` and ``POST /runs/batch``;
  ``otlp:{key_id}`` for ``POST /api/v1/otlp/v1/traces``;
  ``feedback:api_key:{key_id}`` for API-key feedback.
* **Per user** quotas use 60-second windows: ``query:user:{user_id}`` for
  dashboard / trace / run / thread / feedback-list reads and
  ``export:user:{user_id}`` for project export.

A rejected request gets ``429`` with ``code="rate_limited"``, a ``Retry-After``
header (whole seconds, >= 1) and ``X-RateLimit-Limit`` /
``X-RateLimit-Remaining`` / ``X-RateLimit-Reset`` (epoch seconds) headers.
Allowed rate-limited responses also carry the ``X-RateLimit-*`` headers.

The fixed window for a bucket starts at the first request in that window, so
``Retry-After`` is never larger than the window.  Like every fixed-window
counter, a burst can straddle a window boundary (at most ~2x the limit across
the boundary); this is a deliberate simplicity/throughput trade-off documented
in docs/API.md §11.  Counters are approximate under extreme multi-instance
concurrency only in the sense that each request always counts exactly once;
the threshold itself is enforced by the atomic increment.
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .auth import ApiKeyContext, SessionContext, require_api_key, require_session
from .config import get_settings
from .db import get_db
from .errors import ApiError
from .security import normalise_email
from .timeutil import ensure_utc, utcnow

logger = logging.getLogger("opensmith.ratelimit")

#: Window used by the per-API-key and per-user request quotas (seconds).
RATE_LIMIT_WINDOW_SECONDS = 60.0

#: Bounded opportunistic cleanup (see :func:`cleanup_expired`).
CLEANUP_INTERVAL_SECONDS = 60.0
CLEANUP_RETENTION_SECONDS = 24 * 3600.0
CLEANUP_BATCH = 500

#: One atomic statement: increment the bucket, or start a fresh window when
#: the stored window has expired.  Returns the post-increment count/window.
_UPSERT_SQL = text(
    """
    INSERT INTO rate_limit_buckets (bucket_key, window_start, count, updated_at)
    VALUES (:bucket_key, :now, 1, :now)
    ON CONFLICT (bucket_key) DO UPDATE SET
        count = CASE
            WHEN rate_limit_buckets.window_start > :cutoff
            THEN rate_limit_buckets.count + 1
            ELSE 1
        END,
        window_start = CASE
            WHEN rate_limit_buckets.window_start > :cutoff
            THEN rate_limit_buckets.window_start
            ELSE :now
        END,
        updated_at = :now
    RETURNING count, window_start
    """
)

_DELETE_BATCH_SQL = text(
    """
    DELETE FROM rate_limit_buckets
    WHERE bucket_key IN (
        SELECT bucket_key FROM rate_limit_buckets
        WHERE window_start < :stale_before
        ORDER BY window_start
        LIMIT :batch
    )
    """
)

_cleanup_lock = threading.Lock()
_last_cleanup_monotonic = 0.0


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of one counter increment."""

    allowed: bool
    limit: int
    remaining: int
    retry_after: int
    reset_at: datetime
    bucket_key: str
    count: int

    def headers(self) -> dict[str, str]:
        """Standard ``X-RateLimit-*`` headers (plus ``Retry-After`` on 429)."""

        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(int(self.reset_at.timestamp())),
        }
        if not self.allowed:
            headers["Retry-After"] = str(max(1, self.retry_after))
        return headers


# ---------------------------------------------------------------------------
# Login bucket helpers
# ---------------------------------------------------------------------------


def login_bucket_key(client_ip: str, email: str) -> str:
    """Bucket key for a (client IP, normalised email) pair.

    The email is SHA-256-hashed (truncated) so the rate-limit table does not
    need to store raw login identifiers; the normalisation means
    ``User@Example.com`` and ``user@example.com`` share a bucket.
    """

    ip = (client_ip or "unknown").strip()[:64] or "unknown"
    digest = hashlib.sha256(normalise_email(email or "").encode("utf-8")).hexdigest()
    return f"login:{ip}:{digest[:32]}"


# ---------------------------------------------------------------------------
# Core operations
# ---------------------------------------------------------------------------


def reset_bucket(db: Session, bucket_key: str, *, commit: bool = False) -> bool:
    """Delete one bucket (used when a login succeeds)."""

    result = db.execute(
        text("DELETE FROM rate_limit_buckets WHERE bucket_key = :bucket_key"),
        {"bucket_key": bucket_key},
    )
    if commit:
        db.commit()
    return bool(result.rowcount)


def cleanup_expired(
    db: Session,
    *,
    now: datetime | None = None,
    batch: int = CLEANUP_BATCH,
    retention_seconds: float = CLEANUP_RETENTION_SECONDS,
    commit: bool = True,
) -> int:
    """Delete at most ``batch`` expired buckets (bounded work per call).

    A bucket is stale when its window started more than ``retention_seconds``
    ago.  The retention default (24 h) is far longer than any window, so an
    active bucket is never removed.  Cleanup runs inside a SAVEPOINT: a
    cleanup failure can never discard the counter increment from the same
    request.
    """

    moment = ensure_utc(now) if now is not None else utcnow()
    stale_before = moment - timedelta(seconds=max(1.0, retention_seconds))
    deleted = 0
    try:
        with db.begin_nested():
            result = db.execute(
                _DELETE_BATCH_SQL,
                {"stale_before": stale_before, "batch": max(1, int(batch))},
            )
            deleted = int(result.rowcount or 0)
    except SQLAlchemyError as exc:  # pragma: no cover - defensive
        logger.warning("rate-limit cleanup failed: %s", type(exc).__name__)
        deleted = 0
    if commit:
        db.commit()
    return deleted


def _maybe_cleanup(db: Session, *, now: datetime, window_seconds: float) -> None:
    """Run bounded cleanup at most once per minute per API process."""

    global _last_cleanup_monotonic
    monotonic_now = time.monotonic()
    with _cleanup_lock:
        if monotonic_now - _last_cleanup_monotonic < CLEANUP_INTERVAL_SECONDS:
            return
        _last_cleanup_monotonic = monotonic_now
    cleanup_expired(
        db,
        now=now,
        batch=CLEANUP_BATCH,
        retention_seconds=max(CLEANUP_RETENTION_SECONDS, window_seconds * 2.0),
        commit=False,
    )


def consume(
    db: Session,
    bucket_key: str,
    *,
    limit: int,
    window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
    now: datetime | None = None,
    commit: bool = True,
    cleanup: bool = True,
) -> RateLimitDecision:
    """Atomically increment ``bucket_key`` and decide whether it is allowed.

    The caller owns the transaction when ``commit=False`` (the login endpoint
    commits the increment together with its audit event).  With
    ``commit=True`` the increment is committed before returning, so a later
    request failure can never "refund" a used quota unit.
    """

    if limit < 1:
        raise ValueError("limit must be >= 1")
    if window_seconds <= 0:
        raise ValueError("window_seconds must be > 0")
    moment = ensure_utc(now) if now is not None else utcnow()
    cutoff = moment - timedelta(seconds=window_seconds)

    row = db.execute(
        _UPSERT_SQL,
        {"bucket_key": bucket_key, "now": moment, "cutoff": cutoff},
    ).one()
    count = int(row.count)
    window_start = ensure_utc(row.window_start)
    reset_at = window_start + timedelta(seconds=window_seconds)
    allowed = count <= limit
    remaining = max(0, limit - count)
    retry_after = 0
    if not allowed:
        retry_after = max(1, math.ceil((reset_at - moment).total_seconds()))

    decision = RateLimitDecision(
        allowed=allowed,
        limit=limit,
        remaining=remaining,
        retry_after=retry_after,
        reset_at=reset_at,
        bucket_key=bucket_key,
        count=count,
    )
    if cleanup:
        _maybe_cleanup(db, now=moment, window_seconds=window_seconds)
    if commit:
        db.commit()
    return decision


# ---------------------------------------------------------------------------
# FastAPI dependencies / helpers
# ---------------------------------------------------------------------------


def _set_headers(request: Request, decision: RateLimitDecision) -> None:
    request.state.rate_limit_headers = decision.headers()


def enforce_bucket(
    request: Request,
    db: Session,
    *,
    bucket_key: str,
    limit: int,
    window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
) -> RateLimitDecision:
    """Consume one unit, publish headers, and raise 429 when exhausted."""

    decision = consume(db, bucket_key, limit=limit, window_seconds=window_seconds)
    _set_headers(request, decision)
    if not decision.allowed:
        raise ApiError(
            429,
            "rate_limited",
            "Rate limit exceeded; retry after the number of seconds in Retry-After",
            headers=decision.headers(),
        )
    return decision


def enforce_ingest_limit(
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> None:
    """Shared per-API-key bucket for POST/PATCH/end /runs and /runs/batch."""

    enforce_bucket(
        request,
        db,
        bucket_key=f"ingest:api_key:{ctx.key.id}",
        limit=get_settings().rate_limit_ingest_per_minute,
    )


def enforce_otlp_limit(
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> None:
    """Separate per-API-key bucket for OTLP trace ingestion."""

    enforce_bucket(
        request,
        db,
        bucket_key=f"otlp:api_key:{ctx.key.id}",
        limit=get_settings().rate_limit_otlp_per_minute,
    )


def enforce_query_limit(
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> None:
    """Per-user bucket shared by dashboard/read/feedback-list endpoints."""

    enforce_bucket(
        request,
        db,
        bucket_key=f"query:user:{ctx.user.id}",
        limit=get_settings().rate_limit_query_per_minute,
    )


def enforce_export_limit(
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> None:
    """Separate (much tighter) per-user bucket for NDJSON export."""

    enforce_bucket(
        request,
        db,
        bucket_key=f"export:user:{ctx.user.id}",
        limit=get_settings().rate_limit_export_per_minute,
    )


def enforce_feedback_limit(
    request: Request,
    db: Session,
    *,
    api_key_id,
    user_id=None,
) -> RateLimitDecision:
    """Per-identity feedback-submit bucket (API key or cookie user).

    Called from the dual-auth ``POST /feedback`` endpoint *after*
    authentication and before creating the feedback row.
    """

    if api_key_id is not None:
        bucket_key = f"feedback:api_key:{api_key_id}"
    else:
        bucket_key = f"feedback:user:{user_id}"
    return enforce_bucket(
        request,
        db,
        bucket_key=bucket_key,
        limit=get_settings().rate_limit_feedback_per_minute,
    )
