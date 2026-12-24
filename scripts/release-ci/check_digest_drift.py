#!/usr/bin/env python3
"""Fail-closed digest-drift gate for rebuilt final images (distinct job/gate).

The frozen release lock records, for each final ``*-public`` image, the Docker
image ID and the ``docker save`` tar SHA-256.  A fresh CI rebuild is NOT
byte-reproducible (Docker/buildkit timestamps, npm/PyPI install order, the
floating ``node:22-alpine`` build stage), so a rebuilt image will in general
differ from the frozen artifact.  That is a release blocker, not a warning:
this gate exits 42 with an explicit ``DIGEST-DRIFT`` diagnostic and remediation
(rebuild+re-freeze+re-sign under authorization, or implement reproducible
builds).  It must never be weakened to a warning or allowed to pass.

Modes:
  * default        : inspect the locally present ``*-public`` images, run
                     ``docker save`` for each, hash the tar and compare both the
                     image ID and the tar SHA-256 with the frozen lock.
                     (On the pre-freeze local host, these are the frozen images
                     themselves, so this is a real positive test of the lock
                     binding; in CI it runs after build_final_images.py.)
  * --actual-json  : compare against a supplied snapshot
                     ``{role: {tag, docker_image_id, tar_sha256, tar_size}}``
                     (used by the negative-mutation tests; no Docker needed).

Exit codes: 0 PASS, 31 BUILD-INPUT-DRIFT, 42 DIGEST-DRIFT, 44 DOCKER-UNAVAILABLE,
            41 LOCK-CONSISTENCY-FAIL.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402

REMEDIATION = (
    "DIGEST-DRIFT requires an AUTHORIZED RE-FREEZE + RE-SIGN: rebuild and sign a new release manifest/SBOM/tar set, "
    "then update deploy/images.public-release.lock AND the workflow RELEASE_LOCK_SHA256 in the same authorized change. "
    "Do NOT update the lock or disable this gate to make CI green; do not publish drifted images."
)


def compare(lock: dict, actual: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """Pure comparison: lock entries vs actual rebuilt image snapshot."""
    results = []
    errors = []
    roles = lib.images_by_role(lock)
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        rec = roles.get(role)
        act = actual.get(role)
        if rec is None:
            errors.append(f"DIGEST-DRIFT: lock has no frozen entry for {tag}")
            continue
        want = {
            "tag": tag,
            "docker_image_id": rec.get("docker_image_id"),
            "tar_sha256": rec.get("tar_sha256"),
        }
        if not isinstance(act, dict):
            results.append({"role": role, "tag": tag, "expected": want, "actual": None, "ok": False, "fields": ["missing"]})
            errors.append(f"DIGEST-DRIFT: no built image found for {tag} (cannot bind to frozen lock)")
            continue
        got = {
            "tag": act.get("tag"),
            "docker_image_id": act.get("docker_image_id"),
            "tar_sha256": act.get("tar_sha256"),
        }
        fields = []
        for field in ("tag", "docker_image_id", "tar_sha256"):
            if got[field] != want[field]:
                fields.append(field)
                errors.append(
                    f"DIGEST-DRIFT: {tag} {field} expected={want[field]} actual={got[field]}"
                )
        if got.get("tar_size") is not None and got.get("tar_size") != act.get("tar_size"):
            # free noise guard (not expected to trigger; kept for completeness)
            pass
        results.append({
            "role": role, "tag": tag, "expected": want, "actual": {**got, "tar_size": act.get("tar_size")},
            "ok": not fields, "drift_fields": fields,
        })
    return results, errors


def collect_actual(lock: dict, tar_dir: Path, keep_tars: bool, timeout: int) -> dict[str, dict]:
    actual: dict[str, dict] = {}
    tar_dir.mkdir(parents=True, exist_ok=True)
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        image_id, err = lib.docker_image_id(tag)
        if image_id is None:
            actual[role] = {"tag": tag, "docker_image_id": None, "tar_sha256": None, "tar_size": None, "error": err}
            continue
        out_tar = tar_dir / f"{role}-rebuilt.tar"
        proc = lib.docker_run(["save", "-o", str(out_tar), tag], timeout=timeout)
        if proc.returncode != 0 or not out_tar.is_file():
            actual[role] = {
                "tag": tag, "docker_image_id": image_id, "tar_sha256": None, "tar_size": None,
                "error": (proc.stderr or proc.stdout).strip()[-400:] or "docker save failed",
            }
            continue
        actual[role] = {
            "tag": tag, "docker_image_id": image_id,
            "tar_sha256": lib.sha256_file(out_tar), "tar_size": out_tar.stat().st_size,
            "tar_file": lib.rel(out_tar),
        }
        if not keep_tars:
            try:
                out_tar.unlink()
            except OSError:
                pass
    return actual


def main() -> int:
    ap = argparse.ArgumentParser(description="Fail-closed digest-drift gate: rebuilt images vs frozen lock")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--actual-json", default=None, help="evaluate a snapshot JSON instead of Docker inspect/save")
    ap.add_argument("--tar-dir", default=None, help="where rebuilt tars are written before hashing (default: temp dir)")
    ap.add_argument("--keep-tars", action="store_true", help="keep the rebuilt tars in --tar-dir (default: delete after hashing)")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()

    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    report: dict = {
        "schema": "opensmith-release-ci-digest-drift/1",
        "lock": lib.rel(lock_path),
        "mode": "snapshot" if ns.actual_json else "docker",
        "remediation": REMEDIATION,
    }
    if not lock_path.is_file():
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", f"EVIDENCE-MISSING: frozen lock not found: {lock_path}")
    lock = lib.load_lock(lock_path)
    report["lock_sha256"] = lib.sha256_file(lock_path)
    report["expected_lock_sha256"] = ns.expected_lock_sha256
    lock_errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    if lock_errors:
        report["errors"] = lock_errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL - frozen lock invalid/stale (cannot run drift gate)", lock_errors)

    inputs = lib.check_build_inputs(lib.ROOT, lock)
    report["build_inputs"] = inputs
    if not inputs["ok"]:
        return lib.finish(report, Path(ns.out) if ns.out else None, "BUILD_INPUT_DRIFT",
                          "", "BUILD-INPUT-DRIFT: recipe hashes differ from the frozen lock; rebuild would not represent the frozen recipe",
                          inputs["errors"])

    if ns.actual_json:
        snap = Path(ns.actual_json)
        if not snap.is_absolute():
            snap = lib.ROOT / snap
        actual = lib.load_json(snap)
    else:
        if lib.docker_exe() is None:
            return lib.finish(report, Path(ns.out) if ns.out else None, "DOCKER_UNAVAILABLE",
                              "", "DOCKER-UNAVAILABLE: docker CLI not found; cannot inspect rebuilt images")
        tdir = Path(ns.tar_dir) if ns.tar_dir else Path(tempfile.mkdtemp(prefix="opensmith-rebuilt-tars-"))
        if not tdir.is_absolute():
            tdir = lib.ROOT / tdir
        if ns.keep_tars:
            tdir.mkdir(parents=True, exist_ok=True)
        report["tar_dir"] = lib.rel(tdir) if ns.keep_tars else "(temporary; deleted after hashing)"
        t0 = time.time()
        actual = collect_actual(lock, tdir, ns.keep_tars, ns.timeout)
        report["collection_seconds"] = round(time.time() - t0, 2)
        if not ns.keep_tars:
            try:
                tdir.rmdir()
            except OSError:
                pass

    report["actual"] = actual
    results, errors = compare(lock, actual)
    report["images"] = results
    report["errors"] = errors
    if errors:
        report["status"] = "DIGEST_DRIFT"
        report["drift_detected"] = True
        return lib.finish(
            report, Path(ns.out) if ns.out else None, "DIGEST_DRIFT",
            "",
            f"DIGEST-DRIFT: rebuilt image IDs/tar hashes do NOT match the frozen lock ({len(errors)} mismatch(es)); "
            "FAIL-CLOSED - release is blocked pending authorized re-freeze/re-sign or reproducible builds. "
            "This gate is intentionally NOT a warning.",
            errors + [REMEDIATION],
        )
    report["status"] = "PASS"
    report["drift_detected"] = False
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"DIGEST-DRIFT: PASS - 3 rebuilt/current images match the frozen lock image IDs and tar SHA-256 "
        f"({report['mode']} mode); lock_sha256={report['lock_sha256']}",
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
