#!/usr/bin/env python3
"""Deterministic build-input / base-image preflight for the frozen release lock.

Two fail-closed checks, both *before* any image is rebuilt:

  1. Build-input hash check: docker-compose.yml + the four Dockerfiles must hash
     exactly to lock.build_input_sha256 (the same hashes bound into the signed
     manifest provenance).  Any recipe edit is an explicit BUILD-INPUT-DRIFT
     (exit 31) and needs an authorized re-freeze/re-sign.
  2. Base-image check (--check-docker-bases): resolve the base images the
     recipes will use (and the unpinned ``node:22-alpine`` build stage of
     frontend/Dockerfile) and compare their image IDs with the digest recorded
     in the frozen lock.  A moved base tag is an explicit BASE-DRIFT (exit 32),
     an early warning that a fresh rebuild would silently drift.

Usage:
  python scripts/release-ci/check_build_inputs.py \
      --lock deploy/images.public-release.lock --check-docker-bases \
      --out reports/release-closure/OPENS-2026-013/evidence/ci/build-drift/build-inputs.json
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def resolve_base_images(lock: dict, pull: bool = True) -> dict:
    """Resolve expected base image refs to Docker image IDs (pulling if absent)."""
    expected = lib.expected_base_images(lock)
    results = []
    errors = []
    for item in expected:
        ref = item["ref"]
        want = item["expected_id"]
        actual, err = lib.docker_image_id(ref)
        pulled = False
        if actual is None and pull:
            try:
                proc = lib.docker_run(["pull", ref], timeout=600)
                pulled = True
                if proc.returncode != 0:
                    err = ((proc.stderr or proc.stdout).strip()[-500:] or "docker pull failed")
                else:
                    actual, err = lib.docker_image_id(ref)
            except FileNotFoundError as exc:
                err = str(exc)
        ok = actual == want
        rec = {**item, "actual_id": actual, "pulled": pulled, "ok": ok}
        if err and actual is None:
            rec["error"] = err
        results.append(rec)
        if not ok:
            errors.append(
                f"BASE-DRIFT: {item['kind']} {ref} for {item['role']} resolved to {actual!r}, frozen lock recorded "
                f"{want}; a fresh rebuild would silently use a different base - authorized re-freeze/re-sign required"
            )
    return {"ok": not errors, "expected": results, "errors": errors}


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic build-input and base-image preflight")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--check-docker-bases", action="store_true", help="resolve base image IDs with Docker (pulls if absent)")
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()
    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    report: dict = {
        "schema": "opensmith-release-ci-build-inputs/1",
        "lock": lib.rel(lock_path),
        "lock_sha256": lib.sha256_file(lock_path) if lock_path.is_file() else None,
        "expected_lock_sha256": ns.expected_lock_sha256,
    }
    if not lock_path.is_file():
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", f"EVIDENCE-MISSING: lock file not found: {lock_path}")
    lock = lib.load_lock(lock_path)
    errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    inputs = lib.check_build_inputs(lib.ROOT, lock)
    report["lock_errors"] = errors
    report["build_inputs"] = inputs
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "BUILD-INPUT-DRIFT: frozen lock is invalid/stale", errors)
    if not inputs["ok"]:
        return lib.finish(report, Path(ns.out) if ns.out else None, "BUILD_INPUT_DRIFT",
                          "", "BUILD-INPUT-DRIFT: recipe hashes differ from the frozen lock", inputs["errors"])
    if ns.check_docker_bases:
        bases = resolve_base_images(lock)
        report["base_images"] = bases
        if not bases["ok"]:
            return lib.finish(report, Path(ns.out) if ns.out else None, "BASE_DRIFT",
                              "", "BASE-DRIFT: base image resolution differs from the frozen lock", bases["errors"])
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"BUILD-INPUTS: PASS - {len(inputs['files'])} recipe hashes match the frozen lock; "
        f"base-image preflight={'PASS' if ns.check_docker_bases else 'NOT_RUN (--check-docker-bases not set)'}",
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
