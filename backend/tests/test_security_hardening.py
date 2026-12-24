"""v0.1.1 backend security hardening: shared rate limits, audit trail, expanded
redaction and password policy.

The limiter tests deliberately go through the real HTTP app + PostgreSQL; no
in-memory shortcuts.  "Restart persistence" is exercised by disposing the
engine pool and building a brand-new application instance, then proving the
429 still holds.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.audit import client_ip
from app.config import get_settings
from app.db import SessionLocal, engine
from app.main import app, create_app
from app.models import (
    AuditEvent,
    Feedback,
    IngestionJob,
    RateLimitBucket,
    Run,
    User,
)
from app.ratelimit import (
    cleanup_expired,
    consume,
    login_bucket_key,
    reset_bucket,
)
from app.redaction import (
    REDACTED,
    SENSITIVE_KEYS,
    is_sensitive_key,
    redact_structure,
    sanitize_payload_fields,
)
from app.security import (
    hash_password,
    password_policy_error,
    verify_password,
)
from app.timeutil import utcnow
from conftest import (
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    login,
    new_run_ids,
    run_payload,
)

PASSWORD = DEFAULT_PASSWORD


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _new_client() -> TestClient:
    return TestClient(app, raise_server_exceptions=True)


def _bucket_row(db, key: str) -> RateLimitBucket | None:
    # End any read transaction so we always observe committed HTTP-side state.
    db.rollback()
    return db.execute(
        select(RateLimitBucket).where(RateLimitBucket.bucket_key == key)
    ).scalar_one_or_none()


def _audit_actions(client: TestClient, org_id: str, **params) -> list[str]:
    resp = client.get(f"/api/v1/organizations/{org_id}/audit-events", params=params)
    assert resp.status_code == 200, resp.text
    return [item["action"] for item in resp.json()["items"]]


def _create_run(admin, api_key, *, name: str = "hardening.run", **overrides) -> str:
    run_id, trace_id = new_run_ids()
    resp = admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(run_id, trace_id, name=name, **overrides),
    )
    assert resp.status_code == 202, resp.text
    return run_id


# ---------------------------------------------------------------------------
# Login throttling (PostgreSQL-backed, survives restart)
# ---------------------------------------------------------------------------


def test_login_ten_failures_then_429_and_restart_persistence(
    client, bootstrap, db, override_settings
):
    override_settings(login_max_attempts=10, login_window_seconds=300)
    key = login_bucket_key("testclient", DEFAULT_EMAIL)
    wrong = {"email": DEFAULT_EMAIL, "password": "wrong-password-000"}

    for attempt in range(10):
        resp = client.post("/api/v1/auth/login", json=wrong)
        assert resp.status_code == 401, (attempt, resp.text)
    assert _bucket_row(db, key).count == 10

    resp = client.post("/api/v1/auth/login", json=wrong)
    assert resp.status_code == 429, resp.text
    body = resp.json()["error"]
    assert body["code"] == "login_throttled"
    assert 1 <= int(resp.headers["Retry-After"]) <= 300
    assert resp.headers["X-RateLimit-Limit"] == "10"
    assert resp.headers["X-RateLimit-Remaining"] == "0"
    assert int(resp.headers["X-RateLimit-Reset"]) > 0
    # Even the correct password is throttled while the window is active.
    good = client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert good.status_code == 429
    assert good.json()["error"]["code"] == "login_throttled"
    assert int(good.headers["Retry-After"]) >= 1

    row = _bucket_row(db, key)
    assert row is not None and row.count == 12  # 10 failures + 2 throttled attempts
    assert row.window_start is not None

    # Simulate an API restart: drop every pooled DB connection and build a
    # brand-new application object.  No process memory carries limiter state.
    engine.dispose()
    fresh_app = create_app()
    with TestClient(fresh_app, raise_server_exceptions=True) as fresh:
        again = fresh.post(
            "/api/v1/auth/login",
            json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD},
        )
        assert again.status_code == 429, again.text
        assert again.json()["error"]["code"] == "login_throttled"
        assert int(again.headers["Retry-After"]) >= 1
    # The counter is still in PostgreSQL and was incremented by the new app.
    assert _bucket_row(db, key).count == 13


def test_successful_login_resets_bucket_and_is_not_throttled(client, bootstrap, db):
    email = DEFAULT_EMAIL
    key = login_bucket_key("testclient", email)
    wrong = {"email": email, "password": "wrong-password-000"}

    for _ in range(4):
        assert client.post("/api/v1/auth/login", json=wrong).status_code == 401
    assert _bucket_row(db, key).count == 4
    ok = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert ok.status_code == 200, ok.text
    # Success deletes only this bucket.
    assert _bucket_row(db, key) is None
    assert client.get("/api/v1/auth/me").status_code == 200

    # The counter starts from zero again: 5 failures are still 401, the 6th is 429.
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json=wrong).status_code == 401
    assert client.post("/api/v1/auth/login", json=wrong).status_code == 429

    # Repeated *successful* logins never accumulate toward the threshold.
    # (Use a fresh IP bucket so the exhausted bucket above is irrelevant.)
    fresh = _new_client()
    try:
        for _ in range(15):
            resp = fresh.post(
                "/api/v1/auth/login",
                json={"email": email, "password": PASSWORD},
                headers={"X-Real-IP": "198.51.100.10"},
            )
            assert resp.status_code == 200, resp.text
        assert _bucket_row(db, login_bucket_key("198.51.100.10", email)) is None
    finally:
        fresh.close()


def test_login_throttle_keyed_by_ip_and_email_proxy_headers(admin, client_factory, db):
    created = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": "other-account@example.com",
            "name": "Other Account",
            "password": "other-account-pass-1",
            "role": "member",
        },
    )
    assert created.status_code == 201, created.text
    other_email = "other-account@example.com"
    other_password = "other-account-pass-1"
    client = admin.client
    wrong = {"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
    good = {"email": DEFAULT_EMAIL, "password": PASSWORD}

    # IP A = X-Real-IP; exhaust it for admin@example.com.
    for _ in range(5):
        assert (
            client.post(
                "/api/v1/auth/login", json=wrong, headers={"X-Real-IP": "203.0.113.5"}
            ).status_code
            == 401
        )
    assert (
        client.post(
            "/api/v1/auth/login", json=wrong, headers={"X-Real-IP": "203.0.113.5"}
        ).status_code
        == 429
    )

    # Same email from a different IP is unaffected and can log in.
    c2 = client_factory()
    resp = c2.post(
        "/api/v1/auth/login", json=good, headers={"X-Real-IP": "203.0.113.6"}
    )
    assert resp.status_code == 200, resp.text

    # A different account from the exhausted IP is unaffected: its own
    # (IP, email) bucket is separate.
    c3 = client_factory()
    other_good = c3.post(
        "/api/v1/auth/login",
        json={"email": other_email, "password": other_password},
        headers={"X-Real-IP": "203.0.113.5"},
    )
    assert other_good.status_code == 200, other_good.text
    for _ in range(5):
        assert (
            c3.post(
                "/api/v1/auth/login",
                json={"email": other_email, "password": "wrong-password-000"},
                headers={"X-Real-IP": "203.0.113.5"},
            ).status_code
            == 401
        )
    assert (
        c3.post(
            "/api/v1/auth/login",
            json={"email": other_email, "password": "wrong-password-000"},
            headers={"X-Real-IP": "203.0.113.5"},
        ).status_code
        == 429
    )

    # X-Real-IP takes precedence over X-Forwarded-For, and the first XFF hop is
    # used when X-Real-IP is absent.
    c4 = client_factory()
    for _ in range(5):
        assert (
            c4.post(
                "/api/v1/auth/login",
                json=wrong,
                headers={
                    "X-Real-IP": "203.0.113.9",
                    "X-Forwarded-For": "192.0.2.1, 10.0.0.1",
                },
            ).status_code
            == 401
        )
    assert (
        c4.post(
            "/api/v1/auth/login",
            json=wrong,
            headers={"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "192.0.2.99"},
        ).status_code
        == 429
    )

    c5 = client_factory()
    for _ in range(5):
        assert (
            c5.post(
                "/api/v1/auth/login",
                json=wrong,
                headers={"X-Forwarded-For": "192.0.2.50, 10.0.0.1"},
            ).status_code
            == 401
        )
    # Same first hop, different proxy hop -> same bucket -> throttled.
    assert (
        c5.post(
            "/api/v1/auth/login",
            json=wrong,
            headers={"X-Forwarded-For": "192.0.2.50, 10.0.0.99"},
        ).status_code
        == 429
    )
    # Different first hop -> different bucket.
    assert (
        c5.post(
            "/api/v1/auth/login",
            json=wrong,
            headers={"X-Forwarded-For": "192.0.2.51, 10.0.0.1"},
        ).status_code
        == 401
    )
    db.expire_all()
    assert _bucket_row(db, login_bucket_key("203.0.113.5", DEFAULT_EMAIL)) is not None
    assert _bucket_row(db, login_bucket_key("203.0.113.6", DEFAULT_EMAIL)) is None
    assert _bucket_row(db, login_bucket_key("203.0.113.5", other_email)) is not None
    assert _bucket_row(db, login_bucket_key("192.0.2.50", DEFAULT_EMAIL)) is not None
    assert _bucket_row(db, login_bucket_key("192.0.2.51", DEFAULT_EMAIL)) is not None


def test_login_throttle_ignores_proxy_headers_when_untrusted(
    client, bootstrap, override_settings
):
    override_settings(trust_proxy_headers=False)
    wrong = {"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
    for _ in range(5):
        assert (
            client.post(
                "/api/v1/auth/login", json=wrong, headers={"X-Real-IP": "203.0.113.44"}
            ).status_code
            == 401
        )
    # Spoofing a different X-Real-IP must NOT escape the fallback socket-peer bucket.
    resp = client.post(
        "/api/v1/auth/login", json=wrong, headers={"X-Real-IP": "203.0.113.45"}
    )
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "login_throttled"


def test_login_throttle_window_expiry_unblocks(client, bootstrap, db, override_settings):
    override_settings(login_max_attempts=5, login_window_seconds=300)
    wrong = {"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json=wrong).status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": PASSWORD}
        ).status_code
        == 429
    )
    key = login_bucket_key("testclient", DEFAULT_EMAIL)
    db.execute(
        text(
            "UPDATE rate_limit_buckets SET window_start = window_start - interval '301 seconds' "
            "WHERE bucket_key = :k"
        ),
        {"k": key},
    )
    db.commit()
    resp = client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    assert _bucket_row(db, key) is None


# ---------------------------------------------------------------------------
# Per-API-key ingestion limits
# ---------------------------------------------------------------------------


def test_ingest_rate_limit_shared_across_ingestion_endpoints(
    admin, project, api_key, make_key, override_settings
):
    override_settings(rate_limit_ingest_per_minute=3)
    key_id = api_key["api_key"]["id"]
    other = make_key(project["id"], "Other key")
    created: list[str] = []

    for index in range(3):
        run_id, trace_id = new_run_ids()
        created.append(run_id)
        resp = admin.client.post(
            "/api/v1/runs",
            headers=api_key["headers"],
            json=run_payload(run_id, trace_id, name=f"rl.run.{index}"),
        )
        assert resp.status_code == 202, resp.text
        assert resp.headers["X-RateLimit-Limit"] == "3"
        assert resp.headers["X-RateLimit-Remaining"] == str(2 - index)
        assert int(resp.headers["X-RateLimit-Reset"]) > 0

    # 4th request on POST /runs -> 429 with retry + accounting headers.
    run_id, trace_id = new_run_ids()
    blocked = admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(run_id, trace_id, name="rl.run.4"),
    )
    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert blocked.headers["X-RateLimit-Limit"] == "3"
    assert blocked.headers["X-RateLimit-Remaining"] == "0"

    # PATCH / end / batch share the same ingestion bucket.
    patch = admin.client.patch(
        f"/api/v1/runs/{created[0]}",
        headers=api_key["headers"],
        json={"metadata": {"x": 1}},
    )
    assert patch.status_code == 429 and patch.json()["error"]["code"] == "rate_limited"
    end = admin.client.post(
        f"/api/v1/runs/{created[0]}/end", headers=api_key["headers"], json={}
    )
    assert end.status_code == 429 and end.json()["error"]["code"] == "rate_limited"
    batch = admin.client.post(
        "/api/v1/runs/batch",
        headers=api_key["headers"],
        json={"data_format_version": "1", "events": []},
    )
    assert batch.status_code == 429 and batch.json()["error"]["code"] == "rate_limited"
    assert int(batch.headers["Retry-After"]) >= 1

    # A different API key has its own bucket and still works.
    ok = admin.client.post(
        "/api/v1/runs",
        headers=other["headers"],
        json=run_payload(*new_run_ids(), name="rl.other"),
    )
    assert ok.status_code == 202, ok.text
    assert ok.headers["X-RateLimit-Limit"] == "3"
    assert ok.headers["X-RateLimit-Remaining"] == "2"

    db = SessionLocal()
    try:
        rows = {
            row.bucket_key: row.count
            for row in db.execute(select(RateLimitBucket)).scalars().all()
        }
        assert rows[f"ingest:api_key:{key_id}"] == 7  # 3 allowed + 4 rejected
        assert rows[f"ingest:api_key:{other['api_key']['id']}"] == 1
    finally:
        db.close()


def test_ingest_burst_10k_runs_in_20_batches_not_throttled(
    admin, project, api_key, db, override_settings
):
    override_settings(rate_limit_ingest_per_minute=6000)
    statuses: Counter[int] = Counter()
    accepted = 0
    for batch_index in range(20):
        events = []
        for event_index in range(500):
            run_id, trace_id = new_run_ids()
            events.append(
                {
                    "op": "create",
                    "event_id": f"burst-{batch_index}-{event_index}",
                    "run": {
                        "id": run_id,
                        "trace_id": trace_id,
                        "name": "burst.run",
                        "run_type": "agent",
                    },
                }
            )
        resp = admin.client.post(
            "/api/v1/runs/batch",
            headers=api_key["headers"],
            json={
                "data_format_version": "1",
                "batch_id": str(uuid.uuid4()),
                "events": events,
            },
        )
        statuses[resp.status_code] += 1
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert len(body["accepted"]) == 500 and body["rejected"] == []
        accepted += len(body["accepted"])
    assert statuses == Counter({202: 20})
    assert accepted == 10_000
    db.expire_all()
    assert (
        db.execute(select(func.count()).select_from(IngestionJob)).scalar_one() == 10_000
    )
    key_id = api_key["api_key"]["id"]
    row = _bucket_row(db, f"ingest:api_key:{key_id}")
    assert row is not None and row.count == 20
    assert row.count < 6000
    assert admin.client.get("/api/v1/health").status_code == 200


def test_ingest_100_concurrent_clients_shared_key_not_throttled(admin, project, api_key, db):
    """100 concurrent clients x 2 requests on one key: all 202, no lost increments."""
    key_id = api_key["api_key"]["id"]
    headers = dict(api_key["headers"])
    start = threading.Barrier(100)

    def worker(index: int) -> list[tuple[int, str | None]]:
        out: list[tuple[int, str | None]] = []
        with TestClient(app, raise_server_exceptions=True) as c:
            c.headers.update(headers)
            start.wait(timeout=60)
            for j in range(2):
                run_id, trace_id = new_run_ids()
                resp = c.post(
                    "/api/v1/runs",
                    json=run_payload(run_id, trace_id, name=f"conc.{index}.{j}"),
                )
                out.append((resp.status_code, resp.headers.get("X-RateLimit-Limit")))
        return out

    with ThreadPoolExecutor(max_workers=100) as pool:
        results = list(pool.map(worker, range(100)))
    flat = [item for group in results for item in group]
    assert len(flat) == 200
    counts = Counter(status for status, _limit in flat)
    assert counts == Counter({202: 200}), counts
    assert all(limit == "6000" for _status, limit in flat)

    # Atomic upsert: exactly 200 increments, none lost.
    db.expire_all()
    row = _bucket_row(db, f"ingest:api_key:{key_id}")
    assert row is not None and row.count == 200
    assert (
        db.execute(select(func.count()).select_from(IngestionJob)).scalar_one() == 200
    )


def test_otlp_rate_limit_is_separate_from_ingest(
    admin, project, api_key, override_settings
):
    override_settings(rate_limit_otlp_per_minute=2, rate_limit_ingest_per_minute=1)

    def otlp_payload() -> dict:
        now_ns = int(utcnow().timestamp() * 1_000_000_000)
        return {
            "resourceSpans": [
                {
                    "resource": {"attributes": []},
                    "scopeSpans": [
                        {
                            "scope": {"name": "rl-test", "version": "1.0"},
                            "spans": [
                                {
                                    "traceId": uuid.uuid4().hex,
                                    "spanId": uuid.uuid4().hex[:16],
                                    "name": "rl.span",
                                    "kind": 1,
                                    "startTimeUnixNano": str(now_ns - 1_000_000),
                                    "endTimeUnixNano": str(now_ns),
                                }
                            ],
                        }
                    ],
                }
            ]
        }

    def send_otlp():
        return admin.client.post(
            "/api/v1/otlp/v1/traces",
            headers={"Content-Type": "application/json", **api_key["headers"]},
            json=otlp_payload(),
        )

    for _ in range(2):
        resp = send_otlp()
        assert resp.status_code == 200, resp.text
    assert resp.headers.get("X-RateLimit-Limit") == "2"
    third = send_otlp()
    assert third.status_code == 429, third.text
    assert third.json()["error"]["code"] == "rate_limited"
    assert third.headers["X-RateLimit-Limit"] == "2"
    assert 1 <= int(third.headers["Retry-After"]) <= 60

    # The ingest bucket is untouched: one run is still allowed, the second is not.
    first_run = admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], json=run_payload(*new_run_ids())
    )
    assert first_run.status_code == 202, first_run.text
    second_run = admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], json=run_payload(*new_run_ids())
    )
    assert second_run.status_code == 429
    assert second_run.json()["error"]["code"] == "rate_limited"


def test_feedback_rate_limit_api_key_and_user_buckets(
    admin, project, api_key, make_key, drain, db, override_settings
):
    run_id = _create_run(admin, api_key)
    drain()
    override_settings(rate_limit_feedback_per_minute=2)
    other = make_key(project["id"], "Feedback key")

    def fb_key():
        return admin.client.post(
            "/api/v1/feedback",
            headers=api_key["headers"],
            json={"run_id": run_id, "key": "quality", "score": 1},
        )

    for _ in range(2):
        resp = fb_key()
        assert resp.status_code == 201, resp.text
    blocked = fb_key()
    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert blocked.headers["X-RateLimit-Limit"] == "2"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60

    # A different API key is unaffected.
    other_resp = admin.client.post(
        "/api/v1/feedback",
        headers=other["headers"],
        json={"run_id": run_id, "key": "quality", "score": 1},
    )
    assert other_resp.status_code == 201, other_resp.text

    # Cookie-session feedback uses a per-user bucket, separate from the key bucket.
    def fb_user():
        return admin.client.post(
            "/api/v1/feedback",
            json={"run_id": run_id, "project_id": project["id"], "key": "quality", "score": 1},
        )

    for _ in range(2):
        resp = fb_user()
        assert resp.status_code == 201, resp.text
    blocked_user = fb_user()
    assert blocked_user.status_code == 429
    assert blocked_user.json()["error"]["code"] == "rate_limited"

    db.expire_all()
    assert int(db.execute(select(func.count()).select_from(Feedback)).scalar_one()) == 5
    keys = {
        row.bucket_key: row.count
        for row in db.execute(select(RateLimitBucket)).scalars().all()
    }
    assert keys[f"feedback:api_key:{api_key['api_key']['id']}"] == 3
    assert keys[f"feedback:user:{admin.user['id']}"] == 3
    assert keys[f"feedback:api_key:{other['api_key']['id']}"] == 1


# ---------------------------------------------------------------------------
# Per-user query / export limits
# ---------------------------------------------------------------------------


def _drain_query_bucket(db, user_id: str) -> None:
    db.execute(
        text("DELETE FROM rate_limit_buckets WHERE bucket_key = :k"),
        {"k": f"query:user:{user_id}"},
    )
    db.commit()


def test_query_limit_shared_across_read_endpoints(admin, project, member, db, override_settings):
    override_settings(rate_limit_query_per_minute=4)
    pid = project["id"]
    for _ in range(2):
        assert admin.client.get(f"/api/v1/dashboard?project_id={pid}").status_code == 200
    assert admin.client.get(f"/api/v1/traces?project_id={pid}").status_code == 200
    threads = admin.client.get(f"/api/v1/threads?project_id={pid}")
    assert threads.status_code == 200
    assert threads.headers["X-RateLimit-Limit"] == "4"
    assert threads.headers["X-RateLimit-Remaining"] == "0"

    blocked = admin.client.get(f"/api/v1/traces?project_id={pid}")
    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60
    assert blocked.headers["X-RateLimit-Limit"] == "4"
    assert blocked.headers["X-RateLimit-Remaining"] == "0"
    assert int(blocked.headers["X-RateLimit-Reset"]) > 0

    # Trace detail / run detail / thread detail / feedback list all share it.
    for path in (
        f"/api/v1/traces/{'a' * 32}?project_id={pid}",
        f"/api/v1/threads/some-thread?project_id={pid}",
        f"/api/v1/feedback?project_id={pid}",
        f"/api/v1/runs/some-run-0001?project_id={pid}",
    ):
        resp = admin.client.get(path)
        assert resp.status_code == 429, (path, resp.text)
        assert resp.json()["error"]["code"] == "rate_limited"

    # Another user (member) has an independent bucket.
    other = member["client"].get(f"/api/v1/dashboard?project_id={pid}")
    assert other.status_code == 200, other.text

    # Export uses a separate bucket, not the exhausted query bucket.
    export = admin.client.get(f"/api/v1/projects/{pid}/export")
    assert export.status_code == 200, export.text
    assert export.headers["X-RateLimit-Limit"] == "60"


def test_normal_dashboard_browsing_flow_not_throttled(admin, project):
    """Default query quota (1200/min) leaves ample headroom for browser flows."""
    settings = get_settings()
    assert settings.rate_limit_query_per_minute == 1200
    pid = project["id"]
    for _ in range(8):
        assert admin.client.get(f"/api/v1/dashboard?project_id={pid}").status_code == 200
        assert admin.client.get(f"/api/v1/traces?project_id={pid}").status_code == 200
        assert admin.client.get(f"/api/v1/threads?project_id={pid}").status_code == 200
        assert admin.client.get(f"/api/v1/feedback?project_id={pid}").status_code == 200


def test_export_limit_separate_from_query(admin, project, override_settings):
    override_settings(rate_limit_export_per_minute=1)
    pid = project["id"]
    first = admin.client.get(f"/api/v1/projects/{pid}/export")
    assert first.status_code == 200, first.text
    assert first.headers["X-RateLimit-Limit"] == "1"
    assert first.headers["X-RateLimit-Remaining"] == "0"

    second = admin.client.get(f"/api/v1/projects/{pid}/export")
    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(second.headers["Retry-After"]) <= 60
    assert second.headers["X-RateLimit-Limit"] == "1"

    # Dashboard queries are unaffected by the exhausted export bucket.
    assert admin.client.get(f"/api/v1/dashboard?project_id={pid}").status_code == 200
    assert admin.client.get(f"/api/v1/traces?project_id={pid}").status_code == 200


def test_rate_limit_unit_fixed_window_headers_and_rollover(db):
    now = utcnow()
    first = consume(db, "unit:atomic", limit=2, window_seconds=60, now=now, cleanup=False)
    assert first.allowed and first.count == 1 and first.remaining == 1
    assert first.retry_after == 0 and "Retry-After" not in first.headers()
    assert first.headers()["X-RateLimit-Limit"] == "2"
    assert first.headers()["X-RateLimit-Remaining"] == "1"

    second = consume(db, "unit:atomic", limit=2, window_seconds=60, now=now, cleanup=False)
    assert second.allowed and second.count == 2 and second.remaining == 0

    third = consume(db, "unit:atomic", limit=2, window_seconds=60, now=now, cleanup=False)
    assert not third.allowed and third.count == 3 and third.remaining == 0
    assert third.retry_after == 60
    assert third.headers()["Retry-After"] == "60"

    # 30 s later the window is still the same; Retry-After counts down.
    later = consume(
        db, "unit:atomic", limit=2, window_seconds=60, now=now + timedelta(seconds=30), cleanup=False
    )
    assert not later.allowed and later.retry_after == 30
    assert later.reset_at == first.reset_at

    # Once the window has fully elapsed the bucket restarts at one.
    rolled = consume(
        db, "unit:atomic", limit=2, window_seconds=60, now=now + timedelta(seconds=60), cleanup=False
    )
    assert rolled.allowed and rolled.count == 1 and rolled.remaining == 1
    row = _bucket_row(db, "unit:atomic")
    assert row is not None and row.count == 1

    # reset_bucket deletes only the requested key.
    consume(db, "unit:other", limit=1, window_seconds=60, now=now, cleanup=False)
    assert reset_bucket(db, "unit:atomic", commit=True) is True
    assert _bucket_row(db, "unit:atomic") is None
    assert _bucket_row(db, "unit:other") is not None
    assert reset_bucket(db, "unit:missing", commit=True) is False


def test_rate_limit_cleanup_is_bounded(db):
    now = utcnow()
    stale_at = now - timedelta(hours=25)
    old = [
        RateLimitBucket(
            bucket_key=f"stale:{i}", window_start=stale_at, count=1, updated_at=stale_at
        )
        for i in range(5)
    ]
    active = [
        RateLimitBucket(
            bucket_key=f"active:{i}", window_start=now, count=1, updated_at=now
        )
        for i in range(2)
    ]
    recent = RateLimitBucket(
        bucket_key="recent:0",
        window_start=now - timedelta(hours=1),
        count=1,
        updated_at=now - timedelta(hours=1),
    )
    db.add_all(old + active + [recent])
    db.commit()

    assert cleanup_expired(db, now=now, batch=2) == 2
    assert cleanup_expired(db, now=now, batch=2) == 2
    assert cleanup_expired(db, now=now, batch=2) == 1
    assert cleanup_expired(db, now=now, batch=2) == 0
    remaining = {
        row.bucket_key
        for row in db.execute(select(RateLimitBucket)).scalars().all()
    }
    assert remaining == {"active:0", "active:1", "recent:0"}


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


def test_audit_catalogue_recorded_no_secrets_and_paginated(
    admin, project, api_key, drain, db
):
    pid = project["id"]
    org_id = admin.org_id

    # Failed login (with a proxy-attributed IP) + one successful login that was
    # already recorded by the `admin` fixture.
    failed = _new_client()
    try:
        r = failed.post(
            "/api/v1/auth/login",
            json={"email": DEFAULT_EMAIL, "password": "not-the-real-password-9"},
            headers={"X-Real-IP": "203.0.113.77"},
        )
        assert r.status_code == 401
    finally:
        failed.close()

    # project_update
    upd = admin.client.patch(f"/api/v1/projects/{pid}", json={"name": "Hardened Project"})
    assert upd.status_code == 200, upd.text

    # org_rename
    org = admin.client.patch(
        f"/api/v1/organizations/{org_id}", json={"name": "Acme Hardened"}
    )
    assert org.status_code == 200, org.text

    # admin_user_create
    created_user = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": "audit-admin@example.com",
            "name": "Audit Admin",
            "password": "audit-admin-password-1",
            "role": "admin",
        },
    )
    assert created_user.status_code == 201, created_user.text

    # feedback_delete: persist a run, add feedback, delete it.
    run_id = _create_run(admin, api_key)
    drain()
    fb = admin.client.post(
        "/api/v1/feedback",
        headers=api_key["headers"],
        json={"run_id": run_id, "key": "quality", "score": 1, "comment": "ok"},
    )
    assert fb.status_code == 201, fb.text
    feedback_id = fb.json()["feedback"]["id"]
    deleted = admin.client.delete(f"/api/v1/feedback/{feedback_id}?project_id={pid}")
    assert deleted.status_code == 204, deleted.text

    # api_key_rotate + api_key_revoke (api_key_create came from the fixture).
    # Done after the run/feedback work above because rotation revokes the old key.
    old_key_id = api_key["api_key"]["id"]
    rot = admin.client.post(
        f"/api/v1/projects/{pid}/api-keys/{old_key_id}/rotate",
        json={"name": "Rotated hardening key"},
    )
    assert rot.status_code == 200, rot.text
    rotated = rot.json()
    new_key_id = rotated["api_key"]["id"]
    rev = admin.client.delete(f"/api/v1/projects/{pid}/api-keys/{new_key_id}")
    assert rev.status_code == 200, rev.text

    # project_data_delete (last audited action)
    data_del = admin.client.delete(f"/api/v1/projects/{pid}/data?confirm={project['slug']}")
    assert data_del.status_code == 200, data_del.text

    resp = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events", params={"limit": 200}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["limit"] == 200 and body["offset"] == 0
    assert body["has_more"] is False
    items = body["items"]
    assert body["total"] == len(items)
    actions = [item["action"] for item in items]
    required = {
        "bootstrap",
        "login_success",
        "login_failure",
        "project_create",
        "project_update",
        "api_key_create",
        "api_key_rotate",
        "api_key_revoke",
        "org_rename",
        "admin_user_create",
        "feedback_delete",
        "project_data_delete",
    }
    assert required <= set(actions), sorted(set(actions))

    # Newest first (identity tie-break matches created_at order).
    ids = [item["id"] for item in items]
    assert ids == sorted(ids, reverse=True)
    assert items[0]["action"] == "project_data_delete"
    assert all(isinstance(i, int) for i in ids)

    # Event shape + attribution.
    by_action = {}
    for item in items:
        by_action.setdefault(item["action"], []).append(item)
    assert set(items[0]) == {
        "id",
        "organization_id",
        "actor_user_id",
        "actor_type",
        "action",
        "target_type",
        "target_id",
        "ip",
        "metadata",
        "created_at",
    }
    login_fail = by_action["login_failure"][0]
    assert login_fail["actor_user_id"] == admin.user["id"]
    assert login_fail["actor_type"] == "user"
    assert login_fail["ip"] == "203.0.113.77"
    assert login_fail["metadata"]["email"] == DEFAULT_EMAIL
    assert login_fail["metadata"]["reason"] == "invalid_credentials"
    assert login_fail["target_id"] == admin.user["id"]
    assert by_action["bootstrap"][0]["organization_id"] == org_id
    assert by_action["bootstrap"][0]["target_type"] == "organization"
    assert by_action["org_rename"][0]["metadata"] == {
        "old_name": "Acme",
        "new_name": "Acme Hardened",
    }
    assert by_action["api_key_create"][0]["metadata"]["prefix"] == api_key["api_key"]["prefix"]
    assert by_action["api_key_rotate"][0]["metadata"]["rotated_from_id"] == old_key_id
    assert by_action["api_key_revoke"][0]["target_id"] == new_key_id
    assert by_action["admin_user_create"][0]["metadata"]["role"] == "admin"
    assert by_action["feedback_delete"][0]["target_id"] == feedback_id
    assert by_action["project_data_delete"][0]["metadata"]["deleted"]["runs"] == 1

    # No secrets anywhere in the audit trail: passwords, session/CSRF tokens,
    # full API keys (old or rotated), password hashes.
    dump = json.dumps(items)
    secrets = [
        PASSWORD,
        "not-the-real-password-9",
        "audit-admin-password-1",
        api_key["key"],
        rotated["key"],
        admin.client.cookies.get("opensmith_session") or "",
        admin.client.cookies.get("opensmith_csrf") or "",
        "scrypt$",
        "password_hash",
        "Bearer ",
    ]
    for secret in secrets:
        assert secret and secret not in dump, f"secret leaked into audit: {secret[:12]}"

    # action filter
    only_rotate = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events", params={"action": "api_key_rotate"}
    )
    assert only_rotate.status_code == 200
    rot_body = only_rotate.json()
    assert rot_body["total"] == 1
    assert [i["action"] for i in rot_body["items"]] == ["api_key_rotate"]
    assert rot_body["items"][0]["id"] == by_action["api_key_rotate"][0]["id"]

    # pagination: offset/limit walk the same newest-first ordering
    page = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events",
        params={"limit": 3, "offset": 2},
    )
    assert page.status_code == 200
    page_body = page.json()
    assert page_body["total"] == body["total"]
    assert [i["id"] for i in page_body["items"]] == ids[2:5]
    assert page_body["has_more"] is True
    tail = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events",
        params={"limit": 3, "offset": len(items) - 2},
    )
    assert [i["id"] for i in tail.json()["items"]] == ids[-2:]
    assert tail.json()["has_more"] is False
    # unknown action filter -> empty page
    none = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events", params={"action": "does_not_exist"}
    )
    assert none.json() == {
        "items": [],
        "limit": 50,
        "offset": 0,
        "total": 0,
        "has_more": False,
    }
    # invalid pagination -> 422 validation envelope
    bad = admin.client.get(
        f"/api/v1/organizations/{org_id}/audit-events", params={"limit": 0}
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"

    # Audit rows really exist in the DB (append-only table; org-scoped).
    db.expire_all()
    db_total = db.execute(
        select(func.count()).select_from(AuditEvent).where(AuditEvent.organization_id == uuid.UUID(org_id))
    ).scalar_one()
    assert db_total == len(items)


def test_audit_role_access_owner_admin_member_other_org(
    admin, member, other_org, client_factory
):
    org_id = admin.org_id
    path = f"/api/v1/organizations/{org_id}/audit-events"

    # owner (the bootstrap admin) -> 200
    assert admin.client.get(path).status_code == 200

    # org admin role (not instance admin) -> 200
    created = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": "org-admin@example.com",
            "name": "Org Admin",
            "password": "org-admin-password-1",
            "role": "admin",
        },
    )
    assert created.status_code == 201, created.text
    c_admin = client_factory()
    login(c_admin, "org-admin@example.com", "org-admin-password-1")
    resp = c_admin.get(path)
    assert resp.status_code == 200, resp.text
    assert "items" in resp.json()

    # member -> 403 forbidden
    denied = member["client"].get(path)
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "forbidden"

    # user without a membership in the target org -> 404 (no existence leak)
    other = admin.client.get(f"/api/v1/organizations/{other_org['organization_id']}/audit-events")
    assert other.status_code == 404, other.text
    assert other.json()["error"]["code"] == "organization_not_found"

    # malformed org id -> 404 too
    garbage = admin.client.get("/api/v1/organizations/not-a-uuid/audit-events")
    assert garbage.status_code == 404


def test_audit_logout_and_password_change_no_secrets(admin, client_factory):
    new_password = "brand-new-secure-pass-456"
    changed = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": new_password},
    )
    assert changed.status_code == 204, changed.text

    second = client_factory()
    login(second, DEFAULT_EMAIL, new_password)
    old_session_cookie = second.cookies.get("opensmith_session")
    old_csrf_cookie = second.cookies.get("opensmith_csrf")
    assert old_session_cookie and old_csrf_cookie
    logout = second.post("/api/v1/auth/logout")
    assert logout.status_code == 204, logout.text
    assert second.get("/api/v1/auth/me").status_code == 401

    resp = admin.client.get(
        f"/api/v1/organizations/{admin.org_id}/audit-events", params={"limit": 200}
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    actions = [i["action"] for i in items]
    assert "password_change" in actions and "logout" in actions
    pc = next(i for i in items if i["action"] == "password_change")
    assert pc["actor_user_id"] == admin.user["id"]
    assert pc["target_type"] == "user"
    assert "other_sessions_revoked" in pc["metadata"]
    lo = next(i for i in items if i["action"] == "logout")
    assert lo["actor_user_id"] == admin.user["id"]
    assert lo["target_type"] == "user"

    dump = json.dumps(items)
    for secret in (PASSWORD, new_password, old_session_cookie, old_csrf_cookie, "scrypt$"):
        assert secret and secret not in dump


def test_audit_failure_does_not_break_core_mutation(admin, project, db):
    pid = project["id"]
    db.execute(text("ALTER TABLE audit_events RENAME TO audit_events_disabled"))
    db.commit()
    try:
        resp = admin.client.patch(
            f"/api/v1/projects/{pid}", json={"name": "Updated Without Audit"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["project"]["name"] == "Updated Without Audit"
    finally:
        db.execute(text("ALTER TABLE audit_events_disabled RENAME TO audit_events"))
        db.commit()

    # The core update committed even though the audit insert failed.
    shown = admin.client.get(f"/api/v1/projects/{pid}")
    assert shown.status_code == 200
    assert shown.json()["project"]["name"] == "Updated Without Audit"
    # ... and no phantom audit row exists for the failed insert.
    audit = admin.client.get(
        f"/api/v1/organizations/{admin.org_id}/audit-events",
        params={"action": "project_update"},
    )
    assert audit.status_code == 200
    assert audit.json()["items"] == []


# ---------------------------------------------------------------------------
# Redaction expansion
# ---------------------------------------------------------------------------

NEW_SENSITIVE_KEYS = (
    "database_url",
    "connection_string",
    "dsn",
    "jwt",
    "bearer",
    "proxy-authorization",
    "x-api-key",
    "api-key",
    "secret_key",
    "email",
    "phone",
    "phone_number",
    "address",
    "ssn",
    "national_id",
    "date_of_birth",
    "iban",
    "bank_account",
)

CAMEL_VARIANTS = (
    "databaseUrl",
    "connectionString",
    "jwtToken",
    "secretKey",
    "proxyAuthorization",
    "xApiKey",
    "phoneNumber",
    "nationalId",
    "dateOfBirth",
    "bankAccount",
    "userEmail",
)


def test_redaction_new_keys_pii_and_token_usage_unit():
    for key in NEW_SENSITIVE_KEYS:
        assert is_sensitive_key(key), key
        assert key.replace("-", "_") in SENSITIVE_KEYS
    for key in CAMEL_VARIANTS:
        assert is_sensitive_key(key), key

    # Token-usage style keys must never be redacted.
    for key in (
        "token_usage",
        "tokens",
        "token_count",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "prompt_tokens",
        "completion_tokens",
        "max_tokens",
        "max_completion_tokens",
    ):
        assert not is_sensitive_key(key), key

    structure = {
        "safe": "keep",
        "prompt": "hello",
        "database_url": "postgresql://user:pass@db.local/opensmith",
        "connectionString": "Host=db;Username=u;Password=p",
        "dsn": "postgres://u:p@db/opensmith",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "bearer": "Bearer abc.def.ghi",
        "proxy-authorization": "Basic dXNlcjpwYXNz",
        "x-api-key": "sk-live-123456",
        "api-key": "sk-live-abcdef",
        "secret_key": "super-secret-signing-key",
        "email": "person@example.com",
        "userEmail": "other@example.com",
        "phone": "+1-555-0100",
        "phone_number": "+1-555-0101",
        "phoneNumber": "+1-555-0102",
        "address": "1 Main Street",
        "ssn": "000-00-0000",
        "national_id": "ID-123456",
        "date_of_birth": "1990-01-01",
        "iban": "DE89370400440532013000",
        "bank_account": "1234567890",
        "token_usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13},
        "tokens": 12,
        "token_count": 3,
        "input_tokens": 9,
        "output_tokens": 4,
        "total_tokens": 13,
        "cached_tokens": 2,
        "reasoning_tokens": 1,
        "prompt_tokens": 7,
        "completion_tokens": 4,
        "max_tokens": 100,
        "max_completion_tokens": 100,
        "user_id": "u-1",
        "model": "gpt-4o-mini",
        "nested": {"email": "nested@example.com", "keep": "yes"},
        "list": [{"dsn": "postgres://x"}, {"ok": True}],
    }
    redacted = redact_structure(structure)
    assert redacted["safe"] == "keep" and redacted["prompt"] == "hello"
    for key in (
        "database_url", "connectionString", "dsn", "jwt", "bearer",
        "proxy-authorization", "x-api-key", "api-key", "secret_key", "email",
        "userEmail", "phone", "phone_number", "phoneNumber", "address", "ssn",
        "national_id", "date_of_birth", "iban", "bank_account",
    ):
        assert redacted[key] == REDACTED, key
    assert redacted["nested"] == {"email": REDACTED, "keep": "yes"}
    assert redacted["list"] == [{"dsn": REDACTED}, {"ok": True}]
    for key in (
        "token_usage", "tokens", "token_count", "input_tokens", "output_tokens",
        "total_tokens", "cached_tokens", "reasoning_tokens", "prompt_tokens",
        "completion_tokens", "max_tokens", "max_completion_tokens",
    ):
        assert redacted[key] == structure[key], key
    assert redacted["user_id"] == "u-1" and redacted["model"] == "gpt-4o-mini"

    # Non-sensitive lookalikes are not over-redacted; documented prefix matches
    # (e.g. email_template, jwt_algorithm) are intentionally redacted.
    assert is_sensitive_key("phonebook") is False
    assert is_sensitive_key("database") is False
    assert is_sensitive_key("email_template") is True
    assert is_sensitive_key("jwt_algorithm") is True

    # Documented limitation: free-text secrets / PII under innocuous key names
    # are NOT detected (field-name redaction is not full DLP).
    free_text = {
        "prompt": "contact jane@example.com, password=hunter2, postgres://u:p@h/db",
        "note": "Authorization: Bearer leaktoken",
        "error": {"message": "failed to connect postgresql://u:p@h/db"},
    }
    assert redact_structure(free_text) == free_text

    settings = get_settings()
    sanitized = sanitize_payload_fields(
        {
            "inputs": structure,
            "token_usage": {"input_tokens": 9, "total_tokens": 13},
            "tags": ["email", "safe"],
            "token_count": 3,
        },
        settings,
    )
    assert sanitized["inputs"]["email"] == REDACTED
    assert sanitized["inputs"]["token_usage"] == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}
    # `token_usage` is not a REDACT_FIELDS member: it is passed through untouched.
    assert sanitized["token_usage"] == {"input_tokens": 9, "total_tokens": 13}
    assert sanitized["tags"] == ["email", "safe"]


def test_redaction_end_to_end_new_keys_and_token_usage_intact(
    admin, project, api_key, drain, db
):
    run_id, trace_id = new_run_ids()
    secrets = {
        "database_url": "postgresql://svc:DbPassw0rd!@db.internal:5432/opensmith",
        "dsn": "postgres://svc:DbPassw0rd!@db.internal/opensmith",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.endtoend.payload",
        "bearer": "Bearer end-to-end-bearer-value",
        "secret_key": "end-to-end-signing-secret",
        "email": "pii-person@example.com",
        "phone": "+1-555-0199",
        "address": "42 PII Lane",
        "national_id": "NAT-998877",
        "date_of_birth": "1988-08-08",
        "iban": "DE89370400440532013000",
        "bank_account": "0099887766",
    }
    body = run_payload(
        run_id,
        trace_id,
        name="redaction.endtoend",
        status="succeeded",
        inputs={
            **secrets,
            "connection_string": "Server=db;User Id=svc;Password=DbPassw0rd!",
            "proxy-authorization": "Basic cHJveHk6c2VjcmV0",
            "x-api-key": "sk-e2e-apikey",
            "api-key": "sk-e2e-apikey-2",
            "ssn": "111-22-3333",
            "phone_number": "+1-555-0198",
            "safe": "keep-me",
            "token_usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13},
            "nested": {"email": "nested-pii@example.com", "ok": True},
        },
        outputs={"ssn": "999-88-7777", "answer": "visible"},
        metadata={
            "email": "meta-pii@example.com",
            "tokens": 12,
            "token_count": 3,
            "total_tokens": 12,
            "prompt_tokens": 7,
            "completion_tokens": 5,
            "max_tokens": 100,
            "token_usage": {"input_tokens": 9, "total_tokens": 13},
            "keep": "yes",
        },
        events=[
            {
                "event_id": "e-redact-1",
                "name": "step",
                "attributes": {
                    "email": "event-pii@example.com",
                    "authorization": "Bearer event-secret",
                    "safe": "evt-ok",
                    "token_usage": {"input_tokens": 3},
                },
            }
        ],
        token_usage={"input_tokens": 9, "output_tokens": 4},
    )
    resp = admin.client.post("/api/v1/runs", headers=api_key["headers"], json=body)
    assert resp.status_code == 202, resp.text
    drain()

    run = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").json()["run"]
    inp = run["inputs"]
    for key in (
        "database_url", "dsn", "jwt", "bearer", "secret_key", "email", "phone",
        "address", "national_id", "date_of_birth", "iban", "bank_account",
        "connection_string", "proxy-authorization", "x-api-key", "api-key",
        "ssn", "phone_number",
    ):
        assert inp[key] == REDACTED, (key, inp.get(key))
    assert inp["safe"] == "keep-me"
    assert inp["nested"] == {"email": REDACTED, "ok": True}
    assert inp["token_usage"] == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}
    assert run["outputs"] == {"ssn": REDACTED, "answer": "visible"}
    meta = run["metadata"]
    assert meta["email"] == REDACTED and meta["keep"] == "yes"
    for key in ("tokens", "token_count", "total_tokens", "prompt_tokens", "completion_tokens", "max_tokens"):
        assert meta[key] == body["metadata"][key], key
    assert meta["token_usage"] == {"input_tokens": 9, "total_tokens": 13}
    attrs = run["events"][0]["attributes"]
    assert attrs["email"] == REDACTED and attrs["authorization"] == REDACTED
    assert attrs["safe"] == "evt-ok" and attrs["token_usage"] == {"input_tokens": 3}
    # Run-level token accounting is untouched by redaction.
    assert run["token_usage"]["input_tokens"] == 9
    assert run["token_usage"]["output_tokens"] == 4
    assert run["token_usage"]["total_tokens"] == 13

    # Nothing sensitive survived in the persisted run row (and job payloads
    # were cleared after successful processing).
    db.expire_all()
    row = db.execute(select(Run).where(Run.id == run_id)).scalar_one()
    dumped = json.dumps(
        {
            "inputs": row.inputs,
            "outputs": row.outputs,
            "metadata": row.metadata_,
            "events": row.events,
        }
    )
    for secret in (
        *secrets.values(),
        "DbPassw0rd!",
        "cHJveHk6c2VjcmV0",
        "sk-e2e-apikey",
        "nested-pii@example.com",
        "meta-pii@example.com",
        "event-pii@example.com",
        "111-22-3333",
        "999-88-7777",
        "event-secret",
    ):
        assert secret not in dumped, f"secret survived redaction: {secret[:16]}"


# ---------------------------------------------------------------------------
# Password policy
# ---------------------------------------------------------------------------


def test_password_policy_unit():
    # Existing policy: 10..200 characters.
    assert password_policy_error("short") == "must be at least 10 characters"
    assert password_policy_error("a" * 9) == "must be at least 10 characters"
    assert password_policy_error("a" * 10) is None
    assert password_policy_error("a" * 200) is None
    assert password_policy_error("a" * 201) == "must be at most 200 characters"
    # Safe strengthening: whitespace-only and password == email are rejected.
    assert password_policy_error(" " * 12) == "must not be only whitespace"
    assert password_policy_error("\t\n" * 6) == "must not be only whitespace"
    assert (
        password_policy_error("Admin@Example.com", email="admin@example.com")
        == "must not be the same as the account email"
    )
    # Email comparison is case-insensitive and ignores surrounding whitespace.
    assert (
        password_policy_error(" Admin@Example.com ", email="admin@example.com")
        == "must not be the same as the account email"
    )
    # Existing fixtures/accounts remain valid; passwords are not trimmed.
    assert password_policy_error("admin-password-123", email="admin@example.com") is None
    assert password_policy_error(" admin-password-123", email="admin@example.com") is None
    assert password_policy_error("admin-password-123 ", email="admin@example.com") is None
    assert password_policy_error(" member-password-123", email="member@example.com") is None
    assert password_policy_error("a" * 12, email="some-other@example.com") is None

    # scrypt storage/verification kept.
    stored = hash_password("admin-password-123")
    assert stored.startswith("scrypt$") and "admin-password-123" not in stored
    assert verify_password("admin-password-123", stored) is True
    assert verify_password("wrong", stored) is False


def test_password_policy_bootstrap_rejects_whitespace_and_email(client, db):
    good = {"email": "first@example.com", "name": "First", "organization_name": "First Org"}
    ws = client.post(
        "/api/v1/auth/bootstrap", json={**good, "password": " " * 12}
    )
    assert ws.status_code == 422, ws.text
    assert "password" in ws.json()["error"]["fields"]

    eq = client.post(
        "/api/v1/auth/bootstrap", json={**good, "password": "first@example.com"}
    )
    assert eq.status_code == 422, eq.text
    assert eq.json()["error"]["fields"]["password"] == "must not be the same as the account email"
    assert db.execute(select(func.count()).select_from(User)).scalar_one() == 0

    # Compatible password (like the fixtures) still bootstraps and logs in.
    ok = client.post(
        "/api/v1/auth/bootstrap", json={**good, "password": "admin-password-123"}
    )
    assert ok.status_code == 201, ok.text
    user = db.execute(select(User).where(User.email == "first@example.com")).scalar_one()
    assert user.password_hash.startswith("scrypt$")
    assert "admin-password-123" not in user.password_hash
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "first@example.com", "password": "admin-password-123"},
        ).status_code
        == 200
    )


def test_password_policy_admin_create_user(admin, client_factory):
    def create(email: str, password: str):
        return admin.client.post(
            "/api/v1/admin/users",
            json={"email": email, "name": "Policy User", "password": password, "role": "member"},
        )

    ws = create("ws-policy@example.com", " " * 12)
    assert ws.status_code == 422, ws.text
    assert "password" in ws.json()["error"]["fields"]

    eq = create("eq-policy@example.com", "eq-policy@example.com")
    assert eq.status_code == 422, eq.text
    assert eq.json()["error"]["fields"]["password"] == "must not be the same as the account email"

    ok = create("ok-policy@example.com", "ok-policy-password-1")
    assert ok.status_code == 201, ok.text
    c = client_factory()
    assert login(c, "ok-policy@example.com", "ok-policy-password-1")["user"]["email"] == "ok-policy@example.com"


def test_password_policy_change_password(admin, client_factory):
    new_password = "a-new-valid-password-2"
    eq = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": DEFAULT_EMAIL},
    )
    assert eq.status_code == 422, eq.text
    assert eq.json()["error"]["fields"]["new_password"] == "must not be the same as the account email"

    ws = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": " " * 12},
    )
    assert ws.status_code == 422, ws.text
    assert "new_password" in ws.json()["error"]["fields"]

    # Current password was not changed by the rejected attempts.
    c = client_factory()
    login(c, DEFAULT_EMAIL, PASSWORD)

    changed = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": new_password},
    )
    assert changed.status_code == 204, changed.text

    fresh = client_factory()
    assert login(fresh, DEFAULT_EMAIL, new_password)["user"]["email"] == DEFAULT_EMAIL
    old = client_factory()
    old_resp = old.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": PASSWORD}
    )
    assert old_resp.status_code == 401
