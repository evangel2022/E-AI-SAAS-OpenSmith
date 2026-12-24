"""OpenSmith v0.1.1 encrypted backup/restore validation (Windows PowerShell + WSL bash).

Runs against the isolated Compose project `opensmith-v011-ops` only:
  web 127.0.0.1:28080 / api 127.0.0.1:28000 / postgres 127.0.0.1:55434
  volume opensmith_v011_ops_pg / network opensmith_v011_ops_net
The main stack (18080/18000/55433, volume opensmith_pgdata) is only *observed*
before and after to prove it was not touched.

Coverage (all against real PostgreSQL data created through the API):
  * key generation (PS + bash): no key printed, refusals, POSIX 0600 on native Linux fs
  * encrypted backup (PS, bash) -> default; ciphertext exposes no PGDMP / payload / project name
  * plaintext opt-out backup (PS, bash) -> .PLAINTEXT.dump, warning; restore requires explicit flag
  * wrong key -> non-zero (3), tamper (ciphertext / header / truncation) -> non-zero (4),
    services not stopped and data unchanged
  * mutation (project data deleted + an extra project ingested) -> restore from encrypted
    backup -> row counts match manifest, /ready ok, data restored, extra project gone,
    restored API key still authenticates (idempotent batch replay)
  * legacy plaintext restore (explicit flag) and cross-tool restore (PS<->WSL)
  * default `.tmp/backup-key` resolution for both tools
  * real v0.1.0 plaintext dump (artifacts/qa/backups/...) restored via legacy path:
    extra 0002 tables dropped, API upgrades 0001 -> 0002, /ready ok

Outputs (ignored by git):
  artifacts/v0.1.1/backup/results.json, state.json, logs/*.log, backups/<platform>/*

Usage:
  tests/qa/.venv/Scripts/python.exe tests/v011/backup/run_backup_validation.py [--platform all|windows|wsl]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import traceback
import uuid
from pathlib import Path

from harness import (
    ADMIN_PATH, API, ARTIFACTS, BACKUPS, ISO, KEYS, LOGS, MAIN_API, MAIN_WEB, PROJECT, QA_CREDS,
    ROOT, STABLE_TABLES, V010_DUMP, WSL_DISTRO, WSL_ROOT, Api, CmdResult, ADMIN_PATH as _ADMIN,
    admin_login, bearer_post, build_batch, compose, container_started, ensure_dirs, http_status,
    image_info, iso_ts, load_or_create_admin, psql, read_json, redact, register_secret, run_cmd,
    stable_counts, table_counts, utcnow, wait_for, wait_ready, wsl, wsl_path_to_windows, write_json,
)

RESULTS_PATH = ARTIFACTS / "results.json"
TMP = ROOT / ".tmp"
PS_KEY_DIR = KEYS  # .tmp/v011-backup-keys (Windows-side keys; ignored)
WSL_KEY_DIR = "/home/user/.opensmith-v011-backup-keys"
WSL_SH_KEY = WSL_KEY_DIR + "/sh-key"
PS_KEY = KEYS / "ps-key"
WRONG_KEY = KEYS / "wrong-key"

STABLE_SQL_KEYS = set(STABLE_TABLES)


def sh(cmd: list[str], **kw) -> CmdResult:
    return run_cmd(cmd, **kw)


def ps(script: str, *args: str, log_name: str | None = None, timeout: int = 420, label: str | None = None) -> CmdResult:
    cmd = ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / script), *args]
    return run_cmd(cmd, log_name=log_name, timeout=timeout, label=label or f"pwsh scripts/{script} {' '.join(args)}")


def wsl_script(script: str, *, log_name: str | None = None, timeout: int = 420, label: str | None = None) -> CmdResult:
    return wsl(script, log_name=log_name, timeout=timeout, label=label)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def to_wsl_path(path: str | Path) -> str:
    """Windows repo path -> WSL path (for arguments passed to bash scripts)."""
    p = Path(path).resolve()
    return WSL_ROOT + "/" + str(p.relative_to(ROOT.resolve())).replace("\\", "/")


def list_backups(directory: Path) -> list[Path]:
    return sorted(directory.glob("*")) if directory.exists() else []


class Recorder:
    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.t0 = time.time()

    def add(self, sid: str, title: str, status: str, details=None, duration=None) -> None:
        entry = {
            "id": sid,
            "title": title,
            "status": status,
            "duration_s": duration,
            "details": details or {},
        }
        self.steps.append(entry)
        payload = {"platform": "all", "started_utc": self.started, "finished_utc": None,
                   "git_commit": "N/A (no commits; working tree v0.1.1)", "steps": self.steps}
        write_json(RESULTS_PATH, payload)

    started = utcnow()

    def run(self, sid: str, title: str, fn):
        t = time.time()
        try:
            details = fn() or {}
            self.add(sid, title, "PASS", details, round(time.time() - t, 2))
            print(f"[PASS] {sid}: {title} ({round(time.time() - t, 2)}s)", flush=True)
            return details
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            self.add(sid, title, "FAIL", {"error": str(exc), "traceback": tb[-3000:]}, round(time.time() - t, 2))
            print(f"[FAIL] {sid}: {exc}", flush=True)
            raise

    def finish(self) -> None:
        write_json(RESULTS_PATH, {
            "platform": "all",
            "started_utc": self.started,
            "finished_utc": utcnow(),
            "git_commit": "N/A (no commits; working tree v0.1.1)",
            "steps": self.steps,
        })


class Ctx:
    def __init__(self) -> None:
        self.api: Api | None = None
        self.email = ""
        self.password = ""
        self.project_id = ""
        self.project_slug = ""
        self.project_name = ""
        self.key_id = ""
        self.key_prefix = ""
        self.api_key = ""
        self.thread_id = ""
        self.trace_id = ""
        self.root_run_id = ""
        self.child_run_id = ""
        self.batch_id = ""
        self.batch_body: dict = {}
        self.feedback_id = ""
        self.baseline_stable: dict = {}
        self.baseline_all: dict = {}
        self.intruder_ids: list[str] = []
        self.files: dict[str, str] = {}
        self.key_files: dict[str, str] = {}
        self.key_ids: dict[str, str] = {}
        self.manifest_total_rows: dict[str, int] = {}


C = Ctx()


def check(cond, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def stable_diff(a: dict, b: dict) -> dict:
    keys = sorted(set(a) | set(b))
    return {k: {"expected": a.get(k), "actual": b.get(k)} for k in keys if a.get(k) != b.get(k)}


def guard_main() -> dict:
    """Observe the main stack; returns identity markers that must not change."""
    cid = sh(["docker", "ps", "-q", "--filter", "name=^/opensmith-postgres-1$"]).out.strip()
    started = ""
    if cid:
        started = sh(["docker", "inspect", "--format", "{{.State.StartedAt}}", cid]).out.strip()
    return {
        "web_status": http_status(MAIN_WEB),
        "api_health_status": http_status(MAIN_API + "/health"),
        "postgres_container_id": cid,
        "postgres_started_at": started,
    }


def read_trace(api: Api):
    return api.request("GET", f"/traces/{C.trace_id}", params={"project_id": C.project_id})


def mutate(label: str) -> dict:
    """Delete the backed-up project's data and ingest an extra project (state != backup)."""
    api = C.api
    assert api is not None
    r = api.request("DELETE", f"/projects/{C.project_id}/data", params={"confirm": C.project_slug})
    check(r.status_code in (200, 202), f"delete project data failed: {r.status_code} {r.text[:300]}")

    def gone():
        t = read_trace(api)
        if t.status_code != 404:
            return None
        c = stable_counts()
        # deletion is complete once counts settle (other projects in the DB are untouched)
        return c if c != C.baseline_stable else None

    after_delete = wait_for(gone, timeout=60, desc="project data deleted + processed")

    stamp = iso_ts()
    extra = api.post("/projects", {"name": f"v011-backup-intruder-{label}-{stamp}", "description": "post-backup mutation (must disappear on restore)"})["project"]
    C.intruder_ids.append(extra["id"])
    keyresp = api.post(f"/projects/{extra['id']}/api-keys", {"name": f"intruder-{label}-{stamp}", "scopes": ["ingest"]})
    register_secret(keyresp["key"])
    thread = str(uuid.uuid4())
    body = build_batch(extra["name"], thread, f"intruder-{label}")
    rr = bearer_post(keyresp["key"], "/runs/batch", body)
    check(rr.status_code == 202, f"intruder batch ingest failed: {rr.status_code} {rr.text[:200]}")
    tr = body["events"][0]["run"]["trace_id"]
    trace_id = body["events"][0]["run"]["id"]

    def settled():
        d = api.request("GET", f"/traces/{tr}", params={"project_id": extra["id"]})
        if d.status_code != 200:
            return None
        runs = d.json().get("runs") or []
        return d.json() if len(runs) >= 2 and all(x.get("status") == "succeeded" for x in runs) else None

    wait_for(settled, timeout=90, desc="intruder trace settled")
    after = stable_counts()
    check(after != C.baseline_stable, "mutation did not change stable row counts")
    check(after.get("projects", 0) == C.baseline_stable.get("projects", 0) + 1, "intruder project not counted")
    check(after.get("runs", 0) == after_delete.get("runs", 0) + 2, "intruder runs not counted")
    return {
        "mutation": label,
        "deleted_project_trace_http": 404,
        "stable_counts_after_delete": after_delete,
        "intruder_project_id": extra["id"],
        "intruder_trace_id": tr,
        "stable_counts_after_mutation": after,
        "diff_vs_baseline": stable_diff(C.baseline_stable, after),
    }


def verify_restored(label: str, *, expect_encrypted: bool = True, started_before: str | None = None) -> dict:
    """Post-restore verification through the real API."""
    api = C.api
    assert api is not None
    ready = wait_ready(60)
    r = api.request("GET", "/auth/me")
    relogged = False
    if r.status_code != 200:
        admin_login(api, C.email, C.password)
        relogged = True
        r = api.request("GET", "/auth/me")
    check(r.status_code == 200, f"admin session/login not working after restore: {r.status_code} {r.text[:200]}")

    projects = api.get("/projects").get("items", [])
    project_ids = {p["id"] for p in projects}
    check(C.project_id in project_ids, "restored project missing from /projects")
    leftover = [i for i in C.intruder_ids if i in project_ids]
    check(not leftover, f"post-backup intruder projects survived restore: {leftover}")

    t = read_trace(api)
    check(t.status_code == 200, f"restored trace not readable: {t.status_code} {t.text[:200]}")
    body = t.json()
    runs = {run["id"]: run for run in (body.get("runs") or [])}
    check(C.root_run_id in runs and C.child_run_id in runs, f"restored runs missing: {list(runs)}")
    check(runs[C.child_run_id].get("status") == "succeeded", "child run status not restored as succeeded")
    check(runs[C.child_run_id].get("parent_run_id") == C.root_run_id, "parent linkage not restored")
    check("restored payload marker" in json.dumps(runs[C.child_run_id].get("outputs") or {}), "child run outputs not restored")

    counts = table_counts()
    st = stable_counts(counts)
    diff = stable_diff(C.baseline_stable, st)
    check(not diff, f"stable row counts after restore differ from baseline: {diff}")

    # Restored API key must still authenticate. Replay the original batch (same batch_id):
    # idempotent replay -> 202 replayed=true and no new stable rows.
    rr = bearer_post(C.api_key, "/runs/batch", C.batch_body)
    check(rr.status_code == 202, f"restored API key rejected (batch replay): {rr.status_code} {rr.text[:200]}")
    replayed = rr.json().get("replayed")
    check(replayed is True, f"batch replay not marked replayed: {rr.text[:200]}")
    st2 = stable_counts()
    check(st2 == C.baseline_stable, "idempotent replay changed stable counts")

    started_after = container_started("api")
    restarted = bool(started_before and started_after and started_after != started_before)
    return {
        "label": label,
        "ready_status": ready.get("status"),
        "ready_checks": ready.get("checks"),
        "api_container_restarted": restarted,
        "admin_session_relogin_needed": relogged,
        "restored_project": C.project_id,
        "restored_trace_runs": sorted(runs),
        "restored_feedback_count": st.get("feedback"),
        "stable_counts": st,
        "stable_counts_match_baseline": True,
        "api_key_replay_http": rr.status_code,
        "api_key_replay_replayed": replayed,
        "post_replay_counts_unchanged": True,
    }


# --------------------------------------------------------------------------- #
# step implementations
# --------------------------------------------------------------------------- #
def preflight() -> dict:
    ensure_dirs()
    # fresh output dirs for this run (keys are regenerated below too)
    for d in (BACKUPS, LOGS):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)
    for name in ("state.json", "results.json", "probe-state.json"):
        try:
            (ARTIFACTS / name).unlink()
        except FileNotFoundError:
            pass
    for name in ("ps-key", "wrong-key"):
        try:
            (KEYS / name).unlink()
        except FileNotFoundError:
            pass
    try:
        (ROOT / ".tmp" / "backup-key").unlink()
    except FileNotFoundError:
        pass
    wsl_script("rm -f " + WSL_SH_KEY + " /home/user/.opensmith-v011-backup-keys/wrong-key; echo cleaned", label="wsl: clean old test keys")
    (ROOT / ".tmp" / "backup-key").unlink(missing_ok=True)

    versions = {
        "docker_client": sh(["docker", "version", "--format", "{{.Client.Version}}"]).out.strip(),
        "docker_server": sh(["docker", "version", "--format", "{{.Server.Version}}"]).out.strip(),
        "compose": sh(["docker", "compose", "version"]).out.strip(),
        "pwsh": sh(["pwsh", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"]).out.strip(),
        "node": sh(["node", "--version"]).out.strip(),
        "openssl_wsl": wsl_script("openssl version; bash --version | head -1; python3 --version", label="wsl: versions").out.strip(),
        "os": sh(["pwsh", "-NoProfile", "-Command", "(Get-CimInstance Win32_OperatingSystem).Caption"]).out.strip(),
    }
    images = image_info()
    ready = wait_ready(120)
    main_before = guard_main()
    check(main_before["web_status"] == 200, f"main stack web not reachable before tests: {main_before}")
    check(main_before["api_health_status"] == 200, f"main stack api health not reachable: {main_before}")
    check(main_before["postgres_container_id"] != "", "main postgres container not found")
    C.main_before = main_before
    C.versions = versions
    C.images = images
    return {
        "isolated_project": PROJECT,
        "isolated_endpoints": {"web": "http://127.0.0.1:28080", "api": "http://127.0.0.1:28000", "postgres": "127.0.0.1:55434"},
        "image_info": images,
        "versions": versions,
        "ready": ready,
        "main_stack_before": main_before,
    }


def seed_data() -> dict:
    api = Api()
    C.api = api
    email, password = load_or_create_admin(api)
    admin_login(api, email, password)
    C.email, C.password = email, password
    me = api.get("/auth/me")
    check(me.get("user", {}).get("email") == email, "admin login/session failed")
    stamp = iso_ts()
    project = api.post("/projects", {"name": f"v011-backup-qa-{stamp}", "description": "v0.1.1 encrypted backup/restore validation"})["project"]
    C.project_id = project["id"]
    C.project_slug = project["slug"]
    C.project_name = project["name"]
    keyresp = api.post(f"/projects/{C.project_id}/api-keys", {"name": f"backup-qa-{stamp}", "scopes": ["ingest"]})
    C.api_key = keyresp["key"]
    C.key_id = keyresp["api_key"]["id"]
    C.key_prefix = keyresp["api_key"].get("prefix", "")
    register_secret(C.api_key)
    C.thread_id = str(uuid.uuid4())
    C.batch_body = build_batch(C.project_name, C.thread_id, stamp.lower())
    C.batch_id = C.batch_body["batch_id"]
    C.trace_id = C.batch_body["events"][0]["run"]["trace_id"]
    C.root_run_id = C.batch_body["events"][0]["run"]["id"]
    C.child_run_id = C.batch_body["events"][1]["run"]["id"]
    rr = bearer_post(C.api_key, "/runs/batch", C.batch_body)
    check(rr.status_code == 202, f"batch ingestion failed: {rr.status_code} {rr.text[:300]}")

    def settled():
        t = read_trace(api)
        if t.status_code != 200:
            return None
        runs = t.json().get("runs") or []
        return t.json() if len(runs) >= 2 and all(x.get("status") == "succeeded" for x in runs) else None

    wait_for(settled, timeout=90, desc="backup QA trace settled")

    fb_before = stable_counts().get("feedback", 0)
    fb = api.request("POST", "/feedback", json_body={
        "project_id": C.project_id, "run_id": C.root_run_id, "key": "quality", "score": 0.9,
        "comment": "v0.1.1 encrypted backup/restore validation", "source": "user",
    })
    check(fb.status_code in (200, 201), f"feedback creation failed: {fb.status_code} {fb.text[:300]}")
    C.feedback_id = fb.json().get("feedback", {}).get("id", "")
    wait_for(lambda: stable_counts().get("feedback", 0) == fb_before + 1, timeout=30, desc="feedback row persisted")
    reg = api.post("/projects", {"name": f"v011-backup-sentinel-{stamp}", "description": "unrelated project; must survive restore"})["project"]
    C.sentinel_project_id = reg["id"]
    C.baseline_all = table_counts()
    C.baseline_stable = stable_counts(C.baseline_all)
    state = {
        "created_utc": utcnow(),
        "isolated_project": PROJECT,
        "admin_email": email,
        "project_id": C.project_id,
        "project_name": C.project_name,
        "project_slug": C.project_slug,
        "api_key_id": C.key_id,
        "api_key_prefix": C.key_prefix,
        "thread_id": C.thread_id,
        "trace_id": C.trace_id,
        "root_run_id": C.root_run_id,
        "child_run_id": C.child_run_id,
        "batch_id": C.batch_id,
        "feedback_id": C.feedback_id,
        "sentinel_project_id": C.sentinel_project_id,
        "baseline_stable_counts": C.baseline_stable,
        "baseline_all_table_counts": C.baseline_all,
    }
    write_json(ARTIFACTS / "state.json", state)
    return {
        "project_id": C.project_id,
        "project_name": C.project_name,
        "trace_id": C.trace_id,
        "run_ids": [C.root_run_id, C.child_run_id],
        "batch_id": C.batch_id,
        "feedback_id": C.feedback_id,
        "sentinel_project_id": C.sentinel_project_id,
        "baseline_stable_counts": C.baseline_stable,
        "baseline_all_table_counts": C.baseline_all,
        "note": "admin password, API key and backup keys are kept in ignored .tmp/ and are not written to artifacts",
    }


def keygen_steps() -> dict:
    out = {}
    # --- PS keygen ---
    r = ps("generate-backup-key.ps1", "-OutFile", str(PS_KEY), log_name="keygen-ps.log")
    check(r.rc == 0, f"PS keygen failed: {r.rc} {r.err[:300]}")
    combined = r.out + r.err
    check(not re.search(r"[0-9a-f]{64}", combined), "PS keygen printed the key material")
    ps_key_id = re.search(r"key_id:\s*([0-9a-f]{16})", r.out)
    check(ps_key_id, "PS keygen did not print a key_id")
    node_id = sh(["node", str(ROOT / "scripts" / "backup-crypto.mjs"), "keyid", "--key-file", str(PS_KEY)], log_name="keygen-ps.log").out.strip()
    check(node_id == ps_key_id.group(1), f"PS keygen key_id {ps_key_id.group(1)} != node keyid {node_id}")
    C.key_files["ps"] = str(PS_KEY)
    C.key_ids["ps"] = node_id
    out["ps_keygen"] = {
        "exit": r.rc, "path": ".tmp/v011-backup-keys/ps-key", "key_id": node_id,
        "key_not_in_output": True, "file_bytes": PS_KEY.stat().st_size, "mode": "Windows ACL restricted to current user",
    }

    # --- wrong key (used by negative tests) ---
    r = ps("generate-backup-key.ps1", "-OutFile", str(WRONG_KEY), log_name="keygen-ps.log")
    check(r.rc == 0, "wrong-key generation failed")
    C.key_ids["wrong"] = sh(["node", str(ROOT / "scripts" / "backup-crypto.mjs"), "keyid", "--key-file", str(WRONG_KEY)]).out.strip()
    check(C.key_ids["wrong"] != node_id, "wrong key unexpectedly equals the backup key")

    # --- bash keygen on native Linux filesystem (0600) ---
    r = wsl_script("bash scripts/generate-backup-key.sh --out " + WSL_SH_KEY, log_name="keygen-wsl.log", label="wsl: generate-backup-key.sh (native fs)")
    check(r.rc == 0, f"bash keygen failed: {r.rc} {r.err[:300]}")
    combined = r.out + r.err
    check(not re.search(r"[0-9a-f]{64}", combined), "bash keygen printed the key material")
    sh_id = re.search(r"key_id:\s*([0-9a-f]{16})", r.out)
    check(sh_id, "bash keygen did not print a key_id")
    mode = wsl_script("stat -c '%a' " + WSL_SH_KEY, label="wsl: stat key mode").out.strip()
    check(mode == "600", f"bash keygen mode on native Linux fs is {mode}, expected 600")
    unc = wsl_path_to_windows(WSL_SH_KEY)
    node_id2 = sh(["node", str(ROOT / "scripts" / "backup-crypto.mjs"), "keyid", "--key-file", unc], log_name="keygen-wsl.log").out.strip()
    check(node_id2 == sh_id.group(1), f"bash keygen key_id {sh_id.group(1)} != node keyid {node_id2}")
    C.key_files["sh"] = WSL_SH_KEY
    C.key_files["sh_windows"] = unc
    C.key_ids["sh"] = node_id2
    out["sh_keygen"] = {
        "exit": r.rc, "path": WSL_SH_KEY, "wsl_path": WSL_SH_KEY, "windows_unc_path": unc,
        "key_id": node_id2, "key_not_in_output": True, "mode": mode, "native_linux_fs": True,
    }

    # --- a different key for WSL wrong-key tests (native Linux path, mode 600) ---
    wrong_sh = WSL_KEY_DIR + "/wrong-key"
    r = wsl_script("bash scripts/generate-backup-key.sh --out " + wrong_sh, log_name="keygen-wsl.log", label="wsl: generate wrong-key")
    check(r.rc == 0, f"bash wrong-key generation failed: {r.rc} {r.err[:300]}")
    wrong_sh_unc = wsl_path_to_windows(wrong_sh)
    C.key_ids["wrong_sh"] = sh(["node", str(ROOT / "scripts" / "backup-crypto.mjs"), "keyid", "--key-file", wrong_sh_unc],
                               log_name="keygen-wsl.log").out.strip()
    check(C.key_ids["wrong_sh"] not in ("", node_id2), "bash wrong key id invalid or equals the real key")
    out["sh_wrong_key"] = {"path": wrong_sh, "key_id": C.key_ids["wrong_sh"], "different_from_backup_key": True}

    # --- refusal: inside backups/ and artifacts/; overwrite refusal ---
    r = ps("generate-backup-key.ps1", "-OutFile", "backups/ps-key", log_name="keygen-refusals.log")
    check(r.rc == 2, f"PS keygen did not refuse backups/: rc={r.rc}")
    r = ps("generate-backup-key.ps1", "-OutFile", "artifacts/ps-key", log_name="keygen-refusals.log")
    check(r.rc == 2, f"PS keygen did not refuse artifacts/: rc={r.rc}")
    r = ps("generate-backup-key.ps1", "-OutFile", str(PS_KEY), log_name="keygen-refusals.log")
    check(r.rc == 1, f"PS keygen overwrote an existing key without -Force: rc={r.rc}")
    r = wsl_script("bash scripts/generate-backup-key.sh --out artifacts/sh-key", log_name="keygen-refusals.log", label="wsl: keygen refuse artifacts")
    check(r.rc == 2, f"bash keygen did not refuse artifacts/: rc={r.rc}")
    r = wsl_script("bash scripts/generate-backup-key.sh --out " + WSL_SH_KEY, log_name="keygen-refusals.log", label="wsl: keygen refuse overwrite")
    check(r.rc == 1, f"bash keygen overwrote an existing key without --force: rc={r.rc}")
    out["refusals"] = {
        "ps_inside_backups_exit": 2, "ps_inside_artifacts_exit": 2, "ps_overwrite_exit": 1,
        "sh_inside_artifacts_exit": 2, "sh_overwrite_exit": 1,
    }
    write_json(ARTIFACTS / "key-info.json", {
        "key_ids": C.key_ids,
        "key_files": {"ps": ".tmp/v011-backup-keys/ps-key", "sh": WSL_SH_KEY, "wrong": ".tmp/v011-backup-keys/wrong-key"},
        "note": "paths and non-secret key ids only; key material is never written to artifacts",
    })
    return out


def inspect_ciphertext(path: Path, project_name: str, admin_email: str) -> dict:
    data = path.read_bytes()
    secrets_must_not_appear = {
        "PGDMP_magic": b"PGDMP",
        "payload_magic": b"OPENSMITH-BACKUP-PAYLOAD-V1",
        "project_name": project_name.encode(),
        "admin_email": admin_email.encode(),
        "create_table_sql": b"CREATE TABLE",
        "manifest_format": b"opensmith-backup-manifest",
        "old_kdf_scrypt": b"scrypt",
    }
    found = [name for name, needle in secrets_must_not_appear.items() if needle in data]
    check(not found, f"ciphertext exposes plaintext markers: {found}")
    check(data.startswith(b"OPENSMITH-BACKUP-ENC-V1\n"), "backup does not start with the encrypted-envelope magic")
    second_nl = data.index(b"\n", len(b"OPENSMITH-BACKUP-ENC-V1\n"))
    header = json.loads(data[len(b"OPENSMITH-BACKUP-ENC-V1\n"):second_nl])
    check(header.get("format") == "opensmith-encrypted-backup", "unexpected envelope format")
    check(header.get("cipher") == "aes-256-cbc" and header.get("mac") == "hmac-sha256", "unexpected cipher/MAC")
    check(header.get("kdf") == "pbkdf2-hmac-sha256" and header.get("iterations") == 600000, "unexpected KDF")
    check("key" not in header and "key_id" in header and len(header["key_id"]) == 16, "header key material/key_id unexpected")
    check(header.get("payload_format") == "opensmith-backup-payload-v1", "unexpected payload format")
    return {
        "file": str(path.relative_to(ROOT)),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "header": header,
        "plaintext_markers_found": found,
        "checks": {
            "starts_with_encrypted_magic": True,
            "no_PGDMP": b"PGDMP" not in data,
            "no_payload_magic": b"OPENSMITH-BACKUP-PAYLOAD-V1" not in data,
            "no_project_name": project_name.encode() not in data,
            "no_admin_email": admin_email.encode() not in data,
            "no_CREATE_TABLE": b"CREATE TABLE" not in data,
            "no_plaintext_manifest": b"opensmith-backup-manifest" not in data,
        },
    }


def reject_restore(label: str, file: Path, key_arg: str | None, *, expected_rc: int, must_contain: str,
                   key_is_flag: bool, via: str) -> dict:
    """Run a restore that MUST be rejected, and prove services/DB were not touched."""
    started_before = container_started("api")
    counts_before = stable_counts()
    if via == "ps":
        args = ["-File", str(file), "-Force"]
        if key_is_flag:
            args += ["-KeyFile", key_arg or ""]
        r = ps("restore.ps1", *args, log_name=f"reject-{label}.log")
    else:
        key_opt = " --key-file " + key_arg if key_is_flag and key_arg else ""
        file_wsl = to_wsl_path(file)
        r = wsl_script(f"bash scripts/restore.sh '{file_wsl}' --force{key_opt}", log_name=f"reject-{label}.log", label=f"wsl: restore.sh ({label})")
    combined = r.out + "\n" + r.err
    check(r.rc == expected_rc, f"{label}: expected exit {expected_rc}, got {r.rc}; stderr={r.err[-500:]}")
    check(must_contain.lower() in combined.lower(), f"{label}: expected message containing {must_contain!r}; got: {combined[-500:]}")
    started_after = container_started("api")
    counts_after = stable_counts()
    check(started_before == started_after, f"{label}: API container was restarted on a rejected restore")
    check(counts_after == counts_before, f"{label}: database changed on a rejected restore: {stable_diff(counts_before, counts_after)}")
    ready = wait_ready(30)
    check(ready.get("status") == "ok", f"{label}: isolated stack not ready after rejected restore")
    return {
        "label": label,
        "file": str(file.relative_to(ROOT)) if file.is_relative_to(ROOT) else str(file),
        "exit": r.rc,
        "expected_exit": expected_rc,
        "message_excerpt": (r.err.strip().splitlines()[-1] if r.err.strip() else r.out.strip().splitlines()[-1])[:300],
        "api_container_restarted": False,
        "stable_counts_unchanged": True,
        "api_ready_after": True,
    }


# --------------------------------------------------------------------------- #
# Windows PowerShell flows
# --------------------------------------------------------------------------- #
def win_backup_encrypted() -> dict:
    outdir = BACKUPS / "win"
    r = ps("backup.ps1", "-OutDir", str(outdir), "-KeyFile", str(PS_KEY), log_name="win-backup-encrypted.log", timeout=300)
    check(r.rc == 0, f"PS encrypted backup failed: rc={r.rc}; {r.err[-500:]}")
    files = [p for p in list_backups(outdir) if p.suffix == ".osmbackup"]
    check(len(files) == 1, f"expected 1 .osmbackup, got {[p.name for p in files]}")
    dest = files[0]
    check("Encrypted backup created and verified" in r.out, "backup success line missing")
    check("key_id=" in r.out, "key_id missing from backup output")
    C.files["e_win"] = str(dest)
    info = inspect_ciphertext(dest, C.project_name, C.email)
    check(info["header"]["key_id"] == C.key_ids["ps"], "backup header key_id != ps key id")
    return {**info, "exit": r.rc, "output_excerpt": r.out.strip()[-500:]}


def win_backup_plaintext() -> dict:
    outdir = BACKUPS / "win"
    r = ps("backup.ps1", "-OutDir", str(outdir), "-Plaintext", log_name="win-backup-plaintext.log", timeout=300)
    check(r.rc == 0, f"PS plaintext backup failed: rc={r.rc}; {r.err[-400:]}")
    files = [p for p in list_backups(outdir) if p.is_file() and "PLAINTEXT" in p.name]
    check(len(files) == 1, f"expected one .PLAINTEXT.dump, got {[p.name for p in files]}")
    dest = files[0]
    check(dest.name.endswith(".PLAINTEXT.dump"), f"plaintext backup not clearly labelled: {dest.name}")
    check(dest.read_bytes()[:5] == b"PGDMP", "plaintext backup is not a raw PGDMP dump")
    check("NOT encrypted" in (r.out + r.err), "plaintext backup did not warn that it is unencrypted")
    # The output legitimately contains a 64-hex dump SHA-256; make sure it does
    # not contain the actual backup key material (read from the key files).
    for kf in (PS_KEY, WRONG_KEY, ROOT / ".tmp" / "backup-key"):
        if kf.exists():
            secret = kf.read_text(encoding="utf-8").strip()
            check(secret not in (r.out + r.err), f"plaintext backup output exposed the key from {kf.name}")
    C.files["p_win"] = str(dest)
    return {"file": str(dest.relative_to(ROOT)), "bytes": dest.stat().st_size, "sha256": sha256_file(dest),
            "starts_with_PGDMP": True, "unencrypted_warning": True, "exit": r.rc,
            "warning_excerpt": next((ln for ln in (r.out + "\n" + r.err).splitlines() if "NOT encrypted" in ln), "")[:400]}


def win_restore_encrypted() -> dict:
    m = mutate("win")
    started_before = container_started("api")
    r = ps("restore.ps1", "-File", C.files["e_win"], "-KeyFile", str(PS_KEY), "-Force", log_name="win-restore-encrypted.log", timeout=360)
    check(r.rc == 0, f"PS encrypted restore failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Row-count verification passed" in r.out, "PS restore did not report row-count verification")
    check("Restore complete; API /ready is ok." in r.out, "PS restore did not report /ready ok")
    v = verify_restored("win-encrypted", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, **v}


def win_restore_plaintext_legacy() -> dict:
    m = mutate("win-legacy")
    started_before = container_started("api")
    r = ps("restore.ps1", "-File", C.files["p_win"], "-LegacyPlaintext", "-Force", log_name="win-restore-legacy.log", timeout=360)
    check(r.rc == 0, f"PS legacy plaintext restore failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Restore complete; API /ready is ok." in r.out, "PS legacy restore did not report /ready ok")
    check("LEGACY PLAINTEXT RESTORE" in (r.out + r.err), "legacy restore did not warn about plaintext")
    v = verify_restored("win-plaintext-legacy", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, "warning_present": True, **v}


# --------------------------------------------------------------------------- #
# WSL bash flows
# --------------------------------------------------------------------------- #
def sh_backup_encrypted() -> dict:
    outdir = BACKUPS / "wsl"
    r = wsl_script(f"bash scripts/backup.sh '{to_wsl_path(outdir)}' --key-file {WSL_SH_KEY}", log_name="wsl-backup-encrypted.log", timeout=300, label="wsl: backup.sh encrypted")
    check(r.rc == 0, f"bash encrypted backup failed: rc={r.rc}; {r.err[-500:]}")
    files = [p for p in list_backups(outdir) if p.suffix == ".osmbackup"]
    check(len(files) == 1, f"expected 1 .osmbackup, got {[p.name for p in files]}")
    dest = files[0]
    check("Encrypted backup created and verified" in r.out, "backup success line missing")
    C.files["e_wsl"] = str(dest)
    info = inspect_ciphertext(dest, C.project_name, C.email)
    check(info["header"]["key_id"] == C.key_ids["sh"], "bash backup header key_id != sh key id")
    return {**info, "exit": r.rc, "output_excerpt": r.out.strip()[-500:]}


def sh_backup_plaintext() -> dict:
    outdir = BACKUPS / "wsl"
    r = wsl_script(f"bash scripts/backup.sh '{to_wsl_path(outdir)}' --plaintext", log_name="wsl-backup-plaintext.log", timeout=300, label="wsl: backup.sh --plaintext")
    check(r.rc == 0, f"bash plaintext backup failed: rc={r.rc}; {r.err[-400:]}")
    files = [p for p in list_backups(outdir) if "PLAINTEXT" in p.name]
    check(len(files) == 1, f"expected one .PLAINTEXT.dump, got {[p.name for p in files]}")
    dest = files[0]
    check(dest.read_bytes()[:5] == b"PGDMP", "plaintext backup is not a raw PGDMP dump")
    check("NOT encrypted" in (r.out + r.err), "bash plaintext backup did not warn that it is unencrypted")
    C.files["p_wsl"] = str(dest)
    return {"file": str(dest.relative_to(ROOT)), "bytes": dest.stat().st_size, "sha256": sha256_file(dest),
            "starts_with_PGDMP": True, "unencrypted_warning": True, "exit": r.rc}


def sh_restore_encrypted() -> dict:
    m = mutate("wsl")
    started_before = container_started("api")
    r = wsl_script(f"bash scripts/restore.sh '{to_wsl_path(C.files['e_wsl'])}' --force --key-file {WSL_SH_KEY}", log_name="wsl-restore-encrypted.log", timeout=360, label="wsl: restore.sh encrypted")
    check(r.rc == 0, f"bash encrypted restore failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Row-count verification passed" in r.out, "bash restore did not report row-count verification")
    check("Restore complete; API /ready is ok." in r.out, "bash restore did not report /ready ok")
    v = verify_restored("wsl-encrypted", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, **v}


def sh_restore_plaintext_legacy() -> dict:
    m = mutate("wsl-legacy")
    started_before = container_started("api")
    r = wsl_script(f"bash scripts/restore.sh '{to_wsl_path(C.files['p_wsl'])}' --force --legacy-plaintext", log_name="wsl-restore-legacy.log", timeout=360, label="wsl: restore.sh --legacy-plaintext")
    check(r.rc == 0, f"bash legacy plaintext restore failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Restore complete; API /ready is ok." in r.out, "bash legacy restore did not report /ready ok")
    check("LEGACY PLAINTEXT RESTORE" in (r.out + r.err), "bash legacy restore did not warn about plaintext")
    v = verify_restored("wsl-plaintext-legacy", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, "warning_present": True, **v}


# --------------------------------------------------------------------------- #
# cross-tool, default-key and v0.1.0 legacy flows
# --------------------------------------------------------------------------- #
def cross_win_backup_via_wsl() -> dict:
    m = mutate("cross-wsl")
    started_before = container_started("api")
    ps_key_wsl = f"{WSL_ROOT}/.tmp/v011-backup-keys/ps-key"
    r = wsl_script(f"bash scripts/restore.sh '{to_wsl_path(C.files['e_win'])}' --force --key-file '{ps_key_wsl}'", log_name="cross-wsl-restore-winbackup.log", timeout=360, label="wsl: restore.sh (Windows-created backup + Windows key)")
    check(r.rc == 0, f"WSL restore of PS backup failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Row-count verification passed" in r.out, "cross restore did not report row-count verification")
    v = verify_restored("cross-winbackup-via-wsl", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, "backup_created_by": "Windows PowerShell backup.ps1", "restored_by": "WSL bash restore.sh", "key_file_source": ps_key_wsl, **v}


def cross_wsl_backup_via_ps() -> dict:
    m = mutate("cross-ps")
    started_before = container_started("api")
    r = ps("restore.ps1", "-File", C.files["e_wsl"], "-KeyFile", C.key_files["sh_windows"], "-Force", log_name="cross-ps-restore-wslbackup.log", timeout=360)
    check(r.rc == 0, f"PS restore of WSL backup failed: rc={r.rc}; err={r.err[-500:]}; out={r.out[-500:]}")
    check("Row-count verification passed" in r.out, "cross restore did not report row-count verification")
    v = verify_restored("cross-wslbackup-via-ps", started_before=started_before)
    return {"mutation": m, "restore_exit": r.rc, "restore_seconds": r.seconds, "backup_created_by": "WSL bash backup.sh", "restored_by": "Windows PowerShell restore.ps1", "key_file_source": "\\\\wsl.localhost\\Ubuntu-20.04\\home\\user\\.opensmith-v011-backup-keys\\sh-key", **v}


def default_key_flow() -> dict:
    outdir = BACKUPS / "default-key"
    # PS keygen at the default ignored path
    r = ps("generate-backup-key.ps1", log_name="default-key.log")
    check(r.rc == 0, f"PS default keygen failed: rc={r.rc}; {r.err[-300:]}")
    default_key = ROOT / ".tmp" / "backup-key"
    check(default_key.exists(), "PS default keygen did not create .tmp/backup-key")
    key_id = sh(["node", str(ROOT / "scripts" / "backup-crypto.mjs"), "keyid", "--key-file", str(default_key)]).out.strip()
    check(key_id, "cannot compute key id for default key")

    # WSL backup with NO --key-file: must pick up .tmp/backup-key automatically
    r = wsl_script(f"bash scripts/backup.sh '{to_wsl_path(outdir)}'", log_name="default-key.log", timeout=300, label="wsl: backup.sh (default key)")
    check(r.rc == 0, f"bash backup with default key failed: rc={r.rc}; {r.err[-500:]}")
    files = [p for p in list_backups(outdir) if p.suffix == ".osmbackup"]
    check(len(files) == 1, f"expected 1 default-key .osmbackup, got {[p.name for p in files]}")
    e_default = files[0]
    info = inspect_ciphertext(e_default, C.project_name, C.email)
    check(info["header"]["key_id"] == key_id, "default-key backup key_id mismatch")
    C.files["e_default"] = str(e_default)

    # mutate, then PS restore with NO -KeyFile: must pick up .tmp/backup-key automatically
    m = mutate("default-key")
    started_before = container_started("api")
    r = ps("restore.ps1", "-File", str(e_default), "-Force", log_name="default-key-restore-ps.log", timeout=360)
    check(r.rc == 0, f"PS restore with default key failed: rc={r.rc}; {r.err[-500:]}")
    check("Row-count verification passed" in r.out, "default-key PS restore did not verify counts")
    v1 = verify_restored("default-key-via-ps", started_before=started_before)

    # mutate, then WSL restore with NO --key-file
    m2 = mutate("default-key-wsl")
    started_before = container_started("api")
    r = wsl_script(f"bash scripts/restore.sh '{to_wsl_path(e_default)}' --force", log_name="default-key-restore-wsl.log", timeout=360, label="wsl: restore.sh (default key)")
    check(r.rc == 0, f"bash restore with default key failed: rc={r.rc}; {r.err[-500:]}")
    check("Row-count verification passed" in r.out, "default-key bash restore did not verify counts")
    v2 = verify_restored("default-key-via-wsl", started_before=started_before)
    return {
        "default_key_path": ".tmp/backup-key", "key_id": key_id,
        "wsl_backup_without_key_flag_exit": 0,
        "ps_restore_without_key_flag": {"mutation": m, **v1},
        "wsl_restore_without_key_flag": {"mutation": m2, **v2},
    }


def v010_legacy_flow() -> dict:
    check(V010_DUMP.exists(), f"v0.1.0 dump not found: {V010_DUMP}")
    check(QA_CREDS.exists(), f"v0.1.0 QA admin credentials not found: {QA_CREDS}")
    qa = json.loads(QA_CREDS.read_text(encoding="utf-8"))
    qa_email, qa_password = qa["email"], qa["password"]
    register_secret(qa_password)
    dump_sha_before = sha256_file(V010_DUMP)
    started_before = container_started("api")

    # 1) Without the explicit flag: must be refused, nothing changes.
    counts_before = stable_counts()
    r = ps("restore.ps1", "-File", str(V010_DUMP), "-Force", log_name="v010-legacy-noflag.log", timeout=120)
    check(r.rc == 2, f"v0.1.0 dump without -LegacyPlaintext should exit 2, got {r.rc}")
    check("Refusing to restore a plaintext backup" in (r.out + r.err), "no plaintext refusal message for v0.1.0 dump")
    check(container_started("api") == started_before, "v0.1.0 no-flag restore restarted API")
    check(stable_counts() == counts_before, "v0.1.0 no-flag restore changed the database")

    # 2) With the explicit flag: restore, drop extra 0002 tables, API upgrades 0001 -> 0002.
    r = ps("restore.ps1", "-File", str(V010_DUMP), "-LegacyPlaintext", "-Force", log_name="v010-legacy-restore.log", timeout=420)
    check(r.rc == 0, f"PS legacy restore of v0.1.0 dump failed: rc={r.rc}; err={r.err[-700:]}; out={r.out[-700:]}")
    check("Restore complete; API /ready is ok." in r.out, "v0.1.0 legacy restore did not reach /ready")
    ready = wait_ready(90)
    mig = psql("SELECT version_num FROM alembic_version")
    check(mig == "0002_security_hardening", f"alembic_version after legacy restore + API restart is {mig!r}, expected 0002")
    tables = set(table_counts())
    check({"rate_limit_buckets", "audit_events", "users", "projects", "runs"} <= tables, f"expected tables missing after legacy restore: {tables}")
    qa_api = Api()
    admin_login(qa_api, qa_email, qa_password)
    projects = qa_api.get("/projects").get("items", [])
    check(len(projects) > 0, "v0.1.0 backup restored but the QA admin sees no projects")
    check(sha256_file(V010_DUMP) == dump_sha_before, "v0.1.0 source dump was modified by restore")
    return {
        "source_dump": "artifacts/qa/backups/opensmith-20261224T052844Z.dump (v0.1.0, 0001_initial)",
        "source_sha256": dump_sha_before,
        "no_flag_exit": 2,
        "with_flag_exit": r.rc,
        "restore_seconds": r.seconds,
        "api_ready": ready.get("status"),
        "alembic_version_after": mig,
        "tables_after": sorted(tables),
        "qa_admin_login_ok": True,
        "projects_visible_to_qa_admin": len(projects),
        "extra_tables_dropped_before_migration": True,
        "source_dump_unchanged": True,
    }


# --------------------------------------------------------------------------- #
# orchestration
# --------------------------------------------------------------------------- #
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", choices=["all", "windows", "wsl"], default="all")
    args = parser.parse_args()
    ensure_dirs()
    rec = Recorder()
    ok = True
    try:
        if args.platform == "all":
            rec.run("P01", "preflight: isolated stack ready, versions/images, main stack guard (before)", preflight)
            rec.run("D01", "create real data via API (project, API key, batch trace with 2 runs, feedback, sentinel project) and record baseline counts", seed_data)
            rec.run("K01", "key generation (PS + bash): random keys, no key printed, 0600 on native Linux fs, refusal paths, overwrite refusal", keygen_steps)
        else:
            if not (ARTIFACTS / "state.json").exists():
                raise RuntimeError("state.json missing; run --platform all first")
            state = read_json(ARTIFACTS / "state.json", {})
            C.project_id = state["project_id"]; C.project_name = state["project_name"]; C.project_slug = state["project_slug"]
            C.trace_id = state["trace_id"]; C.root_run_id = state["root_run_id"]; C.child_run_id = state["child_run_id"]
            C.feedback_id = state["feedback_id"]; C.baseline_stable = state["baseline_stable_counts"]; C.baseline_all = state["baseline_all_table_counts"]
            C.email = state["admin_email"]; C.api = Api(); admin_login(C.api, state["admin_email"], json.loads(ADMIN_PATH.read_text())["password"])
            C.password = json.loads(ADMIN_PATH.read_text())["password"]; register_secret(C.password)
            # API key + batch body are kept in ignored .tmp for platform re-runs
            rt = read_json(TMP / "v011-backup-runtime.json", {})
            C.api_key = rt.get("api_key", ""); C.batch_body = rt.get("batch_body", {})
            C.files = read_json(ARTIFACTS / "files.json", {})

        # persist runtime secrets for optional platform re-runs (ignored .tmp, never artifacts)
        # NOTE: plain write (not write_json) because write_json redacts secrets; this
        # file is in ignored .tmp/ and only exists so platform re-runs can reuse the key.
        (TMP / "v011-backup-runtime.json").write_text(
            json.dumps({"api_key": C.api_key, "batch_body": C.batch_body}), encoding="utf-8"
        )

        if args.platform in ("all", "windows"):
            rec.run("W01", "PS encrypted backup (.osmbackup): default, ciphertext exposes no plaintext/PGDMP/manifest, magic+header+KDF checked", win_backup_encrypted)
            rec.run("W02", "PS plaintext opt-out backup: .PLAINTEXT.dump, raw PGDMP, loud unencrypted warning, no key printed", win_backup_plaintext)
            rec.run("W03", "PS wrong key rejected (exit 3) before touching DB; API not restarted; data unchanged", lambda: reject_restore(
                "win-wrong-key", Path(C.files["e_win"]), str(WRONG_KEY), expected_rc=3, must_contain="Wrong backup key", key_is_flag=True, via="ps"))
            def tamper_cases():
                src = Path(C.files["e_win"])
                raw = bytearray(src.read_bytes())
                cases = {}
                # a) flip a ciphertext byte (inside body, before the 32-byte tag)
                tampered = bytearray(raw)
                pos = len(raw) - 200
                tampered[pos] ^= 0x01
                tpath = BACKUPS / "win" / "tampered-ciphertext.osmbackup"
                tpath.write_bytes(bytes(tampered))
                cases["ciphertext_byte_flipped"] = reject_restore("win-tamper-ciphertext", tpath, str(PS_KEY), expected_rc=4,
                                                                  must_contain="integrity check failed", key_is_flag=True, via="ps")
                # b) tamper the authenticated header (created_utc) without touching key_id
                hdr_tampered = bytes(raw).replace(b'"created_utc":"', b'"created_utc":"1999-', 1)
                check(hdr_tampered != bytes(raw), "could not tamper header")
                tpath2 = BACKUPS / "win" / "tampered-header.osmbackup"
                tpath2.write_bytes(hdr_tampered)
                cases["header_modified"] = reject_restore("win-tamper-header", tpath2, str(PS_KEY), expected_rc=4,
                                                          must_contain="integrity check failed", key_is_flag=True, via="ps")
                # c) truncated file
                tpath3 = BACKUPS / "win" / "truncated.osmbackup"
                tpath3.write_bytes(bytes(raw)[:60])
                cases["truncated_file"] = reject_restore("win-truncated", tpath3, str(PS_KEY), expected_rc=4,
                                                          must_contain="too short", key_is_flag=True, via="ps")  # 60-byte file
                return cases
            rec.run("W04", "PS tampered backups rejected (exit 4): ciphertext byte flip, header modification, truncation; API not restarted; data unchanged", tamper_cases)
            rec.run("W05", "PS plaintext restore without -LegacyPlaintext refused (exit 2), nothing changed", lambda: reject_restore(
                "win-plaintext-noflag", Path(C.files["p_win"]), None, expected_rc=2, must_contain="Refusing to restore a plaintext backup", key_is_flag=False, via="ps"))
            rec.run("W06", "PS encrypted restore after mutation: counts match manifest, /ready ok, data + key auth restored, intruder gone", win_restore_encrypted)
            rec.run("W07", "PS legacy plaintext restore (explicit -LegacyPlaintext) after mutation: data restored, /ready ok", win_restore_plaintext_legacy)

        if args.platform in ("all", "wsl"):
            C.files.setdefault("e_win", str(next(iter(list_backups(BACKUPS / "win")), "")))
            # when running wsl-only, locate existing files
            if args.platform == "wsl":
                winb = [p for p in list_backups(BACKUPS / "win") if p.suffix == ".osmbackup" and "tampered" not in p.name and "truncated" not in p.name]
                if winb:
                    C.files["e_win"] = str(winb[0])
            rec.run("L01", "WSL bash encrypted backup (.osmbackup): ciphertext exposes no plaintext/PGDMP/manifest; key_id matches sh key", sh_backup_encrypted)
            rec.run("L02", "WSL bash plaintext opt-out backup: .PLAINTEXT.dump, raw PGDMP, loud warning", sh_backup_plaintext)
            rec.run("L03", "WSL bash wrong key rejected (exit 3) before touching DB; API not restarted; data unchanged", lambda: reject_restore(
                "wsl-wrong-key", Path(C.files["e_wsl"]), WSL_KEY_DIR + "/wrong-key", expected_rc=3,
                must_contain="Wrong backup key", key_is_flag=True, via="wsl"))
            def tamper_cases_wsl():
                src = Path(C.files["e_wsl"])
                raw = bytearray(src.read_bytes())
                tampered = bytearray(raw)
                tampered[len(raw) - 200] ^= 0x01
                tpath = BACKUPS / "wsl" / "tampered-ciphertext.osmbackup"
                tpath.write_bytes(bytes(tampered))
                cases = {"ciphertext_byte_flipped": reject_restore("wsl-tamper-ciphertext", tpath, WSL_SH_KEY, expected_rc=4,
                                                                  must_contain="integrity check failed", key_is_flag=True, via="wsl")}
                hdr = bytes(raw).replace(b'"created_utc":"', b'"created_utc":"1999-', 1)
                tpath2 = BACKUPS / "wsl" / "tampered-header.osmbackup"
                tpath2.write_bytes(hdr)
                cases["header_modified"] = reject_restore("wsl-tamper-header", tpath2, WSL_SH_KEY, expected_rc=4,
                                                          must_contain="integrity check failed", key_is_flag=True, via="wsl")
                tpath3 = BACKUPS / "wsl" / "truncated.osmbackup"
                tpath3.write_bytes(bytes(raw)[:60])
                cases["truncated_file"] = reject_restore("wsl-truncated", tpath3, WSL_SH_KEY, expected_rc=4,
                                                          must_contain="too short", key_is_flag=True, via="wsl")  # 60-byte file
                return cases
            rec.run("L04", "WSL bash tampered backups rejected (exit 4): ciphertext, header, truncation; API not restarted; data unchanged", tamper_cases_wsl)
            rec.run("L05", "WSL bash plaintext restore without --legacy-plaintext refused (exit 2), nothing changed", lambda: reject_restore(
                "wsl-plaintext-noflag", Path(C.files["p_wsl"]), None, expected_rc=2, must_contain="Refusing to restore a plaintext backup", key_is_flag=False, via="wsl"))
            rec.run("L06", "WSL bash encrypted restore after mutation: counts match manifest, /ready ok, data + key auth restored, intruder gone", sh_restore_encrypted)
            rec.run("L07", "WSL bash legacy plaintext restore (--legacy-plaintext) after mutation: data restored, /ready ok", sh_restore_plaintext_legacy)

        if args.platform == "all":
            rec.run("X01", "cross-tool: restore Windows-created encrypted backup with WSL bash (Windows key via /mnt path)", cross_win_backup_via_wsl)
            rec.run("X02", "cross-tool: restore WSL-created encrypted backup with Windows PowerShell (Linux-native key via \\\\wsl.localhost)", cross_wsl_backup_via_ps)
            rec.run("D02", "default .tmp/backup-key resolution: PS keygen -> bash backup (no --key-file) -> PS restore (no -KeyFile) -> bash restore (no --key-file)", default_key_flow)
            rec.run("V01", "real v0.1.0 plaintext dump: no flag refused (exit 2); with -LegacyPlaintext restored, extra 0002 tables dropped, API migrates 0001->0002, /ready ok, QA admin data visible", v010_legacy_flow)
            def final_guards():
                after = guard_main()
                check(after == C.main_before, f"main stack state changed during validation: before={C.main_before} after={after}")
                check(http_status(MAIN_WEB) == 200, "main web not 200 after tests")
                return {
                    "main_stack_before": C.main_before,
                    "main_stack_after": after,
                    "main_stack_untouched": True,
                    "isolated_image_info": image_info(),
                    "image_info_at_preflight": C.images,
                }
            rec.run("G01", "main stack untouched (18080/18000/55433, container and start time unchanged)", final_guards)
    except Exception:  # noqa: BLE001
        ok = False
    finally:
        rec.finish()
        # redaction / secret scan over artifacts (keys, admin password, API key)
        secrets = []
        for path in KEYS.glob("*-key"):
            try:
                secrets.append(path.read_text(encoding="utf-8").strip())
            except OSError:
                pass
        # default key + Linux-native bash key (read through the \\wsl.localhost share)
        for path in (ROOT / ".tmp" / "backup-key",):
            try:
                secrets.append(path.read_text(encoding="utf-8").strip())
            except OSError:
                pass
        for wslk in (WSL_SH_KEY, WSL_KEY_DIR + "/wrong-key"):
            try:
                secrets.append(Path(wsl_path_to_windows(wslk)).read_text(encoding="utf-8").strip())
            except OSError:
                pass
        for secret in (C.password, C.api_key):
            if secret:
                secrets.append(secret)
        scan_hits = []
        for path in ARTIFACTS.rglob("*"):
            if not path.is_file() or path.stat().st_size > 30_000_000:
                continue
            try:
                blob = path.read_bytes()
            except OSError:
                continue
            for secret in secrets:
                if secret and len(secret) >= 8 and secret.encode() in blob:
                    scan_hits.append(str(path.relative_to(ROOT)))
                    break
            if b"BEGIN PRIVATE KEY" in blob or b"BEGIN RSA PRIVATE KEY" in blob:
                scan_hits.append(str(path.relative_to(ROOT)) + " (private key PEM)")
        scan = {"secret_values_scanned": len(secrets), "files_with_secret_hits": sorted(set(scan_hits)), "clean": not scan_hits}
        write_json(ARTIFACTS / "secret-scan.json", scan)
        print(f"[{'OK' if scan['clean'] else 'SECRET-HIT'}] artifact secret scan: {scan['files_with_secret_hits']}")
    print(f"RESULT: {'PASS' if ok else 'FAIL'} -> {RESULTS_PATH}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
