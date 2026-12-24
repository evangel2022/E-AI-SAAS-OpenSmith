#!/usr/bin/env python3
"""Build the three FINAL public-release recipes from source with ``*-public`` tags.

This is the only release-ci script that invokes ``docker build``.  It is meant
for a FRESH GitHub Actions runner (the build-drift job) where no frozen images
exist.  It refuses, by default, to overwrite any image that matches a frozen
release image ID (or the frozen intermediate API base), so it cannot silently
clobber the frozen artifacts on the release host.

Commands (recipes frozen by deploy/images.public-release.lock):
  1. docker compose build --no-cache postgres        -> opensmith-postgres:0.1.1-public (deploy/postgres/Dockerfile)
  2. docker compose build --no-cache web             -> opensmith-web:0.1.1-public (frontend/Dockerfile)
  3. docker compose build --no-cache api             -> opensmith-api:0.1.1-public from backend/Dockerfile
  4. docker tag opensmith-api:0.1.1-public opensmith-api:0.1.1-public-base
  5. docker build --no-cache -f deploy/api-flat/Dockerfile -t opensmith-api:0.1.1-public deploy/api-flat
     (flatten to the final single-layer API/worker runtime)

The rebuilt images are then compared with the frozen lock by
``check_digest_drift.py`` (distinct job/gate, fail-closed DIGEST-DRIFT).

Exit codes: 0 PASS, 21 BUILD-FAILED, 22 FROZEN-IMAGE-GUARD, 41 LOCK-CONSISTENCY-FAIL, 3 EVIDENCE-MISSING.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402

# Frozen intermediate API base image ID (from the signed manifest provenance).
FROZEN_API_BASE_ID = "sha256:c45f7aed55003f9d5004d244ba0a488895ff5e7e560a776db41a2b165503345d"

BUILD_ENV = {
    # CI-only throwaway compose interpolation values (no real secrets; stack is never started here).
    "COMPOSE_PROJECT_NAME": "opensmith-ci-release",
    "OPENSMITH_WEB_BIND": "127.0.0.1",
    "OPENSMITH_WEB_PORT": "18080",
    "OPENSMITH_API_PORT": "18000",
    "OPENSMITH_POSTGRES_PORT": "55433",
    "POSTGRES_USER": "opensmith",
    "POSTGRES_PASSWORD": "ci-only-postgres-password-0123456789",
    "POSTGRES_DB": "opensmith",
    "OPENSMITH_SECRET_KEY": "ci-only-not-a-real-secret-0123456789abcdef0123456789abcdef",
    "OPENSMITH_COOKIE_SECURE": "false",
    "OPENSMITH_ENV": "production",
    "DOCKER_BUILDKIT": "1",
}


def planned_commands() -> list[dict]:
    return [
        {"step": "postgres (compose -> deploy/postgres/Dockerfile)", "cmd": ["docker", "compose", "build", "--no-cache", "postgres"]},
        {"step": "web (compose -> frontend/Dockerfile)", "cmd": ["docker", "compose", "build", "--no-cache", "web"]},
        {"step": "api base (compose -> backend/Dockerfile)", "cmd": ["docker", "compose", "build", "--no-cache", "api"]},
        {"step": "tag api base for flatten", "cmd": ["docker", "tag", "opensmith-api:0.1.1-public", "opensmith-api:0.1.1-public-base"]},
        {"step": "api flatten (deploy/api-flat/Dockerfile)", "cmd": ["docker", "build", "--no-cache", "-f", "deploy/api-flat/Dockerfile", "-t", "opensmith-api:0.1.1-public", "deploy/api-flat"]},
    ]


def guard(lock: dict) -> list[str]:
    """Return guard violations: refuse to overwrite frozen images unless explicitly authorized."""
    problems: list[str] = []
    roles = lib.images_by_role(lock)
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        frozen_id = (roles.get(role) or {}).get("docker_image_id")
        actual, _ = lib.docker_image_id(tag)
        if actual and actual == frozen_id:
            problems.append(
                f"FROZEN-IMAGE-GUARD: refusing to overwrite frozen image {tag} ({actual}) outside an authorized re-freeze; "
                "run this script only on a fresh CI runner (or pass --allow-overwrite as part of an authorized re-freeze/re-sign)"
            )
    base_id, _ = lib.docker_image_id("opensmith-api:0.1.1-public-base")
    if base_id and base_id == FROZEN_API_BASE_ID:
        problems.append(
            f"FROZEN-IMAGE-GUARD: refusing to overwrite frozen intermediate image opensmith-api:0.1.1-public-base ({base_id}); "
            "run this script only on a fresh CI runner (or pass --allow-overwrite as part of an authorized re-freeze/re-sign)"
        )
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="Build final *-public release recipes (fresh CI runner only; frozen-image guard)")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--dry-run", action="store_true", help="print planned commands; do not run Docker")
    ap.add_argument("--allow-overwrite", action="store_true", help="ONLY as part of an authorized re-freeze/re-sign")
    ap.add_argument("--timeout-seconds", type=int, default=3600)
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()

    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    report: dict = {
        "schema": "opensmith-release-ci-build-final-images/1",
        "lock": lib.rel(lock_path),
        "dry_run": bool(ns.dry_run),
        "allow_overwrite": bool(ns.allow_overwrite),
        "commands": [],
    }
    if not lock_path.is_file():
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", f"EVIDENCE-MISSING: lock not found: {lock_path}")
    lock = lib.load_lock(lock_path)
    lock_errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    if lock_errors:
        report["errors"] = lock_errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL - frozen lock invalid/stale", lock_errors)
    inputs = lib.check_build_inputs(lib.ROOT, lock)
    report["build_inputs"] = inputs
    if not inputs["ok"]:
        return lib.finish(report, Path(ns.out) if ns.out else None, "BUILD_INPUT_DRIFT",
                          "", "BUILD-INPUT-DRIFT: recipe hashes differ from the frozen lock; refusing to build",
                          inputs["errors"])
    plan = planned_commands()
    report["plan"] = plan
    if ns.dry_run:
        report["note"] = "DRY-RUN: no Docker command executed, no image built/retagged"
        report["ok"] = True
        report["exit_code"] = 0
        if ns.out:
            lib.write_json(Path(ns.out), report)
        print("BUILD-PLAN (dry-run; no Docker executed):")
        for p in plan:
            print("  " + " ".join(p["cmd"]))
        return 0
    if lib.docker_exe() is None:
        return lib.finish(report, Path(ns.out) if ns.out else None, "DOCKER_UNAVAILABLE",
                          "", "DOCKER-UNAVAILABLE: docker CLI not found; cannot build")
    if not ns.allow_overwrite:
        problems = guard(lock)
        if problems:
            report["errors"] = problems
            return lib.finish(report, Path(ns.out) if ns.out else None, "FROZEN_IMAGE_GUARD",
                              "", "FROZEN-IMAGE-GUARD: frozen images are present in this Docker daemon; refusing to rebuild",
                              problems)
    env = {**os.environ, **BUILD_ENV}
    errors: list[str] = []
    for p in plan:
        t0 = time.time()
        entry = {"step": p["step"], "cmd": p["cmd"]}
        try:
            proc = subprocess.run(p["cmd"], cwd=str(lib.ROOT), env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=ns.timeout_seconds)
            entry["rc"] = proc.returncode
            entry["seconds"] = round(time.time() - t0, 1)
            entry["stdout_tail"] = (proc.stdout or "").strip()[-600:]
            entry["stderr_tail"] = (proc.stderr or "").strip()[-1200:]
            if proc.returncode != 0:
                errors.append(f"BUILD-FAILED: {p['step']} rc={proc.returncode}: {entry['stderr_tail'][-500:]}")
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)
            errors.append(f"BUILD-FAILED: {p['step']}: {exc}")
        report["commands"].append(entry)
        if errors:
            break
    report["built"] = []
    if not errors:
        for role in ("api", "web", "postgres"):
            tag = lib.EXPECTED_TAGS[role]
            actual, err = lib.docker_image_id(tag)
            report["built"].append({"role": role, "tag": tag, "docker_image_id": actual, "error": err or None})
            if actual is None:
                errors.append(f"BUILD-FAILED: {tag} missing after build: {err}")
    report["errors"] = errors
    report["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "BUILD_FAILED",
                          "", f"BUILD-FAILED: final recipe build failed ({len(errors)} error(s)); digest-drift gate has nothing to compare",
                          errors)
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        "BUILD-FINAL-IMAGES: PASS - 3 *-public images built from the frozen recipes; "
        + ", ".join(f"{b['tag']}={b['docker_image_id']}" for b in report["built"]),
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
