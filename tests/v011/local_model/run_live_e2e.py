#!/usr/bin/env python3
"""v0.1.1 local-model test runner: offline tests + backend pricing tests + live E2E.

Sequence (each step's full output is written under artifacts/v0.1.1/local_model/):

1. offline provider/fault/pricing unit tests (no network, no DB):
       tests/v011/local_model/test_provider_unit.py
       tests/v011/local_model/test_provider_faults.py
       tests/v011/local_model/test_pricing_unit.py
2. database-backed pricing tests (dedicated test DB ``opensmith_test_local``):
       backend/tests/test_local_pricing.py
3. live E2E against the running 0.1.1 stack + real Ollama (qwen2.5:7b / llama3.1:8b):
       examples/local_model/e2e_local_model.py

Preconditions for the live step: OpenSmith health reports 0.1.1 at
OPENSMITH_WEB_URL (default http://127.0.0.1:18080), Ollama responds at
OLLAMA_BASE_URL (default http://127.0.0.1:11434), admin credentials exist in
artifacts/qa/admin-creds.json (or OPENSMITH_ADMIN_EMAIL/PASSWORD), and the
dedicated test PostgreSQL at 127.0.0.1:55432 is reachable.

Run from the repo root with backend/.venv:
    backend/.venv/Scripts/python.exe tests/v011/local_model/run_live_e2e.py

Options:
    --skip-offline      skip step 1
    --skip-db-tests     skip step 2 (live E2E still verifies the live PostgreSQL)
    --skip-live         skip step 3 (offline + DB tests only)
    --timeout SECONDS   real-inference per-call timeout (default 180)
    --artifacts-dir DIR default artifacts/v0.1.1/local_model
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
LOCAL_DIR = ROOT / "tests" / "v011" / "local_model"
DEFAULT_ARTIFACTS = ROOT / "artifacts" / "v0.1.1" / "local_model"
# Hard-wired to the dedicated local-model test database so an inherited
# TEST_DATABASE_URL pointing at opensmith_test cannot be wiped by this runner.
# Override deliberately with LOCAL_MODEL_TEST_DATABASE_URL if ever needed.
TEST_DATABASE_URL = os.environ.get(
    "LOCAL_MODEL_TEST_DATABASE_URL",
    "postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test_local",
)
ENV = os.environ.copy()
ENV.setdefault("PYTHONIOENCODING", "utf-8")


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url: str, timeout: float = 5.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - localhost only
        return json.loads(resp.read().decode("utf-8"))


def _run(label: str, cmd: list[str], *, log_path: Path, env: dict[str, str] | None = None) -> dict[str, Any]:
    started = time.perf_counter()
    print(f"\n== {label} ==\n$ {' '.join(cmd)}", flush=True)
    proc = subprocess.run(
        cmd,
        cwd=str(ROOT),
        env=env or ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = round(time.perf_counter() - started, 3)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(proc.stdout, encoding="utf-8")
    tail = "\n".join(proc.stdout.splitlines()[-6:])
    print(tail, flush=True)
    print(f"-> exit={proc.returncode} elapsed={elapsed}s log={log_path}", flush=True)
    return {"label": label, "command": cmd, "exit_code": proc.returncode, "elapsed_s": elapsed, "log": str(log_path), "tail": tail}


def main() -> int:
    parser = argparse.ArgumentParser(description="v0.1.1 local-model test runner")
    parser.add_argument("--skip-offline", action="store_true")
    parser.add_argument("--skip-db-tests", action="store_true")
    parser.add_argument("--skip-live", action="store_true")
    parser.add_argument("--timeout", default=os.environ.get("LOCAL_MODEL_E2E_TIMEOUT", "180"))
    parser.add_argument("--artifacts-dir", default=str(DEFAULT_ARTIFACTS))
    args = parser.parse_args()

    artifacts = Path(args.artifacts_dir).resolve()
    artifacts.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    web_url = (os.environ.get("OPENSMITH_WEB_URL") or "http://127.0.0.1:18080").rstrip("/")
    ollama_url = (os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
    summary: dict[str, Any] = {
        "runner": "tests/v011/local_model/run_live_e2e.py",
        "started_at": utc_now(),
        "python": sys.version.split()[0],
        "web_url": web_url,
        "ollama_url": ollama_url,
        "steps": [],
        "preconditions": {},
    }
    overall = 0

    # ---- preconditions for live step ---------------------------------------
    live_ready = True
    reasons: list[str] = []
    try:
        health = http_json(f"{web_url}/api/v1/health")
        summary["preconditions"]["stack"] = health
        if health.get("version") != "0.1.1":
            live_ready = False
            reasons.append(f"stack version is {health.get('version')!r}, expected '0.1.1'")
    except Exception as exc:
        live_ready = False
        summary["preconditions"]["stack"] = {"error": f"{type(exc).__name__}: {exc}"}
        reasons.append(f"OpenSmith health probe failed at {web_url}: {type(exc).__name__}: {exc}")
    try:
        version = http_json(f"{ollama_url}/api/version")
        summary["preconditions"]["ollama"] = version
        if version.get("version") != "0.40.25":
            reasons.append(f"note: Ollama version is {version.get('version')!r} (verified on 0.40.25)")
    except Exception as exc:
        live_ready = False
        summary["preconditions"]["ollama"] = {"error": f"{type(exc).__name__}: {exc}"}
        reasons.append(f"Ollama probe failed at {ollama_url}: {type(exc).__name__}: {exc}")
    creds_ok = bool(os.environ.get("OPENSMITH_ADMIN_EMAIL") and os.environ.get("OPENSMITH_ADMIN_PASSWORD")) or (ROOT / "artifacts" / "qa" / "admin-creds.json").exists()
    summary["preconditions"]["admin_creds_available"] = creds_ok
    if not creds_ok:
        live_ready = False
        reasons.append("no admin credentials (env or artifacts/qa/admin-creds.json)")
    summary["preconditions"]["live_ready"] = live_ready
    summary["preconditions"]["notes"] = reasons
    print("OpenSmith v0.1.1 local-model test runner", flush=True)
    print(f"  stack  : {json.dumps(summary['preconditions'].get('stack'))}", flush=True)
    print(f"  ollama : {json.dumps(summary['preconditions'].get('ollama'))}", flush=True)
    print(f"  live_ready={live_ready} notes={reasons}", flush=True)

    # ---- step 1: offline tests ---------------------------------------------
    if not args.skip_offline:
        step = _run(
            "offline provider / stub-fault / pricing unit tests",
            [
                py,
                "-m",
                "pytest",
                "tests/v011/local_model/test_provider_unit.py",
                "tests/v011/local_model/test_provider_faults.py",
                "tests/v011/local_model/test_pricing_unit.py",
                "-q",
            ],
            log_path=artifacts / "pytest_offline.log",
        )
        summary["steps"].append(step)
        if step["exit_code"] != 0:
            overall = 1

    # ---- step 2: backend DB pricing tests ----------------------------------
    if not args.skip_db_tests:
        env = ENV.copy()
        env["TEST_DATABASE_URL"] = TEST_DATABASE_URL
        step = _run(
            "backend DB pricing tests (opensmith_test_local)",
            [py, "-m", "pytest", "backend/tests/test_local_pricing.py", "-o", "addopts=", "-q"],
            log_path=artifacts / "pytest_test_local_pricing.log",
            env=env,
        )
        summary["steps"].append(step)
        if step["exit_code"] != 0:
            overall = 1

    # ---- step 3: live E2E ---------------------------------------------------
    if not args.skip_live:
        if not live_ready:
            print("\nSKIPPED live E2E: preconditions not met: " + "; ".join(reasons), flush=True)
            summary["steps"].append(
                {"label": "live E2E", "skipped": True, "reasons": reasons, "exit_code": None}
            )
            if overall == 0:
                overall = 2
        else:
            env = ENV.copy()
            env["LOCAL_MODEL_E2E_TIMEOUT"] = str(args.timeout)
            env["LOCAL_MODEL_E2E_ARTIFACTS"] = str(artifacts)
            step = _run(
                "live E2E: real Ollama inference + fault injection + read API + PostgreSQL + Dashboard",
                [py, "examples/local_model/e2e_local_model.py", "--artifacts-dir", str(artifacts), "--timeout", str(args.timeout)],
                log_path=artifacts / "e2e_run.log",
                env=env,
            )
            summary["steps"].append(step)
            if step["exit_code"] != 0:
                overall = 1

    summary["finished_at"] = utc_now()
    summary["exit_code"] = overall
    summary["ok"] = overall == 0
    (artifacts / "live_e2e_run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n== RUNNER RESULT: {'PASS' if overall == 0 else ('SKIPPED/BLOCKED' if overall == 2 else 'FAIL')} (exit {overall}) ==", flush=True)
    print(f"summary: {artifacts / 'live_e2e_run_summary.json'}", flush=True)
    return overall


if __name__ == "__main__":
    raise SystemExit(main())
