"""Pytest fixtures for the OpenSmith backend test-suite.

The suite runs against a REAL PostgreSQL database (TEST_DATABASE_URL, default:
the dedicated opensmith-test-pg container at 127.0.0.1:55432).  It drops and
recreates the ``public`` schema once per session, applies the Alembic
migrations, and truncates all application tables between tests.  It is safe to
run repeatedly.  No SQLite substitute is used anywhere.
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test",
)

# IMPORTANT: configure the environment BEFORE importing the application.
os.environ["OPENSMITH_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["OPENSMITH_ENV"] = "test"
os.environ["OPENSMITH_SECRET_KEY"] = (
    "opensmith-test-secret-key-0123456789abcdef0123456789abcdef"
)
os.environ["OPENSMITH_COOKIE_SECURE"] = "false"
os.environ["OPENSMITH_WORKER_CONCURRENCY"] = "4"
os.environ["OPENSMITH_WORKER_POLL_INTERVAL"] = "0.05"
os.environ["OPENSMITH_WORKER_HEARTBEAT_INTERVAL_SECONDS"] = "0.2"
os.environ["OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS"] = "30"
os.environ["OPENSMITH_JOB_LEASE_SECONDS"] = "30"
os.environ["OPENSMITH_JOB_MAX_ATTEMPTS"] = "4"
os.environ["OPENSMITH_JOB_BACKOFF_BASE_SECONDS"] = "0.05"
os.environ["OPENSMITH_JOB_BACKOFF_MAX_SECONDS"] = "0.2"
os.environ["OPENSMITH_RUN_TIMEOUT_SECONDS"] = "86400"
os.environ["OPENSMITH_RETENTION_SCAN_SECONDS"] = "300"
os.environ["OPENSMITH_JOB_RETENTION_HOURS"] = "24"
os.environ["OPENSMITH_DEAD_LETTER_RETENTION_HOURS"] = "720"
os.environ["OPENSMITH_MAX_PAYLOAD_BYTES"] = "262144"
os.environ["OPENSMITH_MAX_BATCH_BYTES"] = "1048576"
os.environ["OPENSMITH_MAX_BATCH_EVENTS"] = "500"
os.environ["OPENSMITH_MAX_RUN_BODY_BYTES"] = "524288"
os.environ["OPENSMITH_MAX_FEEDBACK_BODY_BYTES"] = "65536"
os.environ["OPENSMITH_MAX_STRING_CHARS"] = "65536"
os.environ["OPENSMITH_OTLP_MAX_BODY_BYTES"] = "4194304"
os.environ["OPENSMITH_LOGIN_MAX_ATTEMPTS"] = "5"
os.environ["OPENSMITH_LOGIN_WINDOW_SECONDS"] = "300"
os.environ["OPENSMITH_TRUST_PROXY_HEADERS"] = "true"
os.environ["OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE"] = "6000"
os.environ["OPENSMITH_RATE_LIMIT_OTLP_PER_MINUTE"] = "1200"
os.environ["OPENSMITH_RATE_LIMIT_FEEDBACK_PER_MINUTE"] = "600"
os.environ["OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE"] = "1200"
os.environ["OPENSMITH_RATE_LIMIT_EXPORT_PER_MINUTE"] = "60"
os.environ.pop("OPENSMITH_REDACT_KEYS", None)
os.environ.pop("OPENSMITH_PRICES_PATH", None)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import get_settings, reset_settings_cache  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Organization,
    Project,
    Workspace,
)
from app.security import new_uuid  # noqa: E402
from app.timeutil import utcnow  # noqa: E402
from app.worker import run_due_jobs  # noqa: E402

DEFAULT_EMAIL = "admin@example.com"
DEFAULT_NAME = "Admin"
DEFAULT_PASSWORD = "admin-password-123"
DEFAULT_ORG = "Acme"
DEFAULT_BOOTSTRAP = {
    "email": DEFAULT_EMAIL,
    "name": DEFAULT_NAME,
    "password": DEFAULT_PASSWORD,
    "organization_name": DEFAULT_ORG,
}

APP_TABLES = [
    "audit_events",
    "rate_limit_buckets",
    "worker_heartbeats",
    "ingestion_batches",
    "ingestion_jobs",
    "feedback",
    "runs",
    "traces",
    "threads",
    "api_keys",
    "projects",
    "user_sessions",
    "memberships",
    "users",
    "workspaces",
    "organizations",
]


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


@pytest.fixture(scope="session", autouse=True)
def _database_schema():
    """Recreate the public schema and apply Alembic migrations once."""

    admin_engine = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    with admin_engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    admin_engine.dispose()

    command.upgrade(_alembic_config(), "head")
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean_state(_database_schema):
    """Truncate every application table (including shared rate-limit + audit
    state) before each test, so tests are isolated from one another."""

    # Clean before the test as well, so a previously interrupted run can't leak.
    with engine.begin() as conn:
        conn.execute(
            text("TRUNCATE TABLE " + ", ".join(APP_TABLES) + " RESTART IDENTITY CASCADE")
        )
    yield


@pytest.fixture
def settings():
    return get_settings()


@pytest.fixture
def override_settings():
    """Temporarily mutate the cached Settings object (restored afterwards)."""

    s = get_settings()
    saved: dict[str, object] = {}

    def _set(**kwargs):
        for key, value in kwargs.items():
            if key not in saved:
                saved[key] = getattr(s, key)
            setattr(s, key, value)
        return s

    yield _set
    for key, value in saved.items():
        setattr(s, key, value)


@pytest.fixture
def client_factory():
    """Factory for independent TestClient instances (separate cookie jars)."""

    clients: list[TestClient] = []

    def _make() -> TestClient:
        c = TestClient(app, raise_server_exceptions=True)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.close()


@pytest.fixture
def client(client_factory):
    return client_factory()


def login(client: TestClient, email: str = DEFAULT_EMAIL, password: str = DEFAULT_PASSWORD) -> dict:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    csrf = client.cookies.get("opensmith_csrf")
    assert csrf
    client.headers["X-CSRF-Token"] = csrf
    return resp.json()


@pytest.fixture
def bootstrap(client):
    resp = client.post("/api/v1/auth/bootstrap", json=DEFAULT_BOOTSTRAP)
    assert resp.status_code == 201, resp.text
    return resp.json()


class Admin:
    def __init__(self, client, data):
        self.client = client
        self.user = data["user"]
        self.organization = data["organization"]
        self.workspace = data["workspace"]
        self.email = DEFAULT_EMAIL
        self.password = DEFAULT_PASSWORD
        self.csrf = client.cookies.get("opensmith_csrf")

    @property
    def org_id(self):
        return self.organization["id"]


@pytest.fixture
def admin(client, bootstrap):
    login(client, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    return Admin(client, bootstrap)


def _create_project(admin: Admin, name: str = "Support Copilot", **extra) -> dict:
    payload = {"name": name, **extra}
    resp = admin.client.post("/api/v1/projects", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["project"]


def _create_key(admin: Admin, project_id: str, name: str = "Test key") -> dict:
    resp = admin.client.post(
        f"/api/v1/projects/{project_id}/api-keys", json={"name": name}
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return {
        "key": body["key"],
        "api_key": body["api_key"],
        "headers": {"Authorization": f"Bearer {body['key']}"},
    }


@pytest.fixture
def project(admin):
    return _create_project(admin)


@pytest.fixture
def api_key(admin, project):
    return _create_key(admin, project["id"])


@pytest.fixture
def make_project(admin):
    def _make(name="Second Project", **extra) -> dict:
        return _create_project(admin, name, **extra)

    return _make


@pytest.fixture
def make_key(admin):
    def _make(project_id: str, name: str = "Key") -> dict:
        return _create_key(admin, project_id, name)

    return _make


@pytest.fixture
def member(admin, client_factory):
    """A read-only member of the admin's organisation, with a logged-in client."""

    email = "member@example.com"
    password = "member-password-123"
    resp = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": email,
            "name": "Member User",
            "password": password,
            "role": "member",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    c = client_factory()
    login(c, email, password)
    return {
        "client": c,
        "user": body["user"],
        "membership": body["membership"],
        "email": email,
        "password": password,
        "csrf": c.cookies.get("opensmith_csrf"),
    }


@pytest.fixture
def db():
    session: Session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def drain():
    """Process all currently-due jobs; optional injected ``now`` for retries."""

    def _drain(now: datetime | None = None, limit: int | None = None) -> dict:
        return run_due_jobs(get_settings(), now=now, limit=limit)

    return _drain


@pytest.fixture
def no_worker():
    """Guard used by tests that must not run the worker implicitly."""

    return None


@pytest.fixture
def other_org(db):
    """A second organisation/workspace/project inserted directly (no API exists
    to create organisations), used for isolation tests."""

    now = utcnow()
    org = Organization(id=new_uuid(), name="Other Org", slug=f"other-org-{uuid.uuid4().hex[:6]}", created_at=now, updated_at=now)
    db.add(org)
    db.flush()
    ws = Workspace(id=new_uuid(), organization_id=org.id, name="Default", slug="default", created_at=now)
    db.add(ws)
    db.flush()
    proj = Project(
        id=new_uuid(),
        workspace_id=ws.id,
        organization_id=org.id,
        name="Other Org Project",
        slug=f"other-project-{uuid.uuid4().hex[:6]}",
        description="",
        status="active",
        retention_days=None,
        created_at=now,
        updated_at=now,
    )
    db.add(proj)
    db.commit()
    return {"organization_id": str(org.id), "workspace_id": str(ws.id), "project_id": str(proj.id), "slug": proj.slug}


def run_payload(run_id: str, trace_id: str, **overrides) -> dict:
    """Build a minimal valid POST /runs body."""

    body = {
        "id": run_id,
        "trace_id": trace_id,
        "name": "agent.run",
        "run_type": "agent",
        "status": "running",
    }
    body.update(overrides)
    return body


def new_run_ids() -> tuple[str, str]:
    return uuid.uuid4().hex, uuid.uuid4().hex


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
