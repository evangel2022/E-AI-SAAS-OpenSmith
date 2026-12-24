"""System endpoints, bootstrap, login/session/CSRF, password changes, rate limits."""

from __future__ import annotations

from datetime import timedelta

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text

from app.config import APP_VERSION, BACKEND_DIR, DATA_FORMAT_VERSION, get_settings
from app.models import Organization, User, UserSession, WorkerHeartbeat, Workspace
from app.security import (
    csrf_token_hash,
    hash_password,
    session_token_hash,
    verify_password,
)
from app.timeutil import iso, utcnow
from conftest import (
    DEFAULT_BOOTSTRAP,
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    login,
)


# ---------------------------------------------------------------------------
# Public system endpoints
# ---------------------------------------------------------------------------


def test_health_is_public_and_does_not_need_db(client):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == APP_VERSION == "0.1.1"
    assert body["time"].endswith("Z")


def test_meta_before_bootstrap(client):
    resp = client.get("/api/v1/meta")
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == "0.1.1"
    assert body["data_format_version"] == DATA_FORMAT_VERSION == "1"
    assert body["bootstrap_required"] is True
    assert body["otlp"] == {
        "transport": "http",
        "protocols": ["http/protobuf", "http/json"],
        "endpoint": "/api/v1/otlp/v1/traces",
        "endpoint_base": "/api/v1/otlp",
    }
    limits = body["limits"]
    assert limits["max_payload_bytes"] == 262144
    assert limits["max_batch_bytes"] == 1048576
    assert limits["max_batch_events"] == 500
    assert limits["max_string_chars"] == 65536
    assert limits["otlp_max_body_bytes"] == 4194304


def test_meta_after_bootstrap(admin):
    body = admin.client.get("/api/v1/meta").json()
    assert body["bootstrap_required"] is False


def test_ready_without_worker_heartbeat_is_degraded_but_200(admin):
    resp = admin.client.get("/api/v1/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["migrations"] == "ok"
    assert body["checks"]["worker"] == {"status": "unknown", "last_seen_at": None}
    assert body["version"] == "0.1.1"
    assert body["time"].endswith("Z")


def test_ready_with_fresh_heartbeat_is_ok(admin, db):
    now = utcnow()
    db.add(
        WorkerHeartbeat(
            worker_id="test-worker-1",
            hostname="test",
            pid=123,
            started_at=now,
            last_heartbeat_at=now,
            info={},
        )
    )
    db.commit()
    body = admin.client.get("/api/v1/ready").json()
    assert body["status"] == "ok"
    assert body["checks"]["worker"]["status"] == "ok"
    assert body["checks"]["worker"]["last_seen_at"] is not None


def test_ready_with_stale_heartbeat_is_degraded(admin, db):
    old = utcnow() - timedelta(seconds=120)
    db.add(
        WorkerHeartbeat(
            worker_id="test-worker-old",
            hostname="test",
            pid=123,
            started_at=old,
            last_heartbeat_at=old,
            info={},
        )
    )
    db.commit()
    body = admin.client.get("/api/v1/ready").json()
    assert body["status"] == "degraded"
    assert body["checks"]["worker"]["status"] == "stale"


def test_ready_returns_503_when_migrations_not_at_head(admin, db):
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head is not None
    try:
        db.execute(text("UPDATE alembic_version SET version_num = 'bogus_rev'"))
        db.commit()
        resp = admin.client.get("/api/v1/ready")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["checks"]["database"] == "ok"
        assert body["checks"]["migrations"] == "error"
        assert body["error"]["code"] == "not_ready"
    finally:
        db.rollback()
        db.execute(
            text("UPDATE alembic_version SET version_num = :head"), {"head": head}
        )
        db.commit()
    assert admin.client.get("/api/v1/ready").status_code == 200


def test_openapi_and_docs_available(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    schema = resp.json()
    assert schema["info"]["version"] == "0.1.1"
    paths = schema["paths"]
    for path in (
        "/api/v1/health",
        "/api/v1/auth/login",
        "/api/v1/auth/bootstrap",
        "/api/v1/runs",
        "/api/v1/runs/batch",
        "/api/v1/runs/{run_id}/end",
        "/api/v1/traces",
        "/api/v1/traces/{trace_id}",
        "/api/v1/dashboard",
        "/api/v1/otlp/v1/traces",
        "/api/v1/projects/{project_id}/export",
        "/api/v1/projects/{project_id}/data",
        "/api/v1/admin/users",
    ):
        assert path in paths, f"missing OpenAPI path {path}"
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 404


# ---------------------------------------------------------------------------
# Error envelope / HTTP edge cases
# ---------------------------------------------------------------------------


def test_unknown_route_uses_error_envelope(client):
    resp = client.get("/api/v1/does-not-exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"]["code"] == "not_found"
    assert isinstance(body["error"]["message"], str)


def test_unsupported_otlp_signals_are_404(client):
    for path in ("/api/v1/otlp/v1/metrics", "/api/v1/otlp/v1/logs"):
        resp = client.post(path, content=b"{}", headers={"Content-Type": "application/json"})
        assert resp.status_code == 404, path
        assert resp.json()["error"]["code"] == "not_found"


def test_method_not_allowed_uses_error_envelope(client):
    resp = client.delete("/api/v1/health")
    assert resp.status_code == 405
    assert resp.json()["error"]["code"] == "method_not_allowed"


def test_security_headers_present(client):
    resp = client.get("/api/v1/health")
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]
    assert resp.headers.get("X-Request-ID")
    assert resp.headers.get("Cache-Control") == "no-store"


def test_malformed_login_body_is_envelope_422(client):
    resp = client.post("/api/v1/auth/login", json={"email": "a@b.co"})
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"]["code"] == "validation_error"
    assert "password" in body["error"]["fields"]


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def test_bootstrap_creates_admin_org_workspace_no_session(client, db):
    resp = client.post("/api/v1/auth/bootstrap", json=DEFAULT_BOOTSTRAP)
    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {"user", "organization", "workspace"}
    user = body["user"]
    assert user["email"] == DEFAULT_EMAIL
    assert user["is_instance_admin"] is True
    assert "password" not in user and "password_hash" not in user
    org = body["organization"]
    assert org["name"] == "Acme" and org["slug"] == "acme"
    ws = body["workspace"]
    assert ws["organization_id"] == org["id"]
    assert ws["slug"] == "default"
    # Does not log the user in.
    assert client.cookies.get("opensmith_session") is None
    assert client.get("/api/v1/auth/me").status_code == 401

    row = db.execute(select(User)).scalar_one()
    assert row.password_hash.startswith("scrypt$")
    assert DEFAULT_PASSWORD not in row.password_hash
    assert verify_password(DEFAULT_PASSWORD, row.password_hash)
    assert not verify_password("wrong-password-123", row.password_hash)
    assert db.execute(select(Organization)).scalars().all()
    assert db.execute(select(Workspace)).scalars().all()


def test_bootstrap_second_call_returns_409(client, bootstrap):
    resp = client.post("/api/v1/auth/bootstrap", json=DEFAULT_BOOTSTRAP)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "bootstrap_completed"


def test_bootstrap_validation_messages(client):
    resp = client.post(
        "/api/v1/auth/bootstrap",
        json={"email": "not-an-email", "name": "A", "password": "short", "organization_name": ""},
    )
    assert resp.status_code == 422
    fields = resp.json()["error"]["fields"]
    assert "email" in fields and "password" in fields and "organization_name" in fields


def test_password_hashing_is_salted(client):
    h1 = hash_password("same-password-123")
    h2 = hash_password("same-password-123")
    assert h1 != h2
    assert h1.startswith("scrypt$")
    assert verify_password("same-password-123", h1)
    assert verify_password("same-password-123", h2)
    assert not verify_password("same-password-124", h1)


# ---------------------------------------------------------------------------
# Login / session / CSRF
# ---------------------------------------------------------------------------


def test_login_sets_cookie_attributes(client, bootstrap):
    resp = client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email"] == DEFAULT_EMAIL
    assert body["memberships"][0]["role"] == "owner"
    assert body["memberships"][0]["organization_name"] == "Acme"
    assert body["memberships"][0]["user_id"] == body["user"]["id"]
    set_cookies = resp.headers.get_list("set-cookie")
    session_cookie = next(c for c in set_cookies if c.startswith("opensmith_session="))
    csrf_cookie = next(c for c in set_cookies if c.startswith("opensmith_csrf="))
    assert "HttpOnly" in session_cookie
    assert "SameSite=lax" in session_cookie or "SameSite=Lax" in session_cookie
    assert "Path=/" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    assert "Path=/" in csrf_cookie
    assert "Secure" not in session_cookie  # OPENSMITH_COOKIE_SECURE=false in tests


def test_login_wrong_password_and_unknown_email_return_same_401(client, bootstrap):
    for email, password in ((DEFAULT_EMAIL, "wrong-password-000"), ("nobody@example.com", "whatever-12345")):
        resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "unauthorized"
        assert "password" not in resp.text.lower() or "Invalid email or password" in resp.text
        assert client.cookies.get("opensmith_session") is None


def test_me_requires_session(client):
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_me_returns_user_and_memberships(admin):
    resp = admin.client.get("/api/v1/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["id"] == admin.user["id"]
    assert body["user"]["is_instance_admin"] is True
    m = body["memberships"][0]
    assert m["organization_id"] == admin.org_id
    assert m["role"] == "owner"
    assert m["organization_slug"] == "acme"


def test_patch_me_updates_name_and_requires_csrf(admin, client_factory):
    resp = admin.client.patch("/api/v1/auth/me", json={"name": "Renamed Admin"})
    assert resp.status_code == 200
    assert resp.json() == {"user": {**admin.client.get("/api/v1/auth/me").json()["user"], "name": "Renamed Admin"}}

    other = client_factory()
    login(other)
    del other.headers["X-CSRF-Token"]
    resp = other.patch("/api/v1/auth/me", json={"name": "No CSRF"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_failed"

    other.headers["X-CSRF-Token"] = "wrong-token"
    resp = other.patch("/api/v1/auth/me", json={"name": "Wrong CSRF"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_failed"


def test_csrf_header_must_equal_cookie(admin, client_factory):
    other = client_factory()
    login(other)
    csrf = other.cookies.get("opensmith_csrf")
    other.headers["X-CSRF-Token"] = csrf + "x"
    resp = other.post("/api/v1/projects", json={"name": "Should fail"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_failed"


def test_csrf_cookie_without_session_is_401_not_403(client, bootstrap):
    client.cookies.set("opensmith_csrf", "some-token")
    client.headers["X-CSRF-Token"] = "some-token"
    resp = client.post("/api/v1/projects", json={"name": "No session"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_get_requests_do_not_require_csrf(admin, client_factory):
    other = client_factory()
    login(other)
    other.headers.pop("X-CSRF-Token", None)
    assert other.get("/api/v1/auth/me").status_code == 200
    assert other.get("/api/v1/projects").status_code == 200


def test_session_token_and_csrf_are_hashed_at_rest(admin, db):
    token = admin.client.cookies.get("opensmith_session")
    csrf = admin.client.cookies.get("opensmith_csrf")
    settings = get_settings()
    session = db.execute(select(UserSession).where(UserSession.user_id == admin.user["id"])).scalar_one()
    assert session.token_hash == session_token_hash(token, settings.secret_key)
    assert token != session.token_hash and token not in session.token_hash
    assert session.csrf_token_hash == csrf_token_hash(csrf)
    assert csrf != session.csrf_token_hash
    assert session.revoked_at is None


def test_logout_revokes_session_and_clears_cookies(admin, db, client_factory):
    other = client_factory()
    login(other)
    resp = other.post("/api/v1/auth/logout")
    assert resp.status_code == 204
    assert other.cookies.get("opensmith_session") is None
    assert other.cookies.get("opensmith_csrf") is None
    assert other.get("/api/v1/auth/me").status_code == 401
    sessions = db.execute(select(UserSession).where(UserSession.user_id == admin.user["id"])).scalars().all()
    assert any(s.revoked_at is not None for s in sessions)


def test_logout_requires_csrf(admin, client_factory):
    other = client_factory()
    login(other)
    other.headers.pop("X-CSRF-Token", None)
    resp = other.post("/api/v1/auth/logout")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "csrf_failed"
    assert other.get("/api/v1/auth/me").status_code == 200


# ---------------------------------------------------------------------------
# Change password
# ---------------------------------------------------------------------------


def test_change_password_wrong_current_is_400_validation_error(admin):
    resp = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "not-my-password", "new_password": "brand-new-password-456"},
    )
    assert resp.status_code == 400
    body = resp.json()["error"]
    assert body["code"] == "validation_error"
    assert "current_password" in body["fields"]
    # Session remains valid.
    assert admin.client.get("/api/v1/auth/me").status_code == 200


def test_change_password_validation(client_factory, admin):
    resp = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": "short"},
    )
    assert resp.status_code == 422
    assert "new_password" in resp.json()["error"]["fields"]
    resp = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": DEFAULT_PASSWORD},
    )
    assert resp.status_code == 422
    assert "new_password" in resp.json()["error"]["fields"]


def test_change_password_revokes_other_sessions_keeps_current(admin, client_factory, db):
    second = client_factory()
    login(second)
    assert second.get("/api/v1/auth/me").status_code == 200
    third = client_factory()
    login(third)

    new_password = "brand-new-password-456"
    resp = admin.client.post(
        "/api/v1/auth/change-password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": new_password},
    )
    assert resp.status_code == 204
    # Current session still valid; other sessions revoked.
    assert admin.client.get("/api/v1/auth/me").status_code == 200
    assert second.get("/api/v1/auth/me").status_code == 401
    assert third.get("/api/v1/auth/me").status_code == 401

    # Old password no longer works; new password does.
    fresh = client_factory()
    old_login = fresh.post("/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD})
    assert old_login.status_code == 401
    new_login = fresh.post("/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": new_password})
    assert new_login.status_code == 200
    assert verify_password(new_password, db.execute(select(User)).scalar_one().password_hash)


# ---------------------------------------------------------------------------
# Login rate limiting
# ---------------------------------------------------------------------------


def test_login_rate_limit_returns_429_then_blocks_even_correct_password(client, bootstrap):
    limiter_client = client
    for _ in range(5):
        resp = limiter_client.post(
            "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
        )
        assert resp.status_code == 401
    resp = limiter_client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
    )
    assert resp.status_code == 429
    body = resp.json()["error"]
    assert body["code"] == "login_throttled"
    assert int(resp.headers["Retry-After"]) >= 1
    # Even the correct password is throttled while the window is active.
    resp = limiter_client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert resp.status_code == 429


def test_login_rate_limit_does_not_block_other_accounts(client, bootstrap):
    for _ in range(5):
        client.post(
            "/api/v1/auth/login", json={"email": "throttled@example.com", "password": "wrong-password-000"}
        )
    assert (
        client.post(
            "/api/v1/auth/login", json={"email": "throttled@example.com", "password": "wrong-password-000"}
        ).status_code
        == 429
    )
    resp = client.post(
        "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
    )
    assert resp.status_code == 200


def test_successful_login_resets_rate_limit_counter(client, bootstrap):
    for _ in range(4):
        assert (
            client.post(
                "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
            ).status_code
            == 401
        )
    assert (
        client.post(
            "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": DEFAULT_PASSWORD}
        ).status_code
        == 200
    )
    # Counter was reset, so another 5 failures are needed before throttling.
    for _ in range(4):
        assert (
            client.post(
                "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
            ).status_code
            == 401
        )
    assert (
        client.post(
            "/api/v1/auth/login", json={"email": DEFAULT_EMAIL, "password": "wrong-password-000"}
        ).status_code
        == 401
    )


# ---------------------------------------------------------------------------
# API keys are not web credentials
# ---------------------------------------------------------------------------


def test_api_key_is_not_accepted_as_web_session(admin, project, api_key, client_factory):
    c = client_factory()
    c.headers.update(api_key["headers"])
    assert c.get("/api/v1/auth/me").status_code == 401
    assert c.get("/api/v1/projects").status_code == 401
    # Cookie sessions are not accepted for ingestion (no API key).
    resp = admin.client.post("/api/v1/runs", json={"name": "x", "run_type": "agent"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"
