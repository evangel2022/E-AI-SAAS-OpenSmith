"""Shared independently-written QA harness for OpenSmith v0.1.1.

This module intentionally does NOT import any product code (backend, SDKs).
It talks to the real Compose stack over HTTP and (for schema-level checks)
through `docker compose exec postgres psql`.

Credentials are read from (in order):
  * environment variables OPENSMITH_ADMIN_EMAIL / OPENSMITH_ADMIN_PASSWORD
  * artifacts/qa/admin-creds.json  {"email": ..., "password": ...}

Run with tests/qa/.venv/Scripts/python.exe.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / "artifacts" / "qa"
ARTIFACTS.mkdir(parents=True, exist_ok=True)
REPORTS = ROOT / "reports"
SCREENSHOTS = ROOT / "docs" / "screenshots"
QA_CREDS = ARTIFACTS / "admin-creds.json"


def _read_dotenv() -> dict[str, str]:
    out: dict[str, str] = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


DOTENV = _read_dotenv()

WEB_URL = os.environ.get("OPENSMITH_WEB_URL") or f"http://127.0.0.1:{DOTENV.get('OPENSMITH_WEB_PORT', '18080')}"
API_URL = os.environ.get("OPENSMITH_API_URL") or f"http://127.0.0.1:{DOTENV.get('OPENSMITH_API_PORT', '18000')}/api/v1"
WEB_API_URL = f"{WEB_URL.rstrip('/')}/api/v1"

PG_HOST = os.environ.get("OPENSMITH_PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("OPENSMITH_PG_PORT", DOTENV.get("OPENSMITH_POSTGRES_PORT", "55433")))
PG_USER = DOTENV.get("POSTGRES_USER", "opensmith")
PG_PASSWORD = DOTENV.get("POSTGRES_PASSWORD", "")
PG_DB = DOTENV.get("POSTGRES_DB", "opensmith")


# --------------------------------------------------------------------------- #
# misc helpers
# --------------------------------------------------------------------------- #
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def hexid(nbytes: int = 16) -> str:
    return uuid.uuid4().hex[: nbytes * 2]


def run_id() -> str:
    return uuid.uuid4().hex


def thread_id() -> str:
    return str(uuid.uuid4())


def now_ms() -> int:
    return int(time.time() * 1000)


def write_artifact(name: str, obj: Any) -> Path:
    path = ARTIFACTS / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(obj, str):
        path.write_text(obj, encoding="utf-8")
    else:
        path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


def read_artifact(name: str, default: Any = None) -> Any:
    path = ARTIFACTS / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


class Timer:
    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.elapsed = time.perf_counter() - self.t0


def percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolation percentile on an already sorted list."""
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def latency_stats(values: list[float]) -> dict[str, float]:
    s = sorted(values)
    n = len(s)
    if not n:
        return {"n": 0, "min": None, "mean": None, "p50": None, "p95": None, "p99": None, "max": None}
    return {
        "n": n,
        "min": round(s[0], 3),
        "mean": round(sum(s) / n, 3),
        "p50": round(percentile(s, 0.50), 3),
        "p95": round(percentile(s, 0.95), 3),
        "p99": round(percentile(s, 0.99), 3),
        "max": round(s[-1], 3),
    }


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #
class ApiError(AssertionError):
    def __init__(self, status: int, code: str, message: str, body: Any = None, method: str = "", path: str = ""):
        super().__init__(f"{method} {path} -> HTTP {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.body = body


@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    body: Any  # parsed JSON when possible, else text
    text: str
    elapsed_ms: float
    url: str

    def json(self) -> Any:
        return self.body

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())

    def __repr__(self) -> str:  # compact
        snippet = self.text[:200].replace("\n", " ")
        return f"<Resp {self.status} {self.url} {snippet}>"


class Http:
    """A requests session with cookie + CSRF handling and optional bearer auth."""

    def __init__(self, base: str = API_URL, bearer: str | None = None, timeout: float = 30.0):
        self.base = base.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "opensmith-qa/0.1.1"})
        self.bearer = bearer
        self.timeout = timeout
        self.csrf: str | None = None

    # -- cookies ----------------------------------------------------------
    def cookie(self, name: str) -> str | None:
        return self.session.cookies.get(name)

    def refresh_csrf(self) -> str | None:
        c = self.session.cookies.get("opensmith_csrf")
        if c:
            self.csrf = c
        return self.csrf

    def clear(self) -> None:
        self.session.cookies.clear()
        self.csrf = None

    # -- request ----------------------------------------------------------
    def raw(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: bytes | None = None,
        params: dict | None = None,
        headers: dict[str, str] | None = None,
        csrf: bool = True,
        base: str | None = None,
        timeout: float | None = None,
        allow_redirects: bool = True,
    ) -> Resp:
        if path.startswith("http"):
            url = path
        else:
            url = (base or self.base).rstrip("/") + "/" + path.lstrip("/")
        h: dict[str, str] = {}
        if self.bearer:
            h["Authorization"] = f"Bearer {self.bearer}"
        if json_body is not None:
            h["Content-Type"] = "application/json"
        if csrf and method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            tok = self.refresh_csrf()
            if tok:
                h["X-CSRF-Token"] = tok
        if headers:
            h.update(headers)
        t0 = time.perf_counter()
        resp = self.session.request(
            method.upper(),
            url,
            json=json_body if data is None else None,
            data=data,
            params=params,
            headers=h,
            timeout=timeout or self.timeout,
            allow_redirects=allow_redirects,
        )
        elapsed = (time.perf_counter() - t0) * 1000
        text = resp.text
        body: Any = text
        ct = resp.headers.get("content-type", "")
        if "json" in ct or text[:1] in ("{", "["):
            try:
                body = resp.json()
            except Exception:
                body = text
        return Resp(
            status=resp.status_code,
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=body,
            text=text,
            elapsed_ms=elapsed,
            url=url,
        )

    def _check(self, r: Resp, method: str, path: str) -> Any:
        if 200 <= r.status < 300:
            return r.body
        code, message = "http_error", r.text[:300]
        if isinstance(r.body, dict):
            err = r.body.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or code)
                message = str(err.get("message") or message)
        raise ApiError(r.status, code, message, r.body, method, path)

    def get(self, path: str, **kw: Any) -> Any:
        return self._check(self.raw("GET", path, **kw), "GET", path)

    def post(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return self._check(self.raw("POST", path, json_body=json_body, **kw), "POST", path)

    def patch(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return self._check(self.raw("PATCH", path, json_body=json_body, **kw), "PATCH", path)

    def put(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return self._check(self.raw("PUT", path, json_body=json_body, **kw), "PUT", path)

    def delete(self, path: str, json_body: Any = None, **kw: Any) -> Any:
        return self._check(self.raw("DELETE", path, json_body=json_body, **kw), "DELETE", path)


def admin_creds() -> tuple[str, str]:
    email = os.environ.get("OPENSMITH_ADMIN_EMAIL")
    password = os.environ.get("OPENSMITH_ADMIN_PASSWORD")
    if email and password:
        return email, password
    if QA_CREDS.exists():
        d = json.loads(QA_CREDS.read_text(encoding="utf-8"))
        return d["email"], d["password"]
    raise RuntimeError(
        "No admin credentials. Provide OPENSMITH_ADMIN_EMAIL/OPENSMITH_ADMIN_PASSWORD "
        "or artifacts/qa/admin-creds.json."
    )


def admin_login(base: str = API_URL) -> Http:
    email, password = admin_creds()
    h = Http(base)
    h.post("/auth/login", {"email": email, "password": password})
    h.refresh_csrf()
    return h


def meta(base: str = API_URL) -> dict:
    return Http(base).get("/meta")


def health(base: str = API_URL) -> dict:
    return Http(base).get("/health")


def ready(base: str = API_URL) -> dict:
    return Http(base).get("/ready")


def wait_ready(timeout: float = 120.0, base: str = API_URL) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = Http(base, timeout=5).get("/ready")
            if r.get("status") in ("ready", "ok", True) or r.get("ready") is True:
                return r
            last = r
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(1)
    raise TimeoutError(f"stack not ready within {timeout}s; last={last}")


def wait_for(fn: Callable[[], Any], timeout: float = 60.0, interval: float = 0.3, desc: str = "condition") -> Any:
    deadline = time.time() + timeout
    last_exc: Exception | None = None
    while time.time() < deadline:
        try:
            v = fn()
            if v:
                return v
        except Exception as e:  # noqa: BLE001
            last_exc = e
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {desc} after {timeout}s; last_exc={last_exc!r}")


# --------------------------------------------------------------------------- #
# Domain helpers (thin wrappers only; assertions live in the test scripts)
# --------------------------------------------------------------------------- #
class Ctx:
    """Authenticated admin context with cached project/keys."""

    def __init__(self, base: str = API_URL, admin: Http | None = None):
        self.api = admin or admin_login(base)
        self.me = self.api.get("/auth/me")
        self.user = self.me.get("user", self.me)
        self.orgs = self.me.get("organizations") or self.me.get("memberships") or []
        self.org_id = None
        for o in self.orgs:
            if isinstance(o, dict):
                oid = o.get("organization_id") or o.get("id") or (o.get("organization") or {}).get("id")
                if oid:
                    self.org_id = oid
                    break

    def projects(self) -> list[dict]:
        r = self.api.get("/projects")
        return r.get("items", r) if isinstance(r, dict) else r

    def project_by_name(self, name: str) -> dict | None:
        for p in self.projects():
            if p.get("name") == name:
                return p
        return None

    def ensure_project(self, name: str, description: str = "") -> dict:
        p = self.project_by_name(name)
        if p:
            return p
        r = self.api.post("/projects", {"name": name, "description": description})
        return r.get("project", r) if isinstance(r, dict) else r

    def create_key(self, project_id: str, name: str = "qa-key") -> tuple[dict, str]:
        r = self.api.post(f"/projects/{project_id}/api-keys", {"name": name, "scopes": ["ingest"]})
        full = r.get("key") or r.get("api_key") or r.get("full_key")
        meta = r.get("api_key") or r.get("api_key_meta") or r.get("metadata") or r.get("record") or (r if "id" in r else {})
        if not full:
            raise AssertionError(f"create key response lacked full key: {list(r)}")
        return meta, full

    def rotate_key(self, project_id: str, key_id: str) -> tuple[dict, str]:
        r = self.api.post(f"/projects/{project_id}/api-keys/{key_id}/rotate", {})
        full = r.get("key") or r.get("api_key") or r.get("full_key")
        meta = r.get("api_key") or r.get("api_key_meta") or r.get("metadata") or r.get("record") or (r if "id" in r else {})
        if not full:
            raise AssertionError(f"rotate response lacked full key: {list(r)}")
        return meta, full

    def revoke_key(self, project_id: str, key_id: str) -> Any:
        return self.api.delete(f"/projects/{project_id}/api-keys/{key_id}")

    def keys(self, project_id: str) -> list[dict]:
        r = self.api.get(f"/projects/{project_id}/api-keys")
        return r.get("items", r) if isinstance(r, dict) else r

    def trace(self, project_id: str, trace_id: str) -> dict:
        return self.api.get(f"/traces/{trace_id}", params={"project_id": project_id})

    def run(self, project_id: str, run_id_: str) -> dict:
        return self.api.get(f"/runs/{run_id_}", params={"project_id": project_id})

    def dashboard(self, project_id: str | None = None, range_: str = "24h") -> dict:
        params = {"range": range_}
        if project_id:
            params["project_id"] = project_id
        return self.api.get("/dashboard", params=params)

    def traces(self, project_id: str | None = None, **params: Any) -> dict:
        p = {k: v for k, v in params.items() if v is not None}
        if project_id:
            p["project_id"] = project_id
        return self.api.get("/traces", params=p)

    def wait_trace(self, project_id: str, trace_id: str, runs_expected: int | None = None,
                   timeout: float = 90.0) -> dict:
        def _check():
            d = self.trace(project_id, trace_id)
            runs = d.get("runs") or []
            if runs_expected is not None and len(runs) < runs_expected:
                return None
            return d

        return wait_for(_check, timeout=timeout, desc=f"trace {trace_id} persisted ({runs_expected} runs)")

    def wait_trace_settled(self, project_id: str, trace_id: str, runs_expected: int,
                           terminal_statuses: Iterable[str] = ("succeeded", "failed", "cancelled", "interrupted"),
                           timeout: float = 120.0) -> dict:
        """Wait until the expected number of runs exist AND every run is terminal.

        Reads are eventually consistent: create/update/end events are separate
        durable jobs, so a trace can briefly show runs as 'running' after all
        rows exist. Acceptance tests wait for the terminal state before asserting
        final payloads/costs/errors.
        """
        terminals = set(terminal_statuses)

        def _check():
            d = self.trace(project_id, trace_id)
            runs = d.get("runs") or []
            if len(runs) < runs_expected:
                return None
            if any(r.get("status") not in terminals for r in runs):
                return None
            if (d.get("trace") or {}).get("status") not in terminals:
                return None
            return d

        return wait_for(_check, timeout=timeout, desc=f"trace {trace_id} settled ({runs_expected} terminal runs)")

    def wait_run(self, project_id: str, run_id_: str, predicate: Callable[[dict], bool] | None = None,
                 timeout: float = 90.0) -> dict:
        def _check():
            try:
                d = self.run(project_id, run_id_)
            except ApiError as e:
                if e.status == 404:
                    return None
                raise
            run = d.get("run", d)
            if predicate is None or predicate(run):
                return d
            return None

        return wait_for(_check, timeout=timeout, desc=f"run {run_id_} persisted")


# --------------------------------------------------------------------------- #
# Docker / Postgres helpers (via compose; read-only unless script says so)
# --------------------------------------------------------------------------- #
def compose(*args: str, timeout: float = 180.0) -> tuple[int, str, str]:
    import subprocess

    p = subprocess.run(
        ["docker", "compose", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


def psql(sql: str, timeout: float = 60.0) -> str:
    """Run SQL in the postgres container as the configured user; returns unaligned tuples-only output."""
    rc, out, err = compose(
        "exec", "-T", "postgres",
        "psql", "-U", PG_USER, "-d", PG_DB, "-At", "-F", "|", "-v", "ON_ERROR_STOP=1", "-c", sql,
        timeout=timeout,
    )
    if rc != 0:
        raise RuntimeError(f"psql failed ({rc}): {err.strip()[:500]}")
    return out.strip()


def pg_query(sql: str) -> list[dict]:
    """Run a SELECT and return rows as dicts (JSON aggregation trick, robust to separators)."""
    wrapped = f"SELECT coalesce(json_agg(t), '[]'::json) FROM ({sql}) t"
    out = psql(wrapped)
    return json.loads(out) if out else []


def pg_scalar(sql: str) -> Any:
    out = psql(sql)
    return out


def key_hash(key: str) -> str:
    import hashlib

    return hashlib.sha256(key.encode()).hexdigest()


def redact(s: str) -> str:
    """Redact anything that looks like a full OpenSmith key or common secrets."""
    s = re.sub(r"osm_live_[A-Za-z0-9_\-]{8,}", "osm_live_<REDACTED>", s)
    return s


def short_id(x: str | None, n: int = 12) -> str:
    return (x or "")[:n]
