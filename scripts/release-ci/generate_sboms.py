#!/usr/bin/env python3
"""Generate CycloneDX SBOMs for the FINAL frozen images with pinned Trivy.

For each frozen ``*-public`` tar, run:
    trivy image --input <tar> --scanners vuln,license --format cyclonedx \
        --output container-<role>.cdx.json --no-progress --skip-java-db-update
with the pinned Trivy 0.77.0 (same version that produced the signed frozen
SBOMs).  CI uses a fresh Trivy DB (network); ``--skip-db-update`` exists only
for local/offline evidence runs.  The generated SBOMs are then checked by
``verify_sbom_binding.py`` (SBOM ImageID/RepoTag <-> frozen image/tar/lock).

Exit codes: 0 PASS, 62 SBOM-GEN-FAIL, 41 LOCK-CONSISTENCY-FAIL, 3 EVIDENCE-MISSING.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate SBOMs for the final frozen images (pinned Trivy)")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--out-dir", default="reports/release-closure/OPENS-2026-013/evidence/ci/supply-chain/sbom")
    ap.add_argument("--trivy", default=os.environ.get("TRIVY_BIN") or "trivy")
    ap.add_argument("--timeout", default="30m")
    ap.add_argument("--timeout-seconds", type=int, default=2400)
    ap.add_argument("--skip-db-update", action="store_true")
    ap.add_argument("--cache-dir", default=None)
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()

    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    ev = Path(ns.evidence_root)
    if not ev.is_absolute():
        ev = lib.ROOT / ev
    out_dir = Path(ns.out_dir)
    if not out_dir.is_absolute():
        out_dir = lib.ROOT / out_dir
    report: dict = {
        "schema": "opensmith-release-ci-sbom-generation/1",
        "lock": lib.rel(lock_path),
        "out_dir": lib.rel(out_dir),
        "trivy": ns.trivy,
        "scanners": "vuln,license",
        "format": "CycloneDX",
        "skip_db_update": bool(ns.skip_db_update),
        "images": [],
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
    roles = lib.images_by_role(lock)
    trivy_bin = shutil.which(ns.trivy) or ns.trivy
    if not (Path(trivy_bin).is_file() or shutil.which(ns.trivy)):
        return lib.finish(report, Path(ns.out) if ns.out else None, "SBOM_GEN_FAIL",
                          "", f"SBOM-GEN-FAIL: trivy executable not found: {ns.trivy}")
    out_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    for role in ("api", "web", "postgres"):
        tar = lib.ROOT / roles[role]["tar"]
        sbom_path = out_dir / f"container-{role}.cdx.json"
        cmd = [
            "image", "--input", str(tar), "--scanners", "vuln,license", "--format", "cyclonedx",
            "--output", str(sbom_path), "--no-progress", "--skip-java-db-update", "--timeout", ns.timeout,
        ]
        if ns.skip_db_update:
            cmd.append("--skip-db-update")
        if ns.cache_dir:
            cmd += ["--cache-dir", ns.cache_dir]
        if not tar.is_file():
            errors.append(f"SBOM-GEN-FAIL: frozen tar missing for {role}: {roles[role]['tar']}")
            continue
        t0 = datetime.now(timezone.utc)
        try:
            proc = subprocess.run([trivy_bin] + cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=ns.timeout_seconds)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"SBOM-GEN-FAIL: {role}: {exc}")
            continue
        elapsed = round((datetime.now(timezone.utc) - t0).total_seconds(), 1)
        entry = {
            "role": role, "tar": roles[role]["tar"], "sbom": lib.rel(sbom_path),
            "cmd": ["trivy"] + cmd, "rc": proc.returncode, "seconds": elapsed,
            "stderr_tail": (proc.stderr or "").strip()[-500:],
        }
        if proc.returncode != 0 or not sbom_path.is_file() or sbom_path.stat().st_size == 0:
            errors.append(f"SBOM-GEN-FAIL: trivy sbom failed for {role} rc={proc.returncode}: {entry['stderr_tail'][-400:]}")
            entry["ok"] = False
        else:
            cinfo = lib.rl.inspect_cdx(sbom_path)
            entry.update({
                "ok": True, "sha256": lib.sha256_file(sbom_path), "bytes": sbom_path.stat().st_size,
                "components": cinfo["component_count"], "spec_version": cinfo["spec_version"],
                "trivy_image_id": cinfo["trivy_image_id"], "trivy_repo_tag": cinfo["trivy_repo_tag"],
                "trivy_tool_version": cinfo["tool_version"],
                "canonical_sha256": cinfo["canonical_sha256"],
            })
        report["images"].append(entry)
    report["generated_at"] = lib.utc_now()
    report["errors"] = errors
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "SBOM_GEN_FAIL",
                          "", f"SBOM-GEN-FAIL: {len(errors)} SBOM generation error(s)", errors)
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"SBOM-GEN: PASS - 3 CycloneDX SBOMs generated under {lib.rel(out_dir)}; "
        + ", ".join(f"{i['role']}={i['components']} components sha256={i['sha256'][:12]}..." for i in report["images"]),
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
