#!/usr/bin/env python3
"""Load the frozen release tars (optional) and verify Docker image IDs == lock.

Used by the signed release gate after ``verify-release.sh``: the signed
manifest/tars are verified cryptographically, then the images actually present
in the Docker daemon (loaded from the frozen tars on a fresh runner, or the
pre-existing frozen images locally) must have the exact frozen image IDs.

  * --load     : docker load each frozen tar first (fresh GitHub runner)
  * (default)  : verify the already-present local ``*-public`` images only

Exit codes: 0 PASS, 3 EVIDENCE-MISSING, 44 DOCKER-UNAVAILABLE, 45 DOCKER-BINDING-FAIL.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Load/verify frozen release images in the Docker daemon")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--load", action="store_true", help="docker load the frozen tars before inspecting")
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()
    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    root = Path(ns.evidence_root)
    if not root.is_absolute():
        root = lib.ROOT / root
    report: dict = {"schema": "opensmith-release-ci-docker-binding/1", "load": bool(ns.load), "images": []}
    lock = lib.load_lock(lock_path)
    errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    if errors:
        report["errors"] = errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL", errors)
    if lib.docker_exe() is None:
        return lib.finish(report, Path(ns.out) if ns.out else None, "DOCKER_UNAVAILABLE",
                          "", "DOCKER-UNAVAILABLE: docker CLI not found; cannot verify image IDs")
    roles = lib.images_by_role(lock)
    errors = []
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        rec = roles[role]
        tar = lib.ROOT / rec["tar"]
        if not tar.is_file():
            errors.append(f"EVIDENCE-MISSING: frozen tar missing: {rec['tar']} (restore the frozen signing bundle on the runner)")
            report["images"].append({"role": role, "tag": tag, "tar": rec["tar"], "ok": False, "error": "tar missing"})
            continue
        loaded = None
        if ns.load:
            proc = lib.docker_run(["load", "-i", str(tar)], timeout=900)
            loaded = proc.returncode == 0
            if not loaded:
                errors.append(f"DOCKER-BINDING-FAIL: docker load failed for {tag}: {(proc.stderr or proc.stdout).strip()[-400:]}")
        actual, err = lib.docker_image_id(tag)
        expected = rec["docker_image_id"]
        ok = bool(actual) and actual == expected and (loaded is not False)
        entry = {
            "role": role, "tag": tag, "tar": rec["tar"], "tar_sha256": rec["tar_sha256"],
            "loaded_from_tar": loaded, "expected_docker_image_id": expected,
            "actual_docker_image_id": actual, "ok": ok,
        }
        if err and actual is None:
            entry["error"] = err
        if not ok:
            errors.append(
                f"DOCKER-BINDING-FAIL: {tag} docker image id actual={actual!r} expected={expected!r}"
                + (f" ({err})" if err else "")
            )
        report["images"].append(entry)
    report["errors"] = errors
    if errors and any("EVIDENCE-MISSING" in e for e in errors):
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", "EVIDENCE-MISSING: frozen tars absent", errors)
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "DOCKER_BINDING_FAIL",
                          "", "DOCKER-BINDING-FAIL: Docker image IDs differ from the frozen lock", errors)
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"DOCKER-BINDING: PASS - 3 frozen image IDs in the Docker daemon match the lock"
        + (" (loaded from frozen tars)" if ns.load else " (already present)"),
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
