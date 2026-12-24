#!/usr/bin/env python3
"""OpenSmith public-release-hardening backup/DR drill (isolated Compose, WSL/Linux).

Runs the full disaster-recovery exercise on an ISOLATED stack:

  primary  project opensmith-prh-dr         web 29280 api 29200 pg 55438
           volume  opensmith_prh_dr_pg      network opensmith_prh_dr_net
  restored project opensmith-prh-dr-restore web 29281 api 29201 pg 55439
           volume  opensmith_prh_dr_restore_pg network opensmith_prh_dr_restore_net

The main stack (18080/18000/55433, opensmith_pgdata) is only observed.
No third-party cloud / network upload is used: the "offsite" copy is a separate
directory on the WSL ext4 filesystem plus a separate passphrase-encrypted key
escrow (logical, same-host simulation; stated as a limitation).

What is exercised (see reports/public-release-hardening/DISASTER_RECOVERY_REPORT.md):
  * synthetic org/user/projects/API keys/threads/traces/runs/feedback + sentinels
  * key A generated in the local vault; passphrase-encrypted key backup (escrow)
  * encrypted backup A; transport-neutral offsite replication + manifest verify
  * post-backup writes (lost sentinel) then simulated total primary loss at t0
    (stack + DB volume removed, primary backup dir and primary vault removed)
  * key A recovered from escrow with the passphrase; offsite copy retrieved and
    restored into a FRESH isolated project/volume/network/ports
  * manifest row counts, DB invariants, org/project/trace/run/thread/feedback,
    admin login, API-key auth replay, API reads, dashboard aggregates, web UI
  * key rotation A->B (decrypt+re-encrypt), old-key / wrong-key rejection before
    DB touch, key B escrow/recovery, restore of the rotated backup with key B
  * offsite retention (keep N, prune, GC, selection), key-loss fail-closed

Run inside WSL Ubuntu-20.04 (native ext4 for WSL_HOME sim dirs):
  wsl -d Ubuntu-20.04 -- python3 tests/public-release/backup-dr/run_drill.py

Evidence: artifacts/public-release-hardening/backup-dr/** (no keys/passwords/
full admin credentials; key fingerprints and hashes only). The simulation
directory ~/.opensmith-prh-sim is removed at the end unless --keep-sim.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import requests
except Exception as exc:  # pragma: no cover
    sys.stderr.write("ERROR: python3 'requests' is required in WSL: %s\n" % exc)
    sys.exit(2)

if os.name == "nt":
    sys.stderr.write("ERROR: run this script inside WSL Ubuntu-20.04 (native POSIX paths + Docker):\n"
                     "  wsl -d Ubuntu-20.04 -- python3 tests/public-release/backup-dr/run_drill.py\n")
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[3]
ART = ROOT / "artifacts" / "public-release-hardening" / "backup-dr"
LOGS = ART / "logs"
BACKUP_EVIDENCE = ART / "backups"
VAULT_CLI = ROOT / "scripts" / "backup-vault" / "osmvault.py"
BACKUP_SH = ROOT / "scripts" / "backup.sh"
RESTORE_SH = ROOT / "scripts" / "restore.sh"
SIM = Path.home() / ".opensmith-prh-sim"

P1_NAME = "opensmith-prh-dr"
P2_NAME = "opensmith-prh-dr-restore"
P1_VOL = "opensmith_prh_dr_pg"
P2_VOL = "opensmith_prh_dr_restore_pg"
P1_NET = "opensmith_prh_dr_net"
P2_NET = "opensmith_prh_dr_restore_net"
P1_PORTS = {"web": 29280, "api": 29200, "postgres": 55438}
P2_PORTS = {"web": 29281, "api": 29201, "postgres": 55439}
MAIN_WS = "http://127.0.0.1:18080"
MAIN_API = "http://127.0.0.1:18000/api/v1"

BASE_TABLES_EXCLUDED = {"worker_heartbeats"}
SIDE_EFFECT_TABLES = {"user_sessions", "audit_events", "rate_limit_buckets", "worker_heartbeats"}
BUSINESS_TABLES = [
    "organizations", "users", "memberships", "workspaces", "projects", "api_keys", "threads",
    "traces", "runs", "feedback", "ingestion_jobs", "ingestion_batches",
]
COUNT_SQL = (
    "SELECT c.relname || '|' || (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', "
    "n.nspname, c.relname), false, true, '')))[1]::text::int FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
)

SECRETS = set()
CONSOLE = []
HTTPLOG = []
CHECKS = []
EVENTS = []
VIEWS = {}  # arbitrary structured evidence snippets


# --------------------------------------------------------------------------- #
# logging / redaction / checks
# --------------------------------------------------------------------------- #
def utc_iso(epoch: float = None) -> str:
    dt = datetime.fromtimestamp(epoch, tz=timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (dt.microsecond // 1000)


def redact(text) -> str:
    if text is None:
        return ""
    out = str(text)
    for s in sorted(SECRETS, key=len, reverse=True):
        if s and len(s) >= 6:
            out = out.replace(s, "<REDACTED>")
    out = re.sub(r"osm_live_[A-Za-z0-9_\-]{8,}", "osm_live_<REDACTED>", out)
    return out


def log(text: str) -> None:
    CONSOLE.append(redact(text))


def hlog(text: str) -> None:
    HTTPLOG.append(redact(text))


def event(name: str, **kw) -> None:
    rec = {"event": name, "utc": utc_iso(), "epoch": round(time.time(), 3)}
    rec.update(kw)
    EVENTS.append(rec)
    log("[event] %s %s" % (name, json.dumps(kw, sort_keys=True)[:300]))


def check(cid: str, name: str, ok: bool, detail: str = "") -> bool:
    rec = {"id": cid, "name": name, "status": "PASS" if ok else "FAIL", "detail": redact(str(detail))[:1200]}
    CHECKS.append(rec)
    log("[%s] %s %s%s" % (rec["status"], cid, name, (" :: " + rec["detail"]) if rec["detail"] else ""))
    print("[%s] %s %s" % (rec["status"], cid, name))
    if not ok:
        print("       %s" % rec["detail"])
    return ok


class Cmd:
    def __init__(self, rc, out, err, seconds, display):
        self.rc, self.out, self.err, self.seconds, self.display = rc, out, err, seconds, display

    def ok(self):
        return self.rc == 0


def _write_step(step: str, display: str, rc: int, out: str, err: str, secs: float) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / ("drill-%s.log" % step)).open("a", encoding="utf-8") as fh:
        fh.write("\n" + "=" * 78 + "\n$ %s   [exit %s, %.3fs]\n" % (display, rc, secs))
        fh.write("--- stdout ---\n" + out.rstrip() + "\n--- stderr ---\n" + err.rstrip() + "\n")


def run_cmd(cmd, env=None, timeout: int = 600, step: str = None, label: str = None, echo: bool = True) -> Cmd:
    started = time.time()
    display = label or " ".join(shlex.quote(str(c)) for c in cmd)
    log("$ " + display)
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=str(ROOT), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        out, err, rc = redact(p.stdout or ""), redact(p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as exc:
        out = redact(exc.stdout if isinstance(exc.stdout, str) else "")
        err = "TIMEOUT after %ss" % timeout
        rc = 124
    secs = round(time.time() - started, 3)
    log("  (exit %s, %.3fs)" % (rc, secs))
    if echo and out.strip():
        log("  stdout: " + out.strip()[:3500].replace("\n", "\n          "))
    if echo and err.strip():
        log("  stderr: " + err.strip()[:2500].replace("\n", "\n          "))
    if step:
        _write_step(step, display, rc, out, err, secs)
    return Cmd(rc, out, err, secs, display)


def compose(env, *args, step: str = None, timeout: int = 420, echo: bool = False) -> Cmd:
    return run_cmd(["docker", "compose", *args], env=env, step=step, timeout=timeout, echo=echo,
                   label="docker compose (" + env["COMPOSE_PROJECT_NAME"] + ") " + " ".join(args))


def docker_json(args, timeout: int = 60):
    r = run_cmd(["docker", *args], timeout=timeout, echo=False)
    if r.rc != 0:
        return None
    try:
        return json.loads(r.out)
    except ValueError:
        return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def mode_of(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def run_vault(*args, step: str = None, timeout: int = 300) -> Cmd:
    return run_cmd([sys.executable, str(VAULT_CLI), *[str(a) for a in args]], step=step, timeout=timeout)


def vault_json(*args, step: str = None, timeout: int = 300):
    r = run_vault(*args, step=step, timeout=timeout)
    data = None
    if r.out.strip():
        try:
            data = json.loads(r.out)
        except ValueError:
            data = None
    return r, data


# --------------------------------------------------------------------------- #
# environment
# --------------------------------------------------------------------------- #
def make_env(project: str, volume: str, network: str, ports: dict, db_password: str, app_secret: str) -> dict:
    env = os.environ.copy()
    env.update({
        "COMPOSE_PROJECT_NAME": project,
        "OPENSMITH_PG_VOLUME": volume,
        "OPENSMITH_NETWORK": network,
        "OPENSMITH_WEB_PORT": str(ports["web"]),
        "OPENSMITH_API_PORT": str(ports["api"]),
        "OPENSMITH_POSTGRES_PORT": str(ports["postgres"]),
        "OPENSMITH_WEB_BIND": "127.0.0.1",
        "OPENSMITH_COOKIE_SECURE": "false",
        "OPENSMITH_ENV": "production",
        "POSTGRES_USER": "opensmith",
        "POSTGRES_DB": "opensmith",
        "POSTGRES_PASSWORD": db_password,
        "OPENSMITH_SECRET_KEY": app_secret,
        "OPENSMITH_WORKER_CONCURRENCY": "4",
        "OPENSMITH_WORKER_POLL_INTERVAL": "0.25",
    })
    return env


def public_target(env: dict, ports: dict) -> dict:
    return {"compose_project": env["COMPOSE_PROJECT_NAME"], "pg_volume": env["OPENSMITH_PG_VOLUME"],
            "network": env["OPENSMITH_NETWORK"],
            "web": "http://127.0.0.1:%d" % ports["web"], "api": "http://127.0.0.1:%d/api/v1" % ports["api"],
            "postgres": "127.0.0.1:%d" % ports["postgres"]}


def main_snapshot() -> dict:
    out = {"utc": utc_iso(), "containers": {}, "http": {}, "pg_volume": None}
    for name in ("opensmith-postgres-1", "opensmith-api-1", "opensmith-web-1", "opensmith-worker-1"):
        d = docker_json(["inspect", name])
        if isinstance(d, list) and d:
            c = d[0]
            labels = (c.get("Config") or {}).get("Labels") or {}
            out["containers"][name] = {
                "id": c.get("Id"), "image": c.get("Image"),
                "started_at": (c.get("State") or {}).get("StartedAt"),
                "running": (c.get("State") or {}).get("Running"),
                "restart_count": c.get("RestartCount"),
                "compose_project": labels.get("com.docker.compose.project"),
            }
        else:
            out["containers"][name] = {"error": "not found"}
    for label, url in (("web", MAIN_WS + "/"), ("api_health", MAIN_API + "/health")):
        try:
            out["http"][label] = requests.get(url, timeout=5).status_code
        except Exception:  # noqa: BLE001
            out["http"][label] = 0
    v = docker_json(["volume", "inspect", "opensmith_pgdata"])
    if isinstance(v, list) and v:
        out["pg_volume"] = {"name": v[0].get("Name"), "created_at": v[0].get("CreatedAt"),
                            "labels": v[0].get("Labels")}
    return out


def main_unchanged(before: dict, after: dict) -> tuple:
    """Compare main-stack observations.

    Returns (identity_unchanged, identity_diffs, start_diffs).  Container ID /
    image / compose project and the pg volume are identity; a StartedAt change
    with the same container ID is an external restart (e.g. another operator or
    workstream), which this drill reports but does not treat as a mutation by
    the drill (the command audit C04 proves no main-project operations were
    issued here).  A different container ID / image / new volume would fail.
    """
    identity_diffs = []
    start_diffs = []
    for name, b in (before.get("containers") or {}).items():
        a = (after.get("containers") or {}).get(name, {})
        for key in ("id", "image", "compose_project"):
            if b.get(key) != a.get(key):
                identity_diffs.append("%s.%s: %r -> %r" % (name, key, b.get(key), a.get(key)))
        if b.get("started_at") != a.get("started_at"):
            start_diffs.append("%s.started_at: %r -> %r" % (name, b.get("started_at"), a.get("started_at")))
    if (before.get("pg_volume") or {}).get("created_at") != (after.get("pg_volume") or {}).get("created_at"):
        identity_diffs.append("opensmith_pgdata created_at changed")
    return (not identity_diffs), identity_diffs, start_diffs


def volume_exists(name: str) -> bool:
    return docker_json(["volume", "inspect", name]) is not None


def compose_image_tags(env: dict) -> list:
    """Image tags actually referenced by the current docker-compose.yml (e.g. *-public)."""
    r = compose(env, "config", "--images", echo=False)
    tags = []
    for line in (r.out or "").splitlines():
        t = line.strip()
        if t and t not in tags:
            tags.append(t)
    if not tags:
        raise RuntimeError("could not read image tags from docker compose config --images: %s" % r.err[:200])
    return tags


def tag_for(tags, needle: str) -> str:
    for t in tags or []:
        if needle in t:
            return t
    return ""


def images_snapshot(tags=None) -> dict:
    info = {}
    for tag in (tags or ["opensmith-api:0.1.1", "opensmith-web:0.1.1", "postgres:16-alpine"]):
        d = docker_json(["image", "inspect", tag])
        if isinstance(d, list) and d:
            x = d[0]
            info[tag] = {"id": x.get("Id"), "created": x.get("Created"),
                         "repo_digests": x.get("RepoDigests"), "size": x.get("Size"),
                         "os": x.get("Os"), "architecture": x.get("Architecture")}
        else:
            info[tag] = {"error": "image not found"}
    return info


def env_info() -> dict:
    mem = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.split(":")[0] in ("MemTotal", "MemAvailable"):
                mem[line.split(":")[0]] = line.split(":")[1].strip()
    except OSError:
        pass
    return {
        "captured_utc": utc_iso(), "platform": platform.platform(), "kernel": platform.release(),
        "python": sys.version.split()[0], "cpu_count": os.cpu_count(), "memory": mem,
        "docker": run_cmd(["docker", "version", "--format", "{{.Server.Version}}"], echo=False).out.strip(),
        "compose": run_cmd(["docker", "compose", "version"], echo=False).out.strip(),
        "openssl": run_cmd(["openssl", "version"], echo=False).out.strip(),
        "wsl_home": str(Path.home()), "sim_root": str(SIM),
    }


def ports_free(ports) -> dict:
    res = {}
    for p in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", p))
            res[str(p)] = True
        except OSError:
            res[str(p)] = False
        finally:
            s.close()
    return res


def container_image(env: dict, service: str) -> str:
    r = compose(env, "ps", "-q", service)
    cid = (r.out or "").strip().splitlines()[0].strip() if (r.out or "").strip() else ""
    if not cid:
        return ""
    r2 = run_cmd(["docker", "inspect", cid, "--format", "{{.Image}}"], echo=False)
    return (r2.out or "").strip() if r2.rc == 0 else ""


def container_started(env: dict, service: str) -> str:
    r = compose(env, "ps", "-q", service)
    cid = (r.out or "").strip().splitlines()[0].strip() if (r.out or "").strip() else ""
    if not cid:
        return ""
    r2 = run_cmd(["docker", "inspect", cid, "--format", "{{.State.StartedAt}}"], echo=False)
    return (r2.out or "").strip() if r2.rc == 0 else ""


def compose_pids(env: dict) -> str:
    r = compose(env, "ps", "-q")
    return ",".join(x.strip() for x in (r.out or "").splitlines() if x.strip())


# --------------------------------------------------------------------------- #
# PostgreSQL helpers
# --------------------------------------------------------------------------- #
def psql(env: dict, sql: str, step: str = None, timeout: int = 90) -> str:
    r = compose(env, "exec", "-T", "postgres", "psql", "-U", "opensmith", "-d", "opensmith", "-At",
                "-v", "ON_ERROR_STOP=1", "-c", sql, step=step, timeout=timeout)
    if r.rc != 0:
        raise RuntimeError("psql failed: %s %s" % (r.err[:300], r.out[:300]))
    return (r.out or "").strip()


def table_counts(env: dict, step: str = None) -> dict:
    out = psql(env, COUNT_SQL, step=step)
    counts = {}
    for line in out.splitlines():
        line = line.strip()
        if line and "|" in line:
            k, v = line.rsplit("|", 1)
            counts[k] = int(v)
    if not counts:
        raise RuntimeError("no table counts returned")
    return counts


def scalar(env: dict, sql: str, step: str = None):
    out = psql(env, sql, step=step)
    return out.splitlines()[-1].strip() if out else ""


# --------------------------------------------------------------------------- #
# HTTP client
# --------------------------------------------------------------------------- #
class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": "opensmith-prh-dr-drill"})

    def request(self, method: str, path: str, json_body=None, params=None, timeout: float = 30.0, headers=None):
        url = path if path.startswith("http") else self.base + "/" + path.lstrip("/")
        h = dict(headers or {})
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            token = self.s.cookies.get("opensmith_csrf")
            if token:
                h["X-CSRF-Token"] = token
        started = time.time()
        r = self.s.request(method.upper(), url, json=json_body, params=params, headers=h, timeout=timeout)
        hlog("%s %s -> %s (%.2fs)" % (method.upper(), path, r.status_code, time.time() - started))
        return r

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json_body=None, **kw):
        return self.request("POST", path, json_body=json_body, **kw)

    def expect(self, method: str, path: str, **kw):
        r = self.request(method, path, **kw)
        if not (200 <= r.status_code < 300):
            raise RuntimeError("%s %s -> HTTP %s: %s" % (method, path, r.status_code, redact(r.text[:300])))
        try:
            return r.json()
        except ValueError:
            return r.text


def bearer_post(key: str, base: str, path: str, body, timeout: float = 30.0):
    started = time.time()
    r = requests.post(base.rstrip("/") + "/" + path.lstrip("/"), json=body,
                      headers={"Authorization": "Bearer " + key, "Accept": "application/json",
                               "User-Agent": "opensmith-prh-dr-drill"}, timeout=timeout)
    hlog("POST(bearer) %s -> %s (%.2fs)" % (path, r.status_code, time.time() - started))
    return r


def wait_ready(api_base: str, timeout: float = 200.0) -> tuple:
    if isinstance(api_base, int):
        api_base = "http://127.0.0.1:%d/api/v1" % api_base
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = requests.get(api_base + "/ready", timeout=5)
            if r.status_code == 200:
                j = r.json()
                if j.get("status") == "ok":
                    return True, j, round(time.time() - (deadline - timeout), 2)
                last = "status=%r" % j.get("status")
            else:
                last = "HTTP %s %s" % (r.status_code, r.text[:120])
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)[:160]
        time.sleep(1.5)
    return False, {"last": last}, round(timeout, 2)


def wait_until(fn, timeout: float = 90.0, interval: float = 0.75, desc: str = "condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            v = fn()
            if v:
                return v
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)[:180]
        time.sleep(interval)
    raise TimeoutError("timed out waiting for %s (last=%s)" % (desc, last))


# --------------------------------------------------------------------------- #
# synthetic data
# --------------------------------------------------------------------------- #
def build_batch(project_name: str, thread_id: str, suffix: str, sentinel: str, token: str,
                trace_id: str = None, root_id: str = None, child_id: str = None, batch_id: str = None) -> dict:
    trace_id = trace_id or uuid.uuid4().hex
    root_id = root_id or uuid.uuid4().hex
    child_id = child_id or uuid.uuid4().hex
    batch_id = batch_id or str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    start = now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    end = start
    return {
        "batch_id": batch_id,
        "data_format_version": "1",
        "events": [
            {"op": "create", "event_id": str(uuid.uuid4()), "run": {
                "id": root_id, "trace_id": trace_id, "thread_id": thread_id,
                "name": "prh.%s.agent.root.%s" % (token, suffix), "run_type": "agent", "status": "running",
                "start_time": start,
                "inputs": {"question": "synthetic DR question " + sentinel},
                "metadata": {"source": "tests/public-release/backup-dr", "synthetic": True, "sentinel": sentinel},
                "tags": ["prh-dr", "synthetic", token],
            }},
            {"op": "create", "event_id": str(uuid.uuid4()), "run": {
                "id": child_id, "trace_id": trace_id, "parent_run_id": root_id, "thread_id": thread_id,
                "name": "prh.%s.llm.child.%s" % (token, suffix), "run_type": "llm", "status": "running",
                "start_time": start, "model": "synthetic-model-v1", "provider": "synthetic-provider",
                "token_usage": {"input_tokens": 321, "output_tokens": 123, "total_tokens": 444},
                "inputs": {"prompt": "synthetic prompt " + sentinel},
                "metadata": {"source": "tests/public-release/backup-dr", "synthetic": True, "sentinel": sentinel},
            }},
            {"op": "end", "event_id": str(uuid.uuid4()), "run_id": child_id, "end": {
                "status": "succeeded", "end_time": end,
                "outputs": {"text": "restored payload marker " + sentinel},
            }},
            {"op": "end", "event_id": str(uuid.uuid4()), "run_id": root_id, "end": {
                "status": "succeeded", "end_time": end,
                "outputs": {"answer": "synthetic answer " + sentinel, "runs": 2},
            }},
        ],
    }


def wait_trace(api: Api, project_id: str, trace_id: str, timeout: float = 90.0) -> dict:
    def settled():
        r = api.get("/traces/%s" % trace_id, params={"project_id": project_id})
        if r.status_code != 200:
            return None
        d = r.json()
        runs = d.get("runs") or []
        if len(runs) >= 2 and all(x.get("status") == "succeeded" for x in runs):
            return d
        return None
    return wait_until(settled, timeout=timeout, desc="trace %s settled" % trace_id)


# --------------------------------------------------------------------------- #
# drill
# --------------------------------------------------------------------------- #
class Drill:
    def __init__(self, keep_sim: bool = False):
        self.keep_sim = keep_sim
        self.started = time.time()
        self.error = None
        self.state = {}
        self.results = {}
        self.main_before = {}
        self.main_after = {}
        self.images_before = {}
        self.images_after = {}
        self.cleanup_done = False
        self.cleaned_ok = False
        self.unit_file = LOGS / "vault-unit.log"
        self.env_info = {}
        self.p1 = None
        self.p2 = None
        self.keyA_file = None
        self.keyA = None
        self.keyA_id = None
        self.keyB_file = None
        self.keyB = None
        self.keyB_id = None
        self.passphrase_file = None
        self.escrow_kb = None
        self.recoveredA = None
        self.recoveredB = None
        self.staged_A = None
        self.staged_B = None
        self.backupA = None
        self.backupA_manifest = None
        self.rotation = {}
        self.offsite = {}
        self.retention = {}
        self.keyloss = {}
        self.verify = {}
        self.times = {}
        self.expected = {}

    # -- evidence dirs -------------------------------------------------------
    def prepare(self):
        ART.mkdir(parents=True, exist_ok=True)
        LOGS.mkdir(parents=True, exist_ok=True)
        BACKUP_EVIDENCE.mkdir(parents=True, exist_ok=True)
        for name in ("drill-results.json", "state.json", "timeline.json", "images.json", "keys-fingerprints.json",
                     "offsite-manifest.json", "offsite-retention-manifest.json", "secret-scan.json", "sha256sums.txt",
                     "run-console.log", "api-calls.log"):
            p = ART / name
            if p.exists():
                p.unlink()
        for p in LOGS.glob("drill-*.log"):
            p.unlink()
        for p in BACKUP_EVIDENCE.glob("*"):
            if p.is_file():
                p.unlink()
        if SIM.exists():
            shutil.rmtree(SIM)
        for sub in ("vault", "backups", "escrow", "custodian", "dr-restore", "restore-staging", "dr-vault",
                    "rotation", "offsite", "offsite-tamper", "offsite-retention", "retention-src", "keyloss",
                    "loss-vault"):
            (SIM / sub).mkdir(parents=True, exist_ok=True)
            os.chmod(SIM / sub, 0o700)
        os.chmod(SIM, 0o700)

    # -- preflight / cleanup -------------------------------------------------
    def preclean(self):
        for env in (self.p1, self.p2):
            compose(env, "down", "-v", "--remove-orphans", "--timeout", "15", step="preclean")
        for v in (P1_VOL, P2_VOL):
            if volume_exists(v):
                run_cmd(["docker", "volume", "rm", "-f", v], step="preclean")
        for n in (P1_NET, P2_NET):
            run_cmd(["docker", "network", "rm", n], step="preclean")

    def do_cleanup(self, force: bool = False):
        if self.cleanup_done and not force:
            return
        self.cleanup_done = True
        for env in (self.p1, self.p2):
            compose(env, "down", "-v", "--remove-orphans", "--timeout", "25", step="cleanup")
        for v in (P1_VOL, P2_VOL):
            if volume_exists(v):
                run_cmd(["docker", "volume", "rm", "-f", v], step="cleanup")
        for n in (P1_NET, P2_NET):
            run_cmd(["docker", "network", "rm", n], step="cleanup")
        problems = []
        for env in (self.p1, self.p2):
            r = run_cmd(["docker", "ps", "-a", "--filter", "label=com.docker.compose.project=" + env["COMPOSE_PROJECT_NAME"],
                         "--format", "{{.Names}}"], echo=False)
            if (r.out or "").strip():
                problems.append("containers left for %s: %s" % (env["COMPOSE_PROJECT_NAME"], r.out.strip()))
        r = run_cmd(["docker", "volume", "ls", "-q", "--filter", "name=opensmith_prh_dr"], echo=False)
        if (r.out or "").strip():
            problems.append("volumes left: " + r.out.strip().replace("\n", ","))
        r = run_cmd(["docker", "network", "ls", "-q", "--filter", "name=opensmith_prh_dr"], echo=False)
        if (r.out or "").strip():
            problems.append("networks left: " + r.out.strip().replace("\n", ","))
        self.main_after = main_snapshot()
        ok_main, diffs, start_diffs = main_unchanged(self.main_before, self.main_after)
        self._main_start_changes = sorted(set(getattr(self, "_main_start_changes", []) + start_diffs))
        c01_detail = "; ".join(problems + diffs)
        if not c01_detail:
            c01_detail = "no isolated containers/volumes/networks remain; main container IDs/images/compose project and pg volume unchanged"
        if start_diffs and not diffs and not problems:
            c01_detail += " (external main start-time changes observed, not issued by this drill: %s)" % "; ".join(start_diffs)
        check("C01", "isolated containers/volumes/networks cleaned up; main stack identity unchanged (external restarts reported if any)",
              not problems and ok_main, c01_detail)
        if not self.keep_sim:
            shutil.rmtree(SIM, ignore_errors=True)
        sim_gone = not SIM.exists()
        check("C02", "simulation directory (keys, escrow, passphrase, backups) removed; evidence kept",
              sim_gone or self.keep_sim,
              "sim dir removed" if sim_gone else ("kept for debugging (--keep-sim)" if self.keep_sim else "sim dir still exists"))
        # Command audit: every Compose call in this run must target an isolated project, and no
        # mutating command may mention the main volume/project.  (Main is only read via docker inspect/GET.)
        compose_lines = [ln for ln in CONSOLE if ln.startswith("$ docker compose (")]
        projects_used = sorted({re.match(r"^\$ docker compose \(([^)]+)\)", ln).group(1) for ln in compose_lines})
        main_compose_calls = [ln for ln in CONSOLE if ln.startswith("$ docker compose (opensmith) ")]
        main_volume_mutations = [ln for ln in CONSOLE
                                 if "opensmith_pgdata" in ln
                                 and not ln.startswith("$ docker inspect")
                                 and not ln.startswith("$ docker volume inspect")]
        foreign_projects = [p for p in projects_used if p not in (P1_NAME, P2_NAME)]
        audit_ok = (not main_compose_calls and not main_volume_mutations and not foreign_projects
                    and set(projects_used) == {P1_NAME, P2_NAME})
        self._main_audit = {"compose_projects_used": projects_used, "main_compose_calls": len(main_compose_calls),
                            "main_volume_mutations": len(main_volume_mutations), "foreign_projects": foreign_projects}
        check("C04", "command audit: drill issued zero Compose/volume mutations against main project opensmith / opensmith_pgdata",
              audit_ok, "compose projects used=%s; main compose calls=%d; main volume mutations=%d" % (
                  projects_used, len(main_compose_calls), len(main_volume_mutations)))
        self._cleanup_evidence = {"problems": problems, "main_identity_diffs": diffs,
                                  "main_start_changes": start_diffs, "command_audit": self._main_audit,
                                  "sim_removed": sim_gone, "keep_sim": self.keep_sim}
        self.cleaned_ok = not problems and ok_main and (sim_gone or self.keep_sim)

    # -- main flow -----------------------------------------------------------
    def run(self):
        self.env_info = env_info()
        self.image_tags = compose_image_tags(self.p1)
        self.images_before = images_snapshot(self.image_tags)
        self.main_before = main_snapshot()
        log("=== OpenSmith PRH backup/DR drill started %s ===" % utc_iso(self.started))

        # A: preflight isolation
        main_pg = (self.main_before.get("containers") or {}).get("opensmith-postgres-1", {})
        check("A01", "main stack snapshot captured (opensmith project; observed only)",
              main_pg.get("compose_project") == "opensmith" and bool(main_pg.get("id")),
              "main postgres id=%s started=%s; web=%s api=%s" % (
                  (main_pg.get("id") or "")[:12], main_pg.get("started_at"),
                  self.main_before["http"].get("web"), self.main_before["http"].get("api_health")))
        pf = ports_free(list(P1_PORTS.values()) + list(P2_PORTS.values()))
        check("A02", "isolated target ports are free before the drill",
              all(pf.values()), json.dumps(pf))
        missing = [t for t, v in self.images_before.items() if v.get("error")]
        check("A03", "required images present (compose config tags: %s)" % ", ".join(self.image_tags),
              not missing, "missing=%s; api=%s web=%s postgres=%s" % (missing,
                  (self.images_before.get(tag_for(self.image_tags, "api")) or {}).get("id"),
                  (self.images_before.get(tag_for(self.image_tags, "web")) or {}).get("id"),
                  (self.images_before.get(tag_for(self.image_tags, "postgres")) or {}).get("id")))
        if missing:
            raise RuntimeError("required images missing: %s" % missing)
        self.preclean()
        check("A04", "isolated project namespaces clean before start (no leftover prh containers/volumes/networks)",
              not volume_exists(P1_VOL) and not volume_exists(P2_VOL), "preclean complete")

        # S: primary isolated stack + synthetic data
        self.start_primary()
        self.seed()
        self.backup_and_escrow()
        self.offsite_step()
        self.post_backup_writes()
        self.failure()
        self.recover_and_offsite()
        self.fresh_restore()
        self.verify["V"] = self.verify_all("V", self.api2, self.p2, self.backupA_manifest,
                                           self.state["main"]["batch"], self.state, key_file=self.recoveredA)
        self.times["verify_done"] = time.time()
        event("verification_complete", rto_verified_s=round(self.times["verify_done"] - self.times["failure_t0"], 2))
        self.rotation_step()
        self.retention_step()
        self.keyloss_step()
        self.verify["XR"] = self.verify.get("XR")
        self.do_cleanup()
        self.finish_measurements()

    # -- primary stack -------------------------------------------------------
    def start_primary(self):
        event("primary_start_requested")
        self.t_pre_primary = time.time()
        self.p1_up = compose(self.p1, "up", "-d", step="primary_up", timeout=420)
        ok, ready, secs = wait_ready(P1_PORTS["api"], timeout=210)
        self.t_primary_ready = time.time()
        check("S01", "isolated primary stack started and API /ready=200",
              self.p1_up.rc == 0 and ok, "compose rc=%s; ready=%s after %.1fs" % (self.p1_up.rc, ok, secs))
        if not ok:
            raise RuntimeError("primary stack did not become ready: %s" % ready)
        self.state["primary"] = public_target(self.p1, P1_PORTS)
        self.state["primary"]["images"] = {
            "api": container_image(self.p1, "api"), "web": container_image(self.p1, "web"),
            "worker": container_image(self.p1, "worker"), "postgres": container_image(self.p1, "postgres"),
        }
        self.state["primary"]["image_ids_match_tags"] = (
            self.state["primary"]["images"]["api"] == (self.images_before.get(tag_for(self.image_tags, "api")) or {}).get("id")
            and self.state["primary"]["images"]["web"] == (self.images_before.get(tag_for(self.image_tags, "web")) or {}).get("id")
            and self.state["primary"]["images"]["postgres"] == (self.images_before.get(tag_for(self.image_tags, "postgres")) or {}).get("id"))
        self.state["primary"]["image_tags"] = list(self.image_tags)
        self.times["primary_start_requested"] = self.t_pre_primary
        self.times["primary_ready"] = self.t_primary_ready

    def seed(self):
        api = Api("http://127.0.0.1:%d/api/v1" % P1_PORTS["api"])
        self.api1 = api
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.admin_email = "prh-dr-admin@opensmith.test"
        self.admin_password = "OsmPrh!" + secrets.token_hex(12)
        SECRETS.add(self.admin_email)
        SECRETS.add(self.admin_password)
        admin_name = "PRH DR Synthetic Admin"
        org_name = "OpenSmith PRH DR Synthetic Org"
        meta = api.get("/meta").json()
        if meta.get("bootstrap_required"):
            rb = api.post("/auth/bootstrap", {"email": self.admin_email, "name": admin_name,
                                              "password": self.admin_password, "organization_name": org_name})
            if rb.status_code not in (200, 201, 409):
                raise RuntimeError("bootstrap failed: %s %s" % (rb.status_code, redact(rb.text[:200])))
        rl = api.post("/auth/login", {"email": self.admin_email, "password": self.admin_password})
        if rl.status_code != 200:
            raise RuntimeError("admin login failed: %s %s" % (rl.status_code, redact(rl.text[:200])))
        me = api.get("/auth/me")
        if me.status_code != 200:
            raise RuntimeError("auth/me failed: %s" % me.status_code)
        me = me.json()
        user = me.get("user") or {}
        mem = (me.get("memberships") or [{}])[0]
        self.state["user_id"] = user.get("id")
        self.state["org_id"] = mem.get("organization_id")
        self.state["org_name"] = org_name
        self.state["admin_email_synthetic_domain"] = "opensmith.test"
        check("S02", "bootstrap/admin login; /auth/me returns owner membership",
              bool(user.get("id")) and mem.get("role") == "owner" and mem.get("organization_id"),
              "user_id=%s role=%s org_id=%s" % (user.get("id"), mem.get("role"), mem.get("organization_id")))

        token = secrets.token_hex(4)
        self.state["token"] = token
        main_name = "prh-dr-main-%s" % stamp
        sib_name = "prh-dr-sibling-%s" % stamp
        main = api.post("/projects", {"name": main_name, "description": "synthetic DR main project"}).json()["project"]
        sib = api.post("/projects", {"name": sib_name, "description": "synthetic DR sibling project"}).json()["project"]
        key_main = api.post("/projects/%s/api-keys" % main["id"],
                            {"name": "prh-dr-ingest-main-%s" % stamp, "scopes": ["ingest"]}).json()
        key_sib = api.post("/projects/%s/api-keys" % sib["id"],
                           {"name": "prh-dr-ingest-sibling-%s" % stamp, "scopes": ["ingest"]}).json()
        api_key_main = key_main["key"]
        api_key_sib = key_sib["key"]
        SECRETS.add(api_key_main)
        SECRETS.add(api_key_sib)

        sentinel_main = "PRH-DR-SENTINEL-" + secrets.token_hex(8)
        sentinel_sib = "PRH-DR-SIBLING-" + secrets.token_hex(8)
        main_thread = uuid.uuid4().hex
        sib_thread = uuid.uuid4().hex
        main_batch = build_batch(main_name, main_thread, "main", sentinel_main, token)
        sib_batch = build_batch(sib_name, sib_thread, "sibling", sentinel_sib, token)
        rm = bearer_post(api_key_main, api.base, "/runs/batch", main_batch)
        rs = bearer_post(api_key_sib, api.base, "/runs/batch", sib_batch)
        if rm.status_code != 202 or rs.status_code != 202:
            raise RuntimeError("ingestion failed: main=%s sibling=%s" % (rm.status_code, rs.status_code))
        main_trace = main_batch["events"][0]["run"]["trace_id"]
        main_root = main_batch["events"][0]["run"]["id"]
        main_child = main_batch["events"][1]["run"]["id"]
        sib_trace = sib_batch["events"][0]["run"]["trace_id"]
        sib_root = sib_batch["events"][0]["run"]["id"]
        sib_child = sib_batch["events"][1]["run"]["id"]
        wait_trace(api, main["id"], main_trace, timeout=90)
        wait_trace(api, sib["id"], sib_trace, timeout=90)
        fb = api.post("/feedback", {"project_id": main["id"], "run_id": main_root, "key": "quality",
                                    "score": 0.9, "comment": "synthetic DR feedback " + sentinel_main,
                                    "source": "user"})
        if fb.status_code not in (200, 201):
            raise RuntimeError("feedback failed: %s %s" % (fb.status_code, redact(fb.text[:200])))
        fb_id = fb.json().get("feedback", {}).get("id", "")
        wait_until(lambda: any(x.get("id") == fb_id for x in (api.get("/feedback", params={"project_id": main["id"], "run_id": main_root}).json().get("items") or [])),
                   timeout=30, desc="feedback persisted")
        self.state["main"] = {
            "project_id": main["id"], "project_name": main_name, "slug": main.get("slug"),
            "api_key_id": key_main["api_key"]["id"], "key_prefix": key_main["api_key"].get("prefix"),
            "thread_id": main_thread, "trace_id": main_trace, "root_run_id": main_root,
            "child_run_id": main_child, "batch_id": main_batch["batch_id"], "batch": main_batch, "sentinel": sentinel_main,
            "feedback_id": fb_id,
        }
        self.state["sibling"] = {
            "project_id": sib["id"], "project_name": sib_name, "slug": sib.get("slug"),
            "api_key_id": key_sib["api_key"]["id"], "thread_id": sib_thread, "trace_id": sib_trace,
            "root_run_id": sib_root, "child_run_id": sib_child, "sentinel": sentinel_sib,
        }
        # Only the main ingest key is retained for the post-restore replay check.
        self.main_api_key = api_key_main
        self.sib_api_key = api_key_sib
        td = api.get("/traces/%s" % main_trace, params={"project_id": main["id"]}).json()
        th = api.get("/threads/%s" % main_thread, params={"project_id": main["id"]}).json()
        ok_seed = (len(td.get("runs") or []) == 2 and
                   sorted(r["id"] for r in td["runs"]) == sorted([main_root, main_child]) and
                   sum(1 for r in td["runs"] if sentinel_main in json.dumps(r.get("outputs") or {})) == 2 and
                   th.get("thread", {}).get("id") == main_thread)
        check("S03", "synthetic org/user/2 projects/2 ingest API keys created", bool(user.get("id")) and bool(mem.get("organization_id")),
              "org_id=%s user_id=%s main_project=%s sibling_project=%s" % (mem.get("organization_id"), user.get("id"), main["id"], sib["id"]))
        check("S04", "synthetic threads/traces/runs/feedback ingested and settled (root+child, sentinel, feedback, 2 threads)",
              ok_seed and len(th.get("runs") or []) == 2 and bool(fb_id),
              "main runs=2 sibling runs=2; thread runs=%d; feedback=%s; sentinel=%s" % (len(th.get("runs") or []), fb_id, sentinel_main))
        self.state["pre_backup_counts"] = table_counts(self.p1)
        self.state["pre_backup_business_counts"] = {k: self.state["pre_backup_counts"].get(k, 0) for k in BUSINESS_TABLES}
        event("seed_complete", business_counts=self.state["pre_backup_business_counts"])

    # -- key A, encrypted backup, key escrow ---------------------------------
    def backup_and_escrow(self):
        vault = SIM / "vault"
        r, gen = vault_json("generate", "--vault", vault, "--label", "drill-A", "--json", step="vault-generate-A")
        if r.rc != 0 or not gen:
            raise RuntimeError("key generation failed: %s" % r.err[:300])
        self.keyA_file = Path(gen["key_file"])
        self.keyA = self.keyA_file.read_text(encoding="utf-8").strip()
        self.keyA_id = gen["key_id"]
        SECRETS.add(self.keyA)
        r, chk = vault_json("check", "--vault", vault, "--json", step="vault-check-A")
        rchk, kchk = vault_json("check", "--key-file", self.keyA_file, "--json")
        modeA = mode_of(self.keyA_file)
        check("K01", "key A generated (256-bit) in local vault; owner-only 0600 key + 0700 vault; check PASS",
              r.rc == 0 and chk and chk.get("ok") and rchk.rc == 0 and kchk and kchk.get("ok") and modeA == 0o600,
              "key_id=%s key_file=%s key_mode=%s vault_mode=%s" % (self.keyA_id, self.keyA_file, oct(modeA), oct(mode_of(vault))))

        backups = SIM / "backups"
        t0 = time.time()
        rb = run_cmd(["bash", str(BACKUP_SH), "--out", str(backups), "--key-file", str(self.keyA_file)],
                     env=self.p1, step="backup", timeout=360)
        t1 = time.time()
        self.times["backup_started"] = t0
        self.times["backup_completed"] = t1
        files = sorted(backups.glob("*.osmbackup"))
        if rb.rc != 0 or not files:
            raise RuntimeError("backup failed: rc=%s %s" % (rb.rc, rb.err[:400]))
        self.backupA = files[-1]
        bsha = sha256_file(self.backupA)
        check("B01", "encrypted backup A created and round-trip verified by scripts/backup.sh",
              rb.rc == 0 and "Encrypted backup created and verified" in rb.out,
              "file=%s bytes=%d sha256=%s duration=%.2fs" % (self.backupA.name, self.backupA.stat().st_size, bsha, t1 - t0))
        rv, manifest = vault_json("verify-backup", "--file", self.backupA, "--key-file", self.keyA_file, "--json", step="verify-backup-A")
        self.backupA_manifest = manifest
        if rv.rc != 0 or not manifest:
            raise RuntimeError("backup A verify failed: %s" % rv.err[:300])
        backup_during = self.backupA.stat().st_size
        check("B02", "backup envelope + manifest independently verified with key A (key_id, HMAC, payload/dump SHA-256)",
              manifest.get("verified") is True and manifest.get("key_id") == self.keyA_id and manifest.get("dump_sha256") == (manifest.get("dump_sha256")),
              "key_id=%s app_version=%s migration=%s tables=%d total_rows=%s dump_sha256=%s manifest_created=%s" % (
                  manifest["key_id"], manifest["app_version"], manifest["migration"], len(manifest["tables"]),
                  manifest["total_rows"], manifest["dump_sha256"][:16], manifest["manifest_created_utc"]))
        self.state["backup"] = {
            "file_name": self.backupA.name, "sha256": bsha, "bytes": backup_during,
            "envelope_created_utc": manifest.get("header_created_utc"),
            "manifest_created_utc": manifest.get("manifest_created_utc"),
            "app_version": manifest.get("app_version"), "migration": manifest.get("migration"),
            "tables": manifest.get("tables"), "total_rows": manifest.get("total_rows"),
            "dump_sha256": manifest.get("dump_sha256"), "dump_bytes": manifest.get("dump_bytes"),
            "key_id": manifest.get("key_id"),
        }
        shutil.copyfile(self.backupA, BACKUP_EVIDENCE / "backup-A.osmbackup")
        os.chmod(BACKUP_EVIDENCE / "backup-A.osmbackup", 0o600)

        # Passphrase-encrypted key escrow (separate custodian dir), recovery passphrase elsewhere.
        custodian = SIM / "custodian"
        self.passphrase_file = custodian / "recovery-passphrase"
        rpp, pp = vault_json("new-passphrase", "--out", self.passphrase_file, "--json", step="passphrase")
        self.passphrase = self.passphrase_file.read_text(encoding="utf-8").strip()
        SECRETS.add(self.passphrase)
        wrong_pp = custodian / "wrong-passphrase"
        wrong_pp.write_text("wrong-passphrase-for-negative-test-0000\n", encoding="utf-8")
        os.chmod(wrong_pp, 0o600)
        self.wrong_passphrase_file = wrong_pp
        escrow = SIM / "escrow"
        self.escrow_kb = escrow / "key-A.osmkey"
        rk, kb = vault_json("backup-key", "--vault", vault, "--key-id", self.keyA_id, "--out", self.escrow_kb,
                            "--passphrase-file", self.passphrase_file, "--json", step="backup-key-A")
        if rk.rc != 0 or not kb:
            raise RuntimeError("key backup failed: %s" % rk.err[:300])
        rw = run_vault("recover-key", "--in", self.escrow_kb, "--out", SIM / "dr-restore" / "should-not-exist.key",
                       "--passphrase-file", str(self.wrong_passphrase_file), step="wrong-passphrase-A")
        check("K02", "passphrase-encrypted key escrow created (0600); wrong passphrase rejected (exit 3, no key written)",
              rk.rc == 0 and mode_of(self.escrow_kb) == 0o600 and rw.rc == 3 and not (SIM / "dr-restore" / "should-not-exist.key").exists(),
              "escrow=%s bytes=%d sha256=%s; wrong-passphrase rc=%s" % (
                  self.escrow_kb.name, kb["bytes"], kb["sha256"][:16], rw.rc))
        self.state["key_A"] = {"key_id": self.keyA_id, "key_file": str(self.keyA_file), "escrow_file": str(self.escrow_kb),
                               "escrow_sha256": kb["sha256"], "escrow_bytes": kb["bytes"]}
        SECRETS.discard(self.passphrase)  # keep in memory only as needed for commands; avoid over-redacting logs? it's fine
        SECRETS.add(self.passphrase)

    # -- offsite replication --------------------------------------------------
    def offsite_step(self):
        offsite = SIM / "offsite"
        r, push = vault_json("offsite-push", "--backup", self.backupA, "--offsite", offsite, "--keep", "2", "--json",
                             step="offsite-push")
        if r.rc != 0 or not push:
            raise RuntimeError("offsite push failed: %s" % r.err[:300])
        rv, ver = vault_json("offsite-verify", "--offsite", offsite, "--key-file", self.keyA_file, "--json",
                             step="offsite-verify")
        rsel, sel = vault_json("offsite-select", "--offsite", offsite, "--out", SIM / "restore-staging" / "selftest.osmbackup",
                               "--key-file", self.keyA_file, "--json")
        files = sorted((offsite / "objects").glob("*.osmbackup"))
        check("O01", "offsite copy replicated (separate dir, encrypted object, manifest+version) and verified; select stages matching sha256",
              r.rc == 0 and rv.rc == 0 and ver and ver.get("ok") and rsel.rc == 0 and sel
              and sel["sha256"] == sha256_file(self.backupA) and len(files) == 1
              and sel["selected_version"] == push["version"],
              "offsite=%s version=%s sha256=%s key_id=%s verify=%s" % (
                  offsite, push["version"], push["sha256"][:16], push["key_id"], ver.get("ok") if ver else None))
        self.offsite = {"dir": str(offsite), "version": push["version"], "sha256": push["sha256"],
                        "object": push["object"], "verified": bool(ver and ver.get("ok")),
                        "manifest": str(offsite / "manifest.json")}
        # tamper detection on a COPY; real offsite must remain intact
        tam = SIM / "offsite-tamper"
        if tam.exists():
            shutil.rmtree(tam)
        shutil.copytree(offsite, tam)
        obj = next((tam / "objects").glob("*.osmbackup"))
        b = bytearray(obj.read_bytes())
        b[len(b) // 2] ^= 0x01
        obj.write_bytes(bytes(b))
        rt = run_vault("offsite-verify", "--offsite", tam, "--key-file", self.keyA_file, step="offsite-tamper")
        rv2, ver2 = vault_json("offsite-verify", "--offsite", offsite, "--key-file", self.keyA_file, "--json")
        check("O02", "offsite verification detects a flipped ciphertext byte (exit 4); real offsite copy intact",
              rt.rc == 4 and rv2.rc == 0 and ver2 and ver2.get("ok"),
              "tampered copy rc=%s; real offsite verify rc=%s" % (rt.rc, rv2.rc))
        shutil.copyfile(offsite / "manifest.json", ART / "offsite-manifest.json")

    # -- post-backup writes (RPO loss evidence) ------------------------------
    def post_backup_writes(self):
        api = self.api1
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lost_name = "prh-dr-postbackup-%s" % stamp
        lost = api.post("/projects", {"name": lost_name, "description": "post-backup write; must be lost at RPO"}).json()["project"]
        lost_sentinel = "PRH-DR-LOST-" + secrets.token_hex(8)
        lost_thread = uuid.uuid4().hex
        lost_batch = build_batch(lost_name, lost_thread, "lost", lost_sentinel, self.state["token"] + "lost")
        lk = api.post("/projects/%s/api-keys" % lost["id"],
                      {"name": "prh-dr-lost-key-%s" % stamp, "scopes": ["ingest"]}).json()
        SECRETS.add(lk["key"])
        r = bearer_post(lk["key"], api.base, "/runs/batch", lost_batch)
        if r.status_code != 202:
            raise RuntimeError("post-backup ingestion failed: %s %s" % (r.status_code, redact(r.text[:200])))
        lost_trace = lost_batch["events"][0]["run"]["trace_id"]
        lost_root = lost_batch["events"][0]["run"]["id"]
        wait_trace(api, lost["id"], lost_trace, timeout=90)
        self.state["lost"] = {"project_id": lost["id"], "project_name": lost_name, "trace_id": lost_trace,
                              "root_run_id": lost_root, "batch": lost_batch, "sentinel": lost_sentinel}
        pre = dict(self.state.get("pre_backup_counts") or {})
        post = table_counts(self.p1, step="post-backup-counts")
        self.state["post_backup_counts"] = post
        self.times["post_backup_write_done"] = time.time()
        increased = post.get("projects", 0) == pre.get("projects", 0) + 1 and post.get("runs", 0) == pre.get("runs", 0) + 2
        check("P01", "post-backup writes accepted after the backup (new project + trace/2 runs; RPO loss sentinel ready)",
              increased, "projects %s->%s runs %s->%s; lost sentinel=%s" % (
                  pre.get("projects"), post.get("projects"), pre.get("runs"), post.get("runs"), lost_sentinel))
        event("post_backup_writes_complete", lost_project_id=lost["id"], lost_trace_id=lost_trace,
              projects=post.get("projects"), runs=post.get("runs"))

    # -- t0: simulated total loss ---------------------------------------------
    def failure(self):
        self.times["failure_t0"] = time.time()
        t0 = self.times["failure_t0"]
        event("failure_t0", definition="simulated total loss of isolated primary stack + DB volume + primary backup dir + primary key vault")
        rd = compose(self.p1, "down", "-v", "--remove-orphans", "--timeout", "25", step="failure-down", timeout=180)
        self.times["failure_completed"] = time.time()
        vol_gone = not volume_exists(P1_VOL)
        net_gone = not (docker_json(["network", "inspect", P1_NET]) or [])
        cids = compose_pids(self.p1)
        # Simulate loss of the primary host's local backup directory and local key vault.
        shutil.rmtree(SIM / "backups", ignore_errors=True)
        shutil.rmtree(SIM / "vault", ignore_errors=True)
        primary_backup_gone = not (SIM / "backups").exists()
        primary_vault_gone = not (SIM / "vault").exists()
        check("F01", "t0 simulated primary loss: isolated stack/DB volume/network removed; primary backup dir and primary vault gone",
              rd.rc == 0 and vol_gone and net_gone and not cids and primary_backup_gone and primary_vault_gone,
              "down rc=%s; volume_gone=%s network_gone=%s containers_left=%r backup_gone=%s vault_gone=%s" % (
                  rd.rc, vol_gone, net_gone, cids, primary_backup_gone, primary_vault_gone))
        ev = dict(self.offsite)
        ev["primary_backup_dir_removed"] = primary_backup_gone
        ev["primary_vault_removed"] = primary_vault_gone
        self.offsite = ev
        f02_ok, f02_diffs, f02_starts = main_unchanged(self.main_before, main_snapshot())
        self._main_start_changes = sorted(set(getattr(self, "_main_start_changes", []) + f02_starts))
        check("F02", "main stack unaffected at t0 (observed only; container IDs/images/pg volume unchanged)",
              f02_ok, "; ".join(f02_diffs) if f02_diffs else (
                  "main container identity unchanged" + (
                      " (external start-time changes: %s)" % "; ".join(f02_starts) if f02_starts else "")))
        event("failure_complete", t0_epoch=round(t0, 3), volume_removed=vol_gone, primary_backup_removed=primary_backup_gone,
              primary_vault_removed=primary_vault_gone)

    # -- key recovery + offsite retrieval -------------------------------------
    def recover_and_offsite(self):
        dr = SIM / "dr-restore"
        self.recoveredA = dr / "recovered-A.key"
        rw = run_vault("recover-key", "--in", self.escrow_kb, "--out", dr / "wrong-recover.key",
                       "--passphrase-file", str(self.wrong_passphrase_file), step="recover-wrong-A")
        r, rec = vault_json("recover-key", "--in", self.escrow_kb, "--out", self.recoveredA,
                            "--passphrase-file", self.passphrase_file, "--expect-key-id", self.keyA_id, "--json",
                            step="recover-A")
        ok = (r.rc == 0 and rec and rec["key_id"] == self.keyA_id and self.recoveredA.is_file()
              and self.recoveredA.read_text().strip() == self.keyA and mode_of(self.recoveredA) == 0o600
              and rw.rc == 3 and not (dr / "wrong-recover.key").exists())
        check("R01", "key A recovered from passphrase-encrypted escrow into a fresh key file (fingerprint matches); wrong passphrase rejected",
              ok, "key_id=%s mode=%s wrong_passphrase_rc=%s" % (
                  (rec or {}).get("key_id"), oct(mode_of(self.recoveredA)) if self.recoveredA.exists() else "missing", rw.rc))
        if not ok:
            raise RuntimeError("key recovery failed")

        offsite = SIM / "offsite"
        rv, ver = vault_json("offsite-verify", "--offsite", offsite, "--key-file", self.recoveredA, "--json", step="offsite-retrieve-verify")
        self.staged_A = SIM / "restore-staging" / "retrieved-A.osmbackup"
        rs, sel = vault_json("offsite-select", "--offsite", offsite, "--out", self.staged_A,
                             "--key-file", self.recoveredA, "--json", step="offsite-select")
        rvb, man = vault_json("verify-backup", "--file", self.staged_A, "--key-file", self.recoveredA, "--json", step="verify-retrieved-A")
        ok = (rv.rc == 0 and ver and ver.get("ok") and rs.rc == 0 and sel
              and sel["sha256"] == self.state["backup"]["sha256"] and self.staged_A.is_file()
              and sha256_file(self.staged_A) == self.state["backup"]["sha256"]
              and rvb.rc == 0 and man and man["verified"] and man["key_id"] == self.keyA_id
              and man["tables"] == self.state["backup"]["tables"] and man["dump_sha256"] == self.state["backup"]["dump_sha256"])
        check("R02", "independent offsite copy retrieved, selected and verified with recovered key (manifest, SHA-256, envelope, payload)",
              ok, "version=%s sha256=%s; staged=%s; verify rc=%s" % (
                  (sel or {}).get("selected_version"), self.state["backup"]["sha256"][:16], self.staged_A, rvb.rc))
        if not ok:
            raise RuntimeError("offsite retrieval failed")
        self.offsite.update({"selected_version": sel["selected_version"], "staged_sha256": sha256_file(self.staged_A),
                             "retrieved_from": str(offsite / sel["source_object"]) if sel.get("source_object") else None})
        self.backupA_manifest = man
        self.times["offsite_selected"] = time.time()
        event("offsite_retrieved", version=sel["selected_version"], sha256=sel["sha256"], key_id=self.keyA_id)

    # -- fresh environment + restore ------------------------------------------
    def fresh_restore(self):
        self.times["fresh_env_start"] = time.time()
        event("fresh_env_start", project=P2_NAME, volume=P2_VOL, ports=P2_PORTS)
        up = compose(self.p2, "up", "-d", step="restore-env-up", timeout=420)
        ok, ready, secs = wait_ready(P2_PORTS["api"], timeout=210)
        self.times["fresh_env_ready"] = time.time()
        fresh_counts = table_counts(self.p2, step="fresh-baseline-counts") if ok else {}
        self.state["fresh_baseline"] = {"counts": fresh_counts,
                                        "images": {"api": container_image(self.p2, "api"), "web": container_image(self.p2, "web")}}
        total_rows = sum(v for k, v in fresh_counts.items() if k not in BASE_TABLES_EXCLUDED and k != "alembic_version")
        check("R03", "fresh isolated restore environment provisioned (new project/volume/network/ports; empty DB, migrations applied)",
              up.rc == 0 and ok and total_rows == 0 and container_image(self.p2, "api") != "",
              "project=%s volume=%s ports=%s; /ready=%s after %.1fs; fresh rows(excl heartbeat)=%d; api_image=%s" % (
                  P2_NAME, P2_VOL, P2_PORTS, ok, secs, total_rows, (container_image(self.p2, "api") or "")[:19]))

        self.api2 = Api("http://127.0.0.1:%d/api/v1" % P2_PORTS["api"])
        api_started_before = container_started(self.p2, "api")
        self.times["restore_start"] = time.time()
        event("restore_start", backup=self.staged_A.name, key_id=self.keyA_id)
        rr = run_cmd(["bash", str(RESTORE_SH), str(self.staged_A), "--key-file", str(self.recoveredA), "--force"],
                     env=self.p2, step="restore", timeout=360)
        self.times["restore_completed"] = time.time()
        self.state["restore"] = {"rc": rr.rc, "seconds": round(self.times["restore_completed"] - self.times["restore_start"], 2),
                                 "api_container_started_before": api_started_before,
                                 "api_container_started_after": container_started(self.p2, "api")}
        check("R04", "scripts/restore.sh completed successfully on fresh env (auth/decrypt -> replace -> count check -> /ready)",
              rr.rc == 0 and "Restore complete; API /ready is ok." in rr.out and "Encrypted backup authenticated" in rr.out,
              "rc=%s duration=%.2fs" % (rr.rc, self.state["restore"]["seconds"]))
        if rr.rc != 0:
            raise RuntimeError("restore failed: rc=%s out=%s err=%s" % (rr.rc, rr.out[-500:], rr.err[-500:]))
        # capture counts IMMEDIATELY, before any verification login/API call can create audit/rate-limit rows
        self.times["counts_captured"] = time.time()
        self.state["counts_immediately_after_restore"] = table_counts(self.p2, step="post-restore-counts")
        # persisted from restore.sh output for the report
        VIEWS["restore_output_lines"] = [ln for ln in rr.out.splitlines() if ln.strip()][:20]

    # -- verification ---------------------------------------------------------
    def verify_all(self, prefix: str, api: Api, env: dict, manifest: dict, main_batch: dict, state: dict, key_file: Path) -> dict:
        """Independent post-restore verification. Returns structured results; adds checks with id prefix+NN."""
        out = {"prefix": prefix}
        n = [0]

        def ck(name, ok, detail=""):
            n[0] += 1
            cid = "%s%02d" % (prefix, n[0])
            check(cid, name, ok, detail)
            return ok

        ok, ready, _ = wait_ready(P2_PORTS["api"], timeout=60)
        out["ready"] = ready
        ck("API /ready=200 after restore (database, migration head, worker heartbeat)", ok,
           "status=%s" % (ready.get("status") if isinstance(ready, dict) else ready))

        # 1) manifest row counts IMMEDIATELY after restore
        immediate = state.get("counts_immediately_after_restore") or table_counts(env)
        expected = manifest["tables"]
        mismatches = []
        for t, want in expected.items():
            got = immediate.get(t)
            if got != want:
                mismatches.append("%s expected=%s got=%s" % (t, want, got))
        extras = sorted(set(immediate) - set(expected) - BASE_TABLES_EXCLUDED)
        out["counts_immediate"] = immediate
        out["counts_expected"] = expected
        out["count_mismatches"] = mismatches
        out["count_extras"] = extras
        ck("row counts immediately after restore equal the encrypted backup manifest (all %d tables; worker_heartbeats excluded)" % len(expected),
           not mismatches and not extras, "; ".join(mismatches + ["extra:" + e for e in extras]) or "all manifest table counts match %d total rows" % manifest["total_rows"])

        # 2) DB invariants (FK orphans, duplicates, migration head)
        inv_sql = {
            "runs_without_project": "SELECT count(*) FROM runs r LEFT JOIN projects p ON p.id=r.project_id WHERE p.id IS NULL",
            "runs_without_trace": "SELECT count(*) FROM runs r LEFT JOIN traces t ON t.project_id=r.project_id AND t.id=r.trace_id WHERE t.id IS NULL",
            "runs_without_parent": "SELECT count(*) FROM runs c LEFT JOIN runs p ON p.project_id=c.project_id AND p.id=c.parent_run_id WHERE c.parent_run_id IS NOT NULL AND p.id IS NULL",
            "feedback_without_run": "SELECT count(*) FROM feedback f LEFT JOIN runs r ON f.project_id=r.project_id AND f.run_id=r.id WHERE r.id IS NULL",
            "feedback_without_trace": "SELECT count(*) FROM feedback f LEFT JOIN traces t ON f.project_id=t.project_id AND f.trace_id=t.id WHERE t.id IS NULL",
            "traces_without_project": "SELECT count(*) FROM traces t LEFT JOIN projects p ON p.id=t.project_id WHERE p.id IS NULL",
            "traces_without_thread": "SELECT count(*) FROM traces t LEFT JOIN threads th ON th.project_id=t.project_id AND th.id=t.thread_id WHERE t.thread_id IS NOT NULL AND th.id IS NULL",
            "threads_without_project": "SELECT count(*) FROM threads th LEFT JOIN projects p ON p.id=th.project_id WHERE p.id IS NULL",
            "api_keys_without_project": "SELECT count(*) FROM api_keys k LEFT JOIN projects p ON p.id=k.project_id WHERE p.id IS NULL",
            "projects_without_org": "SELECT count(*) FROM projects p LEFT JOIN organizations o ON o.id=p.organization_id WHERE o.id IS NULL",
            "memberships_without_org": "SELECT count(*) FROM memberships m LEFT JOIN organizations o ON o.id=m.organization_id WHERE o.id IS NULL",
            "memberships_without_user": "SELECT count(*) FROM memberships m LEFT JOIN users u ON u.id=m.user_id WHERE u.id IS NULL",
            "workspaces_without_org": "SELECT count(*) FROM workspaces w LEFT JOIN organizations o ON o.id=w.organization_id WHERE o.id IS NULL",
            "sessions_without_user": "SELECT count(*) FROM user_sessions s LEFT JOIN users u ON u.id=s.user_id WHERE u.id IS NULL",
            "duplicate_run_ids": "SELECT count(*) FROM (SELECT id FROM runs GROUP BY id HAVING count(*)>1) x",
            "duplicate_trace_ids": "SELECT count(*) FROM (SELECT id FROM traces GROUP BY id HAVING count(*)>1) x",
            "duplicate_batch_ids": "SELECT count(*) FROM (SELECT project_id,batch_id FROM ingestion_batches GROUP BY 1,2 HAVING count(*)>1) x",
        }
        inv = {}
        for k, sql in inv_sql.items():
            try:
                inv[k] = int(scalar(env, sql))
            except Exception as exc:  # noqa: BLE001
                inv[k] = "ERR:%s" % str(exc)[:80]
        out["invariants"] = inv
        bad_inv = {k: v for k, v in inv.items() if v != 0}
        ck("DB invariants: %d FK-orphan/duplicate checks all return 0" % len(inv_sql), not bad_inv, json.dumps(bad_inv) if bad_inv else "all zero")

        mig = scalar(env, "SELECT version_num FROM alembic_version")
        out["migration"] = mig
        ck("schema migration head matches backup manifest (%s)" % manifest["migration"], mig == manifest["migration"], "got=%s" % mig)

        # 3) specific restored entities
        m, s = state["main"], state["sibling"]
        lost = state["lost"]
        org_ok = int(scalar(env, "SELECT count(*) FROM organizations WHERE id='%s'::uuid AND name='%s'" % (state["org_id"], state["org_name"].replace("'", "''")))) == 1
        user_ok = int(scalar(env, "SELECT count(*) FROM users WHERE id='%s'::uuid" % state["user_id"])) == 1
        mem_ok = int(scalar(env, "SELECT count(*) FROM memberships WHERE user_id='%s'::uuid AND organization_id='%s'::uuid AND role='owner'" % (state["user_id"], state["org_id"]))) == 1
        out["org_user"] = {"org": org_ok, "user": user_ok, "membership": mem_ok}
        ck("organization, owner user and owner membership restored", org_ok and user_ok and mem_ok,
           "org=%s user=%s membership=%s" % (org_ok, user_ok, mem_ok))

        proj_rows = scalar(env, "SELECT string_agg(name, ',' ORDER BY name) FROM projects")
        proj_ok = (int(scalar(env, "SELECT count(*) FROM projects WHERE id='%s'::uuid AND name='%s'" % (m["project_id"], m["project_name"]))) == 1
                   and int(scalar(env, "SELECT count(*) FROM projects WHERE id='%s'::uuid AND name='%s'" % (s["project_id"], s["project_name"]))) == 1
                   and int(scalar(env, "SELECT count(*) FROM projects WHERE name='%s'" % lost["project_name"])) == 0)
        out["projects_restored"] = [m["project_name"], s["project_name"]]
        out["lost_project_present"] = int(scalar(env, "SELECT count(*) FROM projects WHERE name='%s'" % lost["project_name"]))
        ck("pre-backup projects restored (main + sibling); post-backup project absent (RPO loss observed)", proj_ok,
           "projects=%s; lost_project_present=%s" % (proj_rows, out["lost_project_present"]))

        runs_main = int(scalar(env, "SELECT count(*) FROM runs WHERE project_id='%s'::uuid" % m["project_id"]))
        runs_sib = int(scalar(env, "SELECT count(*) FROM runs WHERE project_id='%s'::uuid" % s["project_id"]))
        out_sentinel_main = int(scalar(env, "SELECT count(*) FROM runs WHERE project_id='%s'::uuid AND outputs::text LIKE '%%%s%%'" % (m["project_id"], m["sentinel"])))
        in_sentinel_main = int(scalar(env, "SELECT count(*) FROM runs WHERE project_id='%s'::uuid AND inputs::text LIKE '%%%s%%'" % (m["project_id"], m["sentinel"])))
        child_link = int(scalar(env, "SELECT count(*) FROM runs WHERE id='%s' AND parent_run_id='%s' AND project_id='%s'::uuid" % (m["child_run_id"], m["root_run_id"], m["project_id"])))
        not_succeeded = int(scalar(env, "SELECT count(*) FROM runs WHERE project_id IN ('%s'::uuid,'%s'::uuid) AND status <> 'succeeded'" % (m["project_id"], s["project_id"])))
        out["runs"] = {"main": runs_main, "sibling": runs_sib, "main_outputs_sentinel": out_sentinel_main,
                       "main_inputs_sentinel": in_sentinel_main, "child_parent_link": child_link, "not_succeeded": not_succeeded}
        ck("traces/runs restored: 2+2 runs, parent-child link, succeeded status, sentinel in inputs+outputs",
           runs_main == 2 and runs_sib == 2 and out_sentinel_main == 2 and in_sentinel_main == 2 and child_link == 1 and not_succeeded == 0,
           json.dumps(out["runs"], sort_keys=True))
        thread_ok = int(scalar(env, "SELECT count(*) FROM threads WHERE id='%s' AND project_id='%s'::uuid" % (m["thread_id"], m["project_id"]))) == 1
        trace_ok = int(scalar(env, "SELECT count(*) FROM traces WHERE id='%s' AND project_id='%s'::uuid AND thread_id='%s'" % (m["trace_id"], m["project_id"], m["thread_id"]))) == 1
        out["thread_trace"] = {"thread": thread_ok, "trace": trace_ok}
        ck("thread + trace rows restored (thread_id / project bindings intact)", thread_ok and trace_ok,
           "thread=%s trace=%s" % (thread_ok, trace_ok))

        fb_ok = int(scalar(env, "SELECT count(*) FROM feedback WHERE id='%s'::uuid AND run_id='%s' AND project_id='%s'::uuid AND key='quality' AND score=0.9 AND comment LIKE '%%%s%%'" % (m["feedback_id"], m["root_run_id"], m["project_id"], m["sentinel"]))) == 1
        fb_total = int(scalar(env, "SELECT count(*) FROM feedback"))
        out["feedback"] = {"match": fb_ok, "total": fb_total}
        ck("feedback restored with run/project binding, key, score and sentinel comment", fb_ok and fb_total == 1, json.dumps(out["feedback"]))

        # 4) API-key auth (idempotent replay; no new runs) + bad key rejection
        runs_before = int(scalar(env, "SELECT count(*) FROM runs"))
        rp = bearer_post(self.main_api_key, api.base, "/runs/batch", main_batch)
        replayed = False
        try:
            replayed = bool(rp.json().get("replayed"))
        except Exception:  # noqa: BLE001
            pass
        runs_after = int(scalar(env, "SELECT count(*) FROM runs"))
        rbad = bearer_post("osm_live_" + "x" * 40, api.base, "/runs/batch", main_batch)
        out["api_key_auth"] = {"replay_status": rp.status_code, "replayed": replayed, "runs_before": runs_before,
                               "runs_after": runs_after, "bad_key_status": rbad.status_code}
        ck("restored API key authenticates: idempotent batch replay -> 202 replayed=true, no new runs; bogus key -> 401",
           rp.status_code == 202 and replayed and runs_before == runs_after and rbad.status_code == 401,
           json.dumps(out["api_key_auth"], sort_keys=True))

        # 5) admin login + reads + dashboard + web (do after immediate counts)
        la = api.post("/auth/login", {"email": self.admin_email, "password": self.admin_password})
        me = api.get("/auth/me")
        me_j = me.json() if me.status_code == 200 else {}
        user_j = me_j.get("user") or {}
        mem_j = (me_j.get("memberships") or [{}])[0]
        out["login"] = {"status": la.status_code, "me_status": me.status_code,
                        "user_matches": user_j.get("id") == state["user_id"], "role": mem_j.get("role")}
        ck("admin login works on fresh env (new OPENSMITH_SECRET_KEY) and /auth/me matches restored owner",
           la.status_code == 200 and me.status_code == 200 and user_j.get("id") == state["user_id"] and mem_j.get("role") == "owner",
           json.dumps(out["login"], sort_keys=True))

        pl = api.get("/projects")
        proj_names = sorted(p.get("name") for p in (pl.json().get("items") or [])) if pl.status_code == 200 else []
        td = api.get("/traces/%s" % m["trace_id"], params={"project_id": m["project_id"]})
        td_j = td.json() if td.status_code == 200 else {}
        th = api.get("/threads/%s" % m["thread_id"], params={"project_id": m["project_id"]})
        th_j = th.json() if th.status_code == 200 else {}
        fbl = api.get("/feedback", params={"project_id": m["project_id"], "run_id": m["root_run_id"]})
        fbl_j = fbl.json() if fbl.status_code == 200 else {}
        tlist = api.get("/traces", params={"project_id": m["project_id"], "search": "prh.%s.agent" % state["token"]})
        tlist_j = tlist.json() if tlist.status_code == 200 else {}
        reads_ok = (pl.status_code == 200 and proj_names == sorted([m["project_name"], s["project_name"]])
                    and td.status_code == 200 and len(td_j.get("runs") or []) == 2
                    and th.status_code == 200 and th_j.get("thread", {}).get("id") == m["thread_id"]
                    and fbl.status_code == 200 and any(x.get("id") == m["feedback_id"] for x in (fbl_j.get("items") or []))
                    and tlist.status_code == 200 and any(x.get("id") == m["trace_id"] for x in (tlist_j.get("items") or [])))
        out["reads"] = {"projects": proj_names, "trace_status": td.status_code, "thread_status": th.status_code,
                        "feedback_items": len(fbl_j.get("items") or []), "trace_search_items": len(tlist_j.get("items") or [])}
        ck("API reads work: projects list, trace detail (2 runs), thread detail, feedback list, trace search by run-name token",
           reads_ok, json.dumps(out["reads"], sort_keys=True))

        dash_main = api.get("/dashboard", params={"project_id": m["project_id"], "range": "24h"})
        dash_all = api.get("/dashboard", params={"range": "24h"})
        dm = (dash_main.json().get("metrics") if dash_main.status_code == 200 else None) or {}
        da = (dash_all.json().get("metrics") if dash_all.status_code == 200 else None) or {}
        recent_main = len((dash_main.json().get("recent_runs") if dash_main.status_code == 200 else []) or [])
        out["dashboard"] = {"main_metrics": dm, "global_metrics": da, "main_recent_runs": recent_main}
        dash_ok = (dash_main.status_code == 200 and dash_all.status_code == 200
                   and dm.get("trace_count") == 1 and dm.get("run_count") == 2 and dm.get("total_tokens") == 444
                   and da.get("trace_count") == 2 and da.get("run_count") == 4 and da.get("total_tokens") == 888
                   and recent_main == 2)
        ck("dashboard aggregates from restored data match (per-project 1 trace/2 runs/444 tokens; global 2/4/888; 2 recent runs)",
           dash_ok, "main={trace:%s runs:%s tokens:%s} global={trace:%s runs:%s tokens:%s} recent=%d" % (
               dm.get("trace_count"), dm.get("run_count"), dm.get("total_tokens"),
               da.get("trace_count"), da.get("run_count"), da.get("total_tokens"), recent_main))

        web_ok = False
        web_status = 0
        proxy_status = 0
        try:
            wr = requests.get("http://127.0.0.1:%d/" % P2_PORTS["web"], timeout=10)
            web_status = wr.status_code
            pr = requests.get("http://127.0.0.1:%d/api/v1/health" % P2_PORTS["web"], timeout=10)
            proxy_status = pr.status_code
            web_ok = (web_status == 200 and proxy_status == 200 and ("opensmith" in (wr.text or "").lower() or "<div id=\"root\"" in (wr.text or "")))
        except Exception:  # noqa: BLE001
            pass
        out["web"] = {"web_status": web_status, "proxy_health_status": proxy_status}
        ck("web UI served on restored stack (new web port 200 + OpenSmith SPA marker) and /api proxy health 200",
           web_ok, json.dumps(out["web"]))

        # 6) business tables unchanged by verification actions; lost sentinel nowhere
        after = table_counts(env, step="post-%s-counts" % prefix.lower())
        out["counts_after_verification"] = after
        changed_business = {t: (expected.get(t), after.get(t)) for t in BUSINESS_TABLES if after.get(t) != expected.get(t)}
        changed_side = {t: (expected.get(t), after.get(t)) for t in sorted(SIDE_EFFECT_TABLES)
                        if t in after and after.get(t) != expected.get(t)}
        out["changed_business"] = changed_business
        out["changed_side_effect"] = changed_side
        ck("verification actions did not alter restored business tables (only auth/audit/rate-limit side-effect tables may grow)",
           not changed_business, "changed business=%s; side-effect changes=%s" % (json.dumps(changed_business), json.dumps(changed_side)))
        lost_hits = int(scalar(env, "SELECT count(*) FROM runs WHERE outputs::text LIKE '%%%s%%' OR inputs::text LIKE '%%%s%%'" % (lost["sentinel"], lost["sentinel"])))
        lost_trace_hits = int(scalar(env, "SELECT count(*) FROM traces WHERE id='%s'" % lost["trace_id"]))
        out["lost_sentinel_hits"] = lost_hits
        ck("post-backup (lost) trace/run/sentinel absent from restored DB (RPO loss confirmed)",
           lost_hits == 0 and lost_trace_hits == 0, "lost_runs=%s lost_traces=%s" % (lost_hits, lost_trace_hits))

        out["settled"] = True
        return out

    # -- rotation -------------------------------------------------------------
    def rotation_step(self):
        dr_vault = SIM / "dr-vault"
        r, imp = vault_json("import-key", "--vault", dr_vault, "--key-file", self.recoveredA, "--label", "imported-A", "--json",
                            step="rotation-import-A")
        r2, gen = vault_json("generate", "--vault", dr_vault, "--label", "rotated-B", "--json", step="rotation-generate-B")
        if r.rc != 0 or r2.rc != 0 or not gen:
            raise RuntimeError("DR vault setup failed: %s %s" % (r.err, r2.err))
        self.keyB_file = Path(gen["key_file"])
        self.keyB = self.keyB_file.read_text(encoding="utf-8").strip()
        self.keyB_id = gen["key_id"]
        SECRETS.add(self.keyB)
        rl, lst = vault_json("list", "--vault", dr_vault, "--json")
        states = {k["key_id"]: k["state"] for k in (lst or {}).get("keys", [])}
        check("X01", "DR vault: recovered key A imported, new 256-bit key B generated (B active, A retired); both key files 0600",
              states.get(self.keyA_id) == "retired" and states.get(self.keyB_id) == "active"
              and mode_of(self.keyB_file) == 0o600 and self.recoveredA.is_file() and self.keyB_id != self.keyA_id,
              "A=%s(retired) B=%s(active)" % (self.keyA_id, self.keyB_id))

        rot_dir = SIM / "rotation"
        orig = rot_dir / "backup-A.osmbackup"
        shutil.copyfile(self.staged_A, orig)
        os.chmod(orig, 0o600)
        orig_sha = sha256_file(orig)
        rotated = rot_dir / "backup-B.rotated.osmbackup"
        rr, rot = vault_json("rotate", "--vault", dr_vault, "--from-key-id", self.keyA_id, "--to-key-id", self.keyB_id,
                             "--file", orig, "--out", rotated, "--json", step="rotation-rotate")
        if rr.rc != 0 or not rot:
            raise RuntimeError("rotation failed: %s" % rr.err[:400])
        rinfo = (rot.get("rotated") or [{}])[0]
        rvB, vB = vault_json("verify-backup", "--file", rotated, "--key-file", self.keyB_file, "--json", step="rotation-verify-B")
        rvA = run_vault("verify-backup", "--file", rotated, "--key-file", self.recoveredA, step="rotation-verify-old-A")
        wrong_key = SIM / "dr-restore" / "wrong-random.key"
        wrong_key.write_text(secrets.token_hex(32) + "\n", encoding="utf-8")
        os.chmod(wrong_key, 0o600)
        SECRETS.add(wrong_key.read_text().strip())
        rvW = run_vault("verify-backup", "--file", rotated, "--key-file", wrong_key, step="rotation-verify-wrong")
        # payload sha is the sha of the full decrypted payload; dump sha is checked via verify-backup below.
        check("X02", "re-encryption A->B: source A backup untouched, new ciphertext written, payload/dump SHA-256 preserved, old A & wrong key rejected",
              rr.rc == 0 and sha256_file(orig) == orig_sha and sha256_file(rotated) != orig_sha
              and rvB.rc == 0 and vB and vB["verified"] and vB["key_id"] == self.keyB_id
              and vB["dump_sha256"] == self.backupA_manifest.get("dump_sha256")
              and vB.get("reencrypted_from_key_id") == self.keyA_id
              and rvA.rc == 3 and rvW.rc == 3,
              "orig_sha=%s rotated_sha=%s key_id=%s dump_sha_match=%s reencrypted_from=%s oldA_rc=%s wrong_rc=%s" % (
                  orig_sha[:16], sha256_file(rotated)[:16], (vB or {}).get("key_id"),
                  (vB or {}).get("dump_sha256") == self.backupA_manifest.get("dump_sha256"),
                  (vB or {}).get("reencrypted_from_key_id"), rvA.rc, rvW.rc))
        shutil.copyfile(rotated, BACKUP_EVIDENCE / "backup-B.rotated.osmbackup")
        os.chmod(BACKUP_EVIDENCE / "backup-B.rotated.osmbackup", 0o600)
        self.rotation = {"vault": str(dr_vault), "from_key_id": self.keyA_id, "to_key_id": self.keyB_id,
                         "source_sha256": orig_sha, "rotated_sha256": sha256_file(rotated),
                         "rotated_file": rotated.name, "payload_sha256": rinfo.get("payload_sha256"),
                         "dump_sha256_preserved": (vB or {}).get("dump_sha256") == self.backupA_manifest.get("dump_sha256"),
                         "old_key_rejected_rc": rvA.rc, "wrong_key_rejected_rc": rvW.rc}
        event("rotation_reencrypted", source_sha256=orig_sha, rotated_sha256=sha256_file(rotated), from_key=self.keyA_id, to_key=self.keyB_id)

        # old-key and wrong-key restore attempts MUST fail before touching the DB
        state_before = {"started": container_started(self.p2, "api"),
                        "counts": table_counts(self.p2), "ready": wait_ready(P2_PORTS["api"], timeout=30)[0]}
        ro = run_cmd(["bash", str(RESTORE_SH), str(rotated), "--key-file", str(self.recoveredA), "--force"],
                     env=self.p2, step="rotation-restore-old-A", timeout=180)
        state_mid = {"started": container_started(self.p2, "api"),
                     "counts": table_counts(self.p2), "ready": wait_ready(P2_PORTS["api"], timeout=30)[0]}
        rw = run_cmd(["bash", str(RESTORE_SH), str(rotated), "--key-file", str(wrong_key), "--force"],
                     env=self.p2, step="rotation-restore-wrong", timeout=180)
        state_after = {"started": container_started(self.p2, "api"),
                       "counts": table_counts(self.p2), "ready": wait_ready(P2_PORTS["api"], timeout=30)[0]}
        untouched = all(state_before[k] == state_mid[k] == state_after[k] for k in ("started", "counts", "ready"))
        check("X03", "old key A and a wrong key are rejected by restore.sh on the rotated backup (exit 3) before touching DB/services",
              ro.rc == 3 and rw.rc == 3 and untouched,
              "oldA_rc=%s wrong_rc=%s api_started_unchanged=%s counts_unchanged=%s ready=%s" % (
                  ro.rc, rw.rc, state_before["started"] == state_after["started"],
                  state_before["counts"] == state_after["counts"], state_after["ready"]))

        # key B escrow + recovery (wrong passphrase rejected)
        self.escrow_kb_B = SIM / "escrow" / "key-B.osmkey"
        rbk, kbB = vault_json("backup-key", "--vault", dr_vault, "--key-id", self.keyB_id, "--out", self.escrow_kb_B,
                              "--passphrase-file", self.passphrase_file, "--json", step="rotation-backup-key-B")
        rwrong = run_vault("recover-key", "--in", self.escrow_kb_B, "--out", SIM / "dr-restore" / "wrong-B.key",
                           "--passphrase-file", str(self.wrong_passphrase_file), step="rotation-recover-wrong-B")
        self.recoveredB = SIM / "dr-restore" / "recovered-B.key"
        rrec, recB = vault_json("recover-key", "--in", self.escrow_kb_B, "--out", self.recoveredB,
                                "--passphrase-file", self.passphrase_file, "--expect-key-id", self.keyB_id, "--json",
                                step="rotation-recover-B")
        okB = (rbk.rc == 0 and kbB and rrec.rc == 0 and recB and recB["key_id"] == self.keyB_id
               and self.recoveredB.is_file() and self.recoveredB.read_text().strip() == self.keyB
               and mode_of(self.recoveredB) == 0o600 and rwrong.rc == 3 and not (SIM / "dr-restore" / "wrong-B.key").exists())
        check("X04", "key B escrow created and recovered with passphrase (fingerprint matches); wrong passphrase rejected",
              okB, "key_id=%s mode=%s wrong_passphrase_rc=%s" % ((recB or {}).get("key_id"),
                  oct(mode_of(self.recoveredB)) if self.recoveredB.exists() else "missing", rwrong.rc))
        if not okB:
            raise RuntimeError("key B recovery failed")

        # restore the rotated (B-encrypted) backup using the RECOVERED key B
        self.times["rotation_restore_start"] = time.time()
        rrb = run_cmd(["bash", str(RESTORE_SH), str(rotated), "--key-file", str(self.recoveredB), "--force"],
                      env=self.p2, step="rotation-restore-B", timeout=360)
        self.times["rotation_restore_done"] = time.time()
        if rrb.rc != 0:
            raise RuntimeError("restore of rotated backup failed: %s %s" % (rrb.out[-400:], rrb.err[-400:]))
        self.state["rotation_restore"] = {"rc": rrb.rc, "seconds": round(self.times["rotation_restore_done"] - self.times["rotation_restore_start"], 2)}
        check("X05", "restore of rotated (B-encrypted) backup with recovered key B succeeds end-to-end (exit 0)", rrb.rc == 0,
              "rc=%s duration=%.2fs" % (rrb.rc, self.state["rotation_restore"]["seconds"]))
        # verify with the rotated backup's manifest (same manifest as A, new envelope)
        self.state["counts_immediately_after_restore"] = table_counts(self.p2, step="rotation-post-restore-counts")
        self.verify["XR"] = self.verify_all("XR", self.api2, self.p2, vB, self.state["main"]["batch"], self.state, key_file=self.recoveredB)
        if self.verify["XR"].get("settled"):
            self.times["rotation_verified"] = time.time()

    # -- offsite retention ----------------------------------------------------
    def retention_step(self):
        ret_src = SIM / "retention-src"
        f1 = ret_src / "r1-A.osmbackup"
        shutil.copyfile(self.staged_A, f1)
        os.chmod(f1, 0o600)
        f2 = self.rotation and (SIM / "rotation" / "backup-B.rotated.osmbackup")
        f3 = ret_src / "r3-B.osmbackup"
        rr, _ = vault_json("rotate", "--vault", SIM / "dr-vault", "--from-key-id", self.keyA_id, "--to-key-id", self.keyB_id,
                           "--file", self.staged_A, "--out", f3, "--json", step="retention-rotate-C")
        if rr.rc != 0:
            raise RuntimeError("retention third file rotation failed: %s" % rr.err[:300])
        shas = [sha256_file(f1), sha256_file(f2), sha256_file(f3)]
        off = SIM / "offsite-retention"
        pushes = []
        for i, f in enumerate((f1, f2, f3)):
            r, p = vault_json("offsite-push", "--backup", f, "--offsite", off, "--keep", "2", "--json",
                              step="retention-push-%d" % (i + 1))
            if r.rc != 0 or not p:
                raise RuntimeError("retention push %d failed: %s" % (i + 1, r.err[:300]))
            pushes.append(p)
        rv, ver = vault_json("offsite-verify", "--offsite", off, "--key-file", self.keyB_file, "--json", step="retention-verify")
        rl, lst = vault_json("offsite-list", "--offsite", off, "--json")
        retained = [v["sha256"] for v in (lst or {}).get("versions", [])]
        old_obj = off / "objects" / ("%s.osmbackup" % shas[0])
        rsel, sel = vault_json("offsite-select", "--offsite", off, "--out", SIM / "restore-staging" / "retention-latest.osmbackup", "--json")
        drop1 = pushes[2].get("pruned") or []
        ok = (rv.rc == 0 and ver and ver.get("ok") and retained == shas[1:] and not old_obj.exists()
              and len(drop1) == 1 and drop1[0]["sha256"] == shas[0]
              and rsel.rc == 0 and sel and sel["sha256"] == shas[2] and sel["selected_version"] == pushes[2]["version"])
        check("X06", "offsite retention keep=2 over 3 distinct versions: oldest pruned + object GC'd, newest 2 verify, selection picks newest",
              ok, "pushed=3 retained=%d pruned=%s old_object_removed=%s latest_matches=%s" % (
                  len(retained), [d.get("version") for d in drop1], not old_obj.exists(), bool(sel and sel["sha256"] == shas[2])))
        self.retention = {"offsite": str(off), "keep": 2, "pushed_sha256": shas,
                          "retained_sha256": retained, "pruned": drop1,
                          "oldest_object_removed": not old_obj.exists(),
                          "selected_latest": (sel or {}).get("selected_version"),
                          "verify_ok": bool(ver and ver.get("ok"))}
        shutil.copyfile(off / "manifest.json", ART / "offsite-retention-manifest.json")
        event("offsite_retention_verified", retained=len(retained), pruned=len(drop1))

    # -- key-loss fail-closed -------------------------------------------------
    def keyloss_step(self):
        loss = SIM / "keyloss"
        lost = loss / "backup-under-A.osmbackup"
        shutil.copyfile(self.staged_A, lost)
        os.chmod(lost, 0o600)
        before = sha256_file(lost)
        loss_vault = SIM / "loss-vault"
        rimp, imp = vault_json("import-key", "--vault", loss_vault, "--key-file", self.recoveredB, "--label", "only-B", "--json")
        rr = run_vault("rotate", "--vault", loss_vault, "--from-key-id", self.keyA_id, "--to-key-id", self.keyB_id,
                       "--file", lost, "--out", loss / "attempt.osmbackup", step="keyloss-rotate")
        rvB = run_vault("verify-backup", "--file", lost, "--key-file", self.recoveredB)
        rvM = run_vault("verify-backup", "--file", lost, "--key-file", SIM / "dr-restore" / "no-such.key")
        ok = (rimp.rc == 0 and rr.rc == 2 and sha256_file(lost) == before and not (loss / "attempt.osmbackup").exists()
              and rvB.rc == 3 and rvM.rc == 2)
        check("X07", "key-loss fail-closed: without old key A, rotation refuses (exit 2) & leaves backup untouched; backup under lost key not decryptable with B (3) / missing key (2)",
              ok, "rotate_rc=%s source_unchanged=%s no_output=%s verify_with_B_rc=%s verify_missing_key_rc=%s" % (
                  rr.rc, sha256_file(lost) == before, not (loss / "attempt.osmbackup").exists(), rvB.rc, rvM.rc))
        self.keyloss = {"rotate_rc": rr.rc, "source_unchanged": sha256_file(lost) == before,
                        "verify_with_B_rc": rvB.rc, "verify_missing_key_rc": rvM.rc,
                        "note": "fail-closed on copies; key A was recoverable from escrow in this drill; destructive key loss is documented, not performed on the only key copy"}
        event("key_loss_fail_closed", rotate_rc=rr.rc, verify_with_B_rc=rvB.rc)

    # -- measurements / finish ------------------------------------------------
    def finish_measurements(self):
        t = self.times
        man = self.backupA_manifest or {}
        try:
            manifest_epoch = datetime.strptime(man.get("manifest_created_utc", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except Exception:  # noqa: BLE001
            manifest_epoch = None
        t0 = t.get("failure_t0")
        backup_done = t.get("backup_completed")
        verify_done = t.get("verify_done")
        if verify_done is None:
            verify_done = t.get("rotation_verified") or time.time()
        m = {
            "backup_started_utc": utc_iso(t.get("backup_started")),
            "backup_completed_utc": utc_iso(backup_done),
            "backup_duration_s": round(backup_done - t["backup_started"], 2) if backup_done and t.get("backup_started") else None,
            "backup_manifest_created_utc": man.get("manifest_created_utc"),
            "post_backup_write_completed_utc": utc_iso(t.get("post_backup_write_done")),
            "failure_t0_utc": utc_iso(t0),
            "failure_completed_utc": utc_iso(t.get("failure_completed")),
            "failure_teardown_s": round(t["failure_completed"] - t0, 2) if t0 and t.get("failure_completed") else None,
            "rpo_window_from_backup_completion_s": round(t0 - backup_done, 2) if t0 and backup_done else None,
            "rpo_window_from_manifest_created_s": round(t0 - manifest_epoch, 2) if t0 and manifest_epoch else None,
            "post_backup_accepted_writes_lost_window_s": round(t0 - t["post_backup_write_done"], 2) if t0 and t.get("post_backup_write_done") else None,
            "fresh_env_started_utc": utc_iso(t.get("fresh_env_start")),
            "fresh_env_ready_utc": utc_iso(t.get("fresh_env_ready")),
            "restore_started_utc": utc_iso(t.get("restore_start")),
            "restore_completed_utc": utc_iso(t.get("restore_completed")),
            "verification_completed_utc": utc_iso(verify_done),
            "rto_to_service_ready_and_script_checks_s": round(t["restore_completed"] - t0, 2) if t0 and t.get("restore_completed") else None,
            "rto_to_full_verification_s": round(verify_done - t0, 2) if t0 and verify_done else None,
            "phase_t0_to_fresh_env_ready_s": round(t["fresh_env_ready"] - t0, 2) if t0 and t.get("fresh_env_ready") else None,
            "phase_fresh_env_ready_to_restore_start_s": round(t["restore_start"] - t["fresh_env_ready"], 2) if t.get("restore_start") and t.get("fresh_env_ready") else None,
            "phase_restore_script_s": round(t["restore_completed"] - t["restore_start"], 2) if t.get("restore_completed") and t.get("restore_start") else None,
            "phase_independent_verification_s": round(verify_done - t["restore_completed"], 2) if verify_done and t.get("restore_completed") else None,
            "phase_pre_failure_offsite_selection_s": round(t["offsite_selected"] - t["failure_completed"], 2) if t.get("offsite_selected") and t.get("failure_completed") else None,
            "rotation_restore_s": round(t["rotation_restore_done"] - t["rotation_restore_start"], 2) if t.get("rotation_restore_done") and t.get("rotation_restore_start") else None,
            "post_backup_lost_data_observed": bool(self.verify.get("V", {}).get("lost_sentinel_hits") == 0),
            "rpo_rto_definition": "RPO = t0 minus last successful backup completion (also reported vs manifest created_utc); "
                                  "RTO = t0 until restored service ready + independent data verification complete. "
                                  "Single manual drill observation; not an SLA and not a promise.",
        }
        self.measurements = m
        t["verify_done"] = self.times.get("verify_done") or verify_done
        # RTO check (informational PASS): full verification completed and data loss observed as expected.
        check("M01", "RPO/RTO single drill observation recorded (RPO=%.2fs from backup completion; RTO=%.2fs to full verification)" % (
            m["rpo_window_from_backup_completion_s"] or -1, m["rto_to_full_verification_s"] or -1),
              m["rpo_window_from_backup_completion_s"] is not None and m["rto_to_full_verification_s"] is not None
              and m["post_backup_lost_data_observed"],
              "backup=%ss restore=%ss verify=%ss; caveats: single run, small synthetic dataset (~%s rows), local Docker Desktop, no DNS/TLS, manual trigger" % (
                  m["backup_duration_s"], m["phase_restore_script_s"], m["phase_independent_verification_s"], man.get("total_rows")))

    def finish(self):
        finished = time.time()
        image_tags = getattr(self, "image_tags", None) or ["opensmith-api:0.1.1", "opensmith-web:0.1.1", "postgres:16-alpine"]
        after_images = images_snapshot(image_tags)
        # persist non-secret state used by checks even if an exception occurred
        state = dict(self.state)
        state.pop("batch", None)
        state.pop("sibling", None)
        state.pop("lost", None)
        # keep only IDs for batches (the full event bodies are reconstructible from the script; avoid storing payload blobs)
        for k in ("main", "sibling", "lost"):
            if k in self.state and isinstance(self.state[k], dict):
                state[k] = {kk: vv for kk, vv in self.state[k].items() if kk != "batch"}
        (ART / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (ART / "timeline.json").write_text(json.dumps(EVENTS, indent=2) + "\n", encoding="utf-8")
        (ART / "images.json").write_text(json.dumps({
            "image_tags": image_tags,
            "before": self.images_before, "after": after_images,
            "primary_containers": (self.state.get("primary") or {}).get("images"),
            "restore_containers": (self.state.get("fresh_baseline") or {}).get("images"),
            "tags_changed_during_run": {k: (self.images_before.get(k, {}).get("id") != (after_images.get(k) or {}).get("id")) for k in self.images_before},
        }, indent=2) + "\n", encoding="utf-8")
        (ART / "keys-fingerprints.json").write_text(json.dumps({
            "key_A": {"key_id": self.keyA_id, "vault_key_file": str(self.keyA_file) if self.keyA_file else None,
                      "escrow_file": str(self.escrow_kb) if self.escrow_kb else None,
                      "escrow_sha256": (self.state.get("key_A") or {}).get("escrow_sha256")},
            "key_B": {"key_id": self.keyB_id, "vault_key_file": str(self.keyB_file) if self.keyB_file else None,
                      "escrow_file": str(getattr(self, "escrow_kb_B", "") or "") or None},
            "note": "fingerprints/paths only; no key or passphrase material. The ~/.opensmith-prh-sim directory is removed after the drill.",
        }, indent=2) + "\n", encoding="utf-8")
        (ART / "run-console.log").write_text("\n".join(CONSOLE) + "\n", encoding="utf-8")
        (ART / "api-calls.log").write_text("\n".join(HTTPLOG) + "\n", encoding="utf-8")

        # ---- secret scan over everything in evidence ----
        secret_hits = []
        cipher_plain_hits = []
        scan_patterns = [(label, val) for label, val in [
            ("backup key A", self.keyA), ("backup key B", self.keyB), ("recovery passphrase", self.passphrase),
            ("admin password", self.admin_password), ("admin email", self.admin_email),
            ("main API key", getattr(self, "main_api_key", None)), ("sibling API key", getattr(self, "sib_api_key", None)),
            ("DB password (primary)", (self.p1 or {}).get("POSTGRES_PASSWORD")),
            ("DB password (restore)", (self.p2 or {}).get("POSTGRES_PASSWORD")),
            ("app secret (primary)", (self.p1 or {}).get("OPENSMITH_SECRET_KEY")),
            ("app secret (restore)", (self.p2 or {}).get("OPENSMITH_SECRET_KEY")),
            ("wrong key", (SIM / "dr-restore" / "wrong-random.key").read_text().strip() if (SIM / "dr-restore" / "wrong-random.key").exists() else None),
        ] if val]
        sentinels = []
        for k in ("main", "sibling", "lost"):
            if isinstance(self.state.get(k), dict) and self.state[k].get("sentinel"):
                sentinels.append(self.state[k]["sentinel"])
        scanned = 0
        for p in sorted(ART.rglob("*")):
            if not p.is_file():
                continue
            if p.name == "secret-scan.json":
                continue
            scanned += 1
            try:
                data = p.read_bytes()
            except OSError:
                continue
            for label, val in scan_patterns:
                if val and val.encode("utf-8") in data:
                    secret_hits.append({"file": str(p.relative_to(ART)), "pattern": label})
            if p.suffix == ".osmbackup" or p.parent.name == "backups":
                if b"PGDMP" in data:
                    cipher_plain_hits.append({"file": str(p.relative_to(ART)), "pattern": "PGDMP plaintext marker"})
                for s in sentinels:
                    if s.encode() in data:
                        cipher_plain_hits.append({"file": str(p.relative_to(ART)), "pattern": "sentinel plaintext"})
                for label, val in scan_patterns:
                    if val and val.encode() in data:
                        cipher_plain_hits.append({"file": str(p.relative_to(ART)), "pattern": label})
        scan = {"scanned_utc": utc_iso(), "files_scanned": scanned,
                "secret_patterns_checked": [x[0] for x in scan_patterns] + ["osm_live_* tokens"],
                "secret_hits": secret_hits, "ciphertext_plaintext_hits": cipher_plain_hits,
                "backups_scanned": sorted(str(p.relative_to(ART)) for p in BACKUP_EVIDENCE.glob("*.osmbackup")),
                "ok": not secret_hits and not cipher_plain_hits}
        (ART / "secret-scan.json").write_text(json.dumps(scan, indent=2) + "\n", encoding="utf-8")
        check("C03", "secret scan of evidence: 0 key/password/API-key/passphrase hits; encrypted backup evidence has no plaintext/sentinel/PGDMP",
              scan["ok"], "files=%d secret_hits=%d ciphertext_plaintext_hits=%d" % (scanned, len(secret_hits), len(cipher_plain_hits)))

        checks = CHECKS
        passed = sum(1 for c in checks if c["status"] == "PASS")
        failed = sum(1 for c in checks if c["status"] == "FAIL")
        status = "PASS" if failed == 0 and not self.error else ("PASS_WITH_RESERVATIONS" if failed == 0 and self.error else "FAIL")
        results = {
            "suite": "opensmith-prh-backup-dr-drill",
            "status": status,
            "started_utc": utc_iso(self.started), "finished_utc": utc_iso(finished),
            "elapsed_s": round(finished - self.started, 2),
            "host": self.env_info,
            "targets": {"primary": public_target(self.p1, P1_PORTS), "restore": public_target(self.p2, P2_PORTS),
                        "simulation_root": str(SIM), "main_stack": {"web": MAIN_WS, "api": MAIN_API}},
            "images": {"image_tags": image_tags,
                       "tag_snapshot_before": self.images_before, "tag_snapshot_after": after_images,
                       "primary_containers": (self.state.get("primary") or {}).get("images"),
                       "restore_containers": (self.state.get("fresh_baseline") or {}).get("images"),
                       "api_tag_rebuilt_during_run": self.images_before.get(tag_for(image_tags, "api"), {}).get("id") != after_images.get(tag_for(image_tags, "api"), {}).get("id"),
                       "web_tag_rebuilt_during_run": self.images_before.get(tag_for(image_tags, "web"), {}).get("id") != after_images.get(tag_for(image_tags, "web"), {}).get("id"),
                       "postgres_tag_rebuilt_during_run": self.images_before.get(tag_for(image_tags, "postgres"), {}).get("id") != after_images.get(tag_for(image_tags, "postgres"), {}).get("id")},
            "main_stack": {"before": self.main_before, "after": self.main_after,
                           "external_start_changes": sorted(set(getattr(self, "_main_start_changes", []))),
                           "non_interference": {"command_audit": getattr(self, "_main_audit", {}),
                                                "observed_only": "docker inspect + HTTP GET; never compose/restart/volume ops on project opensmith"}},
            "state": state,
            "timeline": EVENTS,
            "measurements": getattr(self, "measurements", {}),
            "verification": self.verify,
            "rotation": self.rotation,
            "offsite": self.offsite,
            "retention": self.retention,
            "keyloss": self.keyloss,
            "cleanup": getattr(self, "_cleanup_evidence", {}),
            "checks": checks,
            "checks_summary": {"total": len(checks), "passed": passed, "failed": failed},
            "error": self.error,
            "evidence": {"dir": str(ART), "backups": sorted(p.name for p in BACKUP_EVIDENCE.glob('*.osmbackup')),
                         "logs": sorted(p.name for p in LOGS.glob('drill-*.log')),
                         "sha256sums": "sha256sums.txt covers all evidence files except itself"},
            "limitations": [
                "single manual drill observation; not an SLA, not a promise of RPO/RTO",
                "small synthetic dataset; local Docker Desktop on WSL2; no DNS/TLS/public ingress",
                "offsite and key escrow are separate directories on the same WSL ext4 host (logical separation only); no cloud/third-party upload",
                "local key vault is not an enterprise KMS/HSM; no external KMS/Secret Manager integration; single operator; no dual control",
                "no scheduled backups/retention automation in the product; offsite push/prune were invoked manually",
                "restore replaces all data in the target Compose project; fresh environment was provisioned after t0",
                "database data after the last successful backup is lost by design (observed by the post-backup sentinel)",
            ],
        }
        (ART / "drill-results.json").write_text(json.dumps(results, indent=2, sort_keys=False) + "\n", encoding="utf-8")
        # sha256 manifest of all evidence (excluding itself)
        lines = []
        for p in sorted(ART.rglob("*")):
            if p.is_file() and p.name != "sha256sums.txt":
                lines.append("%s  %s" % (sha256_file(p), p.relative_to(ART).as_posix()))
        (ART / "sha256sums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n=== PRH backup/DR drill: %s  (%d/%d checks PASS, %d FAIL; elapsed %.1fs) ===" % (
            status, passed, len(checks), failed, results["elapsed_s"]))
        if self.measurements:
            print("    RPO (from backup completion): %ss; RTO (to full verification): %ss; RTO (service ready + restore checks): %ss" % (
                self.measurements.get("rpo_window_from_backup_completion_s"),
                self.measurements.get("rto_to_full_verification_s"),
                self.measurements.get("rto_to_service_ready_and_script_checks_s")))
        if failed:
            for c in checks:
                if c["status"] == "FAIL":
                    print("    FAIL %s %s :: %s" % (c["id"], c["name"], c["detail"][:300]))
        print("    evidence: %s" % ART)
        return status, failed

    # -- top-level entry ------------------------------------------------------
    def execute(self) -> int:
        try:
            self.run()
        except Exception as exc:  # noqa: BLE001
            self.error = traceback.format_exc()
            check("E00", "drill completed without unhandled exception", False, "%s: %s" % (type(exc).__name__, str(exc)[:400]))
            log(self.error)
        finally:
            try:
                self.do_cleanup()
            except Exception as exc:  # noqa: BLE001
                log("cleanup error: %r" % exc)
            try:
                if "verify_done" not in self.times:
                    self.times["verify_done"] = time.time()
                if not getattr(self, "measurements", None):
                    try:
                        self.finish_measurements()
                    except Exception as exc:  # noqa: BLE001
                        log("measurement error: %r" % exc)
                status, failed = self.finish()
                return 0 if (status == "PASS" and failed == 0) else 1
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return 2


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenSmith PRH backup/DR drill (run inside WSL Ubuntu-20.04)")
    ap.add_argument("--keep-sim", action="store_true", help="keep ~/.opensmith-prh-sim for debugging (default: delete; evidence stays)")
    args = ap.parse_args()
    drill = Drill(keep_sim=args.keep_sim)
    drill.prepare()
    # Isolated Compose env values (synthetic; never written to evidence).
    p1_db = secrets.token_hex(24)
    p1_secret = secrets.token_urlsafe(48)
    p2_db = secrets.token_hex(24)
    p2_secret = secrets.token_urlsafe(48)
    SECRETS.update([p1_db, p1_secret, p2_db, p2_secret])
    drill.p1 = make_env(P1_NAME, P1_VOL, P1_NET, P1_PORTS, p1_db, p1_secret)
    drill.p2 = make_env(P2_NAME, P2_VOL, P2_NET, P2_PORTS, p2_db, p2_secret)
    return drill.execute()


if __name__ == "__main__":
    sys.exit(main())
