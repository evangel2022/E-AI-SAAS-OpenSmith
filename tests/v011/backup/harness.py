"""Shared harness for OpenSmith v0.1.1 backup/restore validation.

Drives the *isolated* Compose project `opensmith-v011-ops`
(web 127.0.0.1:28080, api 127.0.0.1:28000, postgres 127.0.0.1:55434,
volume opensmith_v011_ops_pg, network opensmith_v011_ops_net) so the main
stack on 18080/18000/55433 and its volume are never touched.

The harness is independent of product code: it uses HTTP (requests) + the
Docker CLI. Run with tests/qa/.venv/Scripts/python.exe.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
ARTIFACTS = ROOT / "artifacts" / "v0.1.1" / "backup"
LOGS = ARTIFACTS / "logs"
BACKUPS = ARTIFACTS / "backups"
STATE_PATH = ARTIFACTS / "state.json"
KEYS = ROOT / ".tmp" / "v011-backup-keys"
ADMIN_PATH = ROOT / ".tmp" / "v011-backup-admin.json"
QA_CREDS = ROOT / "artifacts" / "qa" / "admin-creds.json"
V010_DUMP = ROOT / "artifacts" / "qa" / "backups" / "opensmith-20261224T052844Z.dump"
WSL_DISTRO = "Ubuntu-20.04"
WSL_ROOT = "/mnt/" + ROOT.drive.rstrip(":").lower() + "/" + "/".join(ROOT.parts[1:])

# Isolated project (never the main stack).
ISO = {
    "COMPOSE_PROJECT_NAME": "opensmith-v011-ops",
    "OPENSMITH_PG_VOLUME": "opensmith_v011_ops_pg",
    "OPENSMITH_NETWORK": "opensmith_v011_ops_net",
    "OPENSMITH_WEB_PORT": "28080",
    "OPENSMITH_API_PORT": "28000",
    "OPENSMITH_POSTGRES_PORT": "55434",
    "OPENSMITH_WEB_BIND": "127.0.0.1",
    "OPENSMITH_COOKIE_SECURE": "false",
}
PROJECT = ISO["COMPOSE_PROJECT_NAME"]
API = "http://127.0.0.1:28000/api/v1"
WEB = "http://127.0.0.1:28080"
MAIN_WEB = "http://127.0.0.1:18080"
MAIN_API = "http://127.0.0.1:18000/api/v1"
PG_USER = "opensmith"
PG_DB = "opensmith"

STABLE_TABLES = [
    "organizations", "users", "memberships", "workspaces", "projects", "api_keys",
    "threads", "traces", "runs", "feedback", "ingestion_jobs", "ingestion_batches",
]

_SECRETS: set[str] = set()


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: str) -> str:
    out = text
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret and len(secret) >= 8:
            out = out.replace(secret, "<REDACTED>")
    out = re.sub(r"osm_live_[A-Za-z0-9_\-]{8,}", "osm_live_<REDACTED>", out)
    return out


def register_secret(value: str) -> None:
    if value:
        _SECRETS.add(value)


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(redact_obj(obj), indent=2, ensure_ascii=False), encoding="utf-8")


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def ensure_dirs() -> None:
    for d in (ARTIFACTS, LOGS, BACKUPS, KEYS):
        d.mkdir(parents=True, exist_ok=True)


def compose_env(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env.update(ISO)
    if extra:
        env.update(extra)
    return env


class CmdResult:
    def __init__(self, rc: int, out: str, err: str, seconds: float, display: str):
        self.rc = rc
        self.out = out
        self.err = err
        self.seconds = seconds
        self.display = display

    def ok(self) -> bool:
        return self.rc == 0


def _log(log_name: str | None, header: str, body: str) -> None:
    if not log_name:
        return
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / log_name).open("a", encoding="utf-8") as fh:
        fh.write("\n" + "=" * 78 + "\n")
        fh.write(header + "\n")
        fh.write("=" * 78 + "\n")
        fh.write(redact(body).rstrip() + "\n")


def run_cmd(
    cmd: list[str],
    *,
    log_name: str | None = None,
    timeout: int = 600,
    env_extra: dict | None = None,
    cwd: Path | str | None = ROOT,
    label: str | None = None,
) -> CmdResult:
    started = time.time()
    display = label or " ".join(shlex.quote(c) for c in cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=compose_env(env_extra),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out, err, rc = proc.stdout or "", proc.stderr or "", proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        err = f"TIMEOUT after {timeout}s\n" + ((exc.stderr or "") if isinstance(exc.stderr, str) else "")
        rc = 124
    seconds = round(time.time() - started, 2)
    _log(log_name, f"$ {display}  [exit {rc}, {seconds}s]", f"--- stdout ---\n{out}\n--- stderr ---\n{err}")
    return CmdResult(rc, redact(out), redact(err), seconds, display)


_WSL_SCRIPT_SEQ = [0]


def wsl(script: str, *, log_name: str | None = None, timeout: int = 600, label: str | None = None) -> CmdResult:
    """Run a bash script inside WSL.

    The script is written to a real file and executed via `wsl ... bash FILE`.
    (Passing `$?` inline through WSL argv is mangled in this environment --
    inline commands saw `$?` as 0 -- so the file form is the reliable path and
    also exercises the scripts exactly as a Linux user would run them.)
    """
    _WSL_SCRIPT_SEQ[0] += 1
    script_dir = ROOT / ".tmp" / "v011-wsl-scripts"
    script_dir.mkdir(parents=True, exist_ok=True)
    path = script_dir / f"run-{_WSL_SCRIPT_SEQ[0]:03d}.sh"
    exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in ISO.items())
    header = (
        "#!/usr/bin/env bash\n"
        f"cd {shlex.quote(WSL_ROOT)} || exit 1\n"
        f"export {exports}\n"
    )
    path.write_bytes((header + script + "\n").encode("utf-8"))
    wsl_path = WSL_ROOT + "/.tmp/v011-wsl-scripts/" + path.name
    return run_cmd(
        ["wsl", "-d", WSL_DISTRO, "--", "bash", wsl_path],
        log_name=log_name,
        timeout=timeout,
        cwd=None,
        label=label or f"wsl[{path.name}]: {script}",
    )


def wsl_path_to_windows(wsl_abs: str) -> str:
    """Map /home/user/x -> \\\\wsl.localhost\\Ubuntu-20.04\\home\\user\\x (for PS -KeyFile)."""
    return "\\\\wsl.localhost\\" + WSL_DISTRO + "\\" + wsl_abs.lstrip("/").replace("/", "\\")


def compose(*args: str, log_name: str | None = None, timeout: int = 300) -> CmdResult:
    return run_cmd(["docker", "compose", *args], log_name=log_name, timeout=timeout)


def psql(sql: str, log_name: str | None = None) -> str:
    res = compose("exec", "-T", "postgres", "psql", "-U", PG_USER, "-d", PG_DB, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql, log_name=log_name)
    if not res.ok():
        raise RuntimeError(f"psql failed: {res.err[:400]}")
    return res.out.strip()


COUNT_SQL = (
    "SELECT c.relname || '|' || (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', "
    "n.nspname, c.relname), false, true, '')))[1]::text::int FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
)


def table_counts() -> dict[str, int]:
    out = psql(COUNT_SQL)
    counts: dict[str, int] = {}
    for line in out.splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        name, value = line.rsplit("|", 1)
        counts[name] = int(value)
    if not counts:
        raise RuntimeError("no table counts returned")
    return counts


def stable_counts(counts: dict[str, int] | None = None) -> dict[str, int]:
    c = counts if counts is not None else table_counts()
    return {k: c.get(k, 0) for k in STABLE_TABLES}


def container_started(service: str) -> str:
    cid = compose("ps", "-q", service, log_name=None).out.strip().splitlines()
    if not cid:
        return ""
    res = run_cmd(["docker", "inspect", "--format", "{{.State.StartedAt}}", cid[0].strip()])
    return res.out.strip()


def image_info() -> dict:
    info = {}
    for name in ("opensmith-api:0.1.1", "opensmith-web:0.1.1"):
        res = run_cmd(["docker", "image", "inspect", name, "--format", "{{.Id}} {{.Created}}"])
        info[name] = res.out.strip() if res.ok() else "MISSING"
    return info


def http_status(url: str, timeout: float = 10.0) -> int:
    try:
        return requests.get(url, timeout=timeout).status_code
    except Exception:
        return 0


def wait_ready(timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = requests.get(API + "/ready", timeout=5)
            if r.status_code == 200 and r.json().get("status") == "ok":
                return r.json()
            last = f"{r.status_code} {r.text[:150]}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(1.5)
    raise TimeoutError(f"isolated stack not ready within {timeout}s: {last}")


def wait_for(fn, timeout: float = 90.0, interval: float = 0.5, desc: str = "condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {desc}; last={last}")


# --------------------------------------------------------------------------- #
# HTTP client with session + CSRF handling
# --------------------------------------------------------------------------- #
class ApiError(AssertionError):
    def __init__(self, status: int, method: str, path: str, text: str):
        super().__init__(f"{method} {path} -> HTTP {status}: {text[:300]}")
        self.status = status


class Api:
    def __init__(self, base: str = API):
        self.base = base.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "opensmith-v011-backup-qa"})

    def request(self, method: str, path: str, *, json_body=None, params=None, headers=None, timeout: float = 30.0, csrf: bool = True):
        url = path if path.startswith("http") else self.base + "/" + path.lstrip("/")
        h = dict(headers or {})
        if csrf and method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            token = self.session.cookies.get("opensmith_csrf")
            if token:
                h["X-CSRF-Token"] = token
        r = self.session.request(method.upper(), url, json=json_body, params=params, headers=h, timeout=timeout)
        return r

    def expect(self, method: str, path: str, **kw):
        r = self.request(method, path, **kw)
        if not (200 <= r.status_code < 300):
            raise ApiError(r.status_code, method.upper(), path, r.text)
        try:
            return r.json()
        except Exception:
            return r.text

    def get(self, path: str, **kw):
        return self.expect("GET", path, **kw)

    def post(self, path: str, json_body=None, **kw):
        return self.expect("POST", path, json_body=json_body, **kw)

    def delete(self, path: str, **kw):
        return self.expect("DELETE", path, **kw)


def load_or_create_admin(api: Api) -> tuple[str, str]:
    """Returns (email, password). Credentials live in .tmp (never in artifacts)."""
    meta = api.get("/meta")
    if ADMIN_PATH.exists():
        data = json.loads(ADMIN_PATH.read_text(encoding="utf-8"))
        email, password = data["email"], data["password"]
    else:
        email = "v011-backup-admin@opensmith.test"
        password = "OsmV011!" + uuid.uuid4().hex[:20]
        data = {"email": email, "password": password, "name": "Backup QA Admin", "organization_name": "OpenSmith v0.1.1 Backup QA"}
        ADMIN_PATH.parent.mkdir(parents=True, exist_ok=True)
        ADMIN_PATH.write_text(json.dumps(data), encoding="utf-8")
        try:
            os.chmod(ADMIN_PATH, 0o600)
        except OSError:
            pass
    register_secret(password)
    if meta.get("bootstrap_required"):
        r = api.request("POST", "/auth/bootstrap", json_body={
            "email": email, "name": data.get("name", "Backup QA Admin"),
            "password": password, "organization_name": data.get("organization_name", "OpenSmith v0.1.1 Backup QA"),
        })
        if r.status_code not in (200, 201, 409):
            raise RuntimeError(f"bootstrap failed: {r.status_code} {r.text[:300]}")
    return email, password


def admin_login(api: Api, email: str, password: str) -> None:
    r = api.request("POST", "/auth/login", json_body={"email": email, "password": password})
    if r.status_code != 200:
        raise RuntimeError(f"admin login failed: {r.status_code} {r.text[:300]}")
    if not api.session.cookies.get("opensmith_csrf"):
        raise RuntimeError("login did not set opensmith_csrf cookie")


def iso_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def new_id() -> str:
    return uuid.uuid4().hex


def build_batch(project_name: str, thread_id: str, suffix: str = "") -> dict:
    trace_id = new_id()
    root_id = new_id()
    child_id = new_id()
    now = datetime.now(timezone.utc)
    start = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    end = start
    return {
        "batch_id": str(uuid.uuid4()),
        "data_format_version": "1",
        "events": [
            {"op": "create", "event_id": str(uuid.uuid4()), "run": {
                "id": root_id, "trace_id": trace_id, "thread_id": thread_id,
                "name": f"v011.backup.root.{suffix}", "run_type": "agent", "status": "running",
                "start_time": start, "inputs": {"question": f"backup restore validation {project_name}"},
                "metadata": {"source": "tests/v011/backup"}, "tags": ["backup-qa", "v0.1.1"],
            }},
            {"op": "create", "event_id": str(uuid.uuid4()), "run": {
                "id": child_id, "trace_id": trace_id, "parent_run_id": root_id, "thread_id": thread_id,
                "name": f"v011.backup.llm.{suffix}", "run_type": "llm", "status": "running",
                "start_time": start, "model": "qa-model", "provider": "qa-provider",
                "token_usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
                "inputs": {"prompt": "hello"}, "metadata": {"source": "tests/v011/backup"},
            }},
            {"op": "end", "event_id": str(uuid.uuid4()), "run_id": child_id, "end": {
                "status": "succeeded", "end_time": end,
                "outputs": {"text": "restored payload marker " + project_name},
            }},
            {"op": "end", "event_id": str(uuid.uuid4()), "run_id": root_id, "end": {
                "status": "succeeded", "end_time": end,
                "outputs": {"answer": "done", "runs": 2},
            }},
        ],
    }


def bearer_post(key: str, path: str, body, base: str = API, timeout: float = 30.0):
    return requests.post(
        base.rstrip("/") + "/" + path.lstrip("/"),
        json=body,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "opensmith-v011-backup-qa"},
        timeout=timeout,
    )
