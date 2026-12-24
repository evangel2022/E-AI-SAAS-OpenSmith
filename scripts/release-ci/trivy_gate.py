#!/usr/bin/env python3
"""Trivy vulnerability gate on the FINAL frozen images (fail on CRITICAL/HIGH).

Run mode (CI, network expected for a fresh Trivy DB):
  for each frozen ``*-public`` image tar, run
    trivy image --input <tar> --scanners vuln --severity CRITICAL,HIGH \
        --format json --output <role>.vuln.critical-high.json --no-progress
  then evaluate the reports (see below).

Evaluate-only mode (--reports-dir): parse already-produced Trivy JSON reports
(used by the local offline-DB run and by the negative-mutation tests).

Gate rules (fail-closed):
  * ANY CRITICAL or HIGH finding in any image => VULN-GATE-FAIL (exit 51).
    Unfixed vulnerabilities count; do NOT use --ignore-unfixed. Medium/Low are
    not part of this gate (recorded in the full JSON evidence only if scanned).
  * each report's Metadata.ImageID must equal the signed manifest OCI config
    digest for that role and Metadata.RepoTags/Reference must name the frozen
    tag; otherwise TRIVY-BINDING-FAIL (exit 52) - a scan of some other image
    must not satisfy the gate.
  * Trivy execution/parse errors => TRIVY-EXEC-FAIL (exit 53).

Exit codes: 0 PASS, 51 VULN-GATE-FAIL, 52 TRIVY-BINDING-FAIL, 53 TRIVY-EXEC-FAIL,
            41 LOCK-CONSISTENCY-FAIL.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def evaluate_report(report_doc: dict, expected_oci_config: str | None, tag: str) -> dict:
    """Pure evaluation of one Trivy JSON report (used by tests)."""
    out = {
        "counts": {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "UNKNOWN": 0},
        "findings": [], "binding_ok": False, "binding_detail": "",
        "trivy_version": None, "os": None,
    }
    meta = report_doc.get("Metadata") or {}
    image_id = meta.get("ImageID")
    repo_tags = meta.get("RepoTags") or []
    reference = meta.get("Reference")
    out["image_id"] = image_id
    out["repo_tags"] = repo_tags
    out["reference"] = reference
    out["trivy_version"] = (report_doc.get("Trivy") or {}).get("Version")
    out["artifact_name"] = report_doc.get("ArtifactName")
    out["artifact_type"] = report_doc.get("ArtifactType")
    os_info = meta.get("OS") or {}
    out["os"] = f"{os_info.get('Family')} {os_info.get('Name')}".strip() if os_info else None
    out["binding_ok"] = bool(expected_oci_config) and image_id == expected_oci_config and (
        tag in repo_tags or reference == tag
    )
    out["binding_detail"] = (
        f"report ImageID={image_id} expected_oci_config_digest={expected_oci_config} "
        f"RepoTags={repo_tags} Reference={reference} expected_tag={tag}"
    )
    for res in report_doc.get("Results") or []:
        for v in res.get("Vulnerabilities") or []:
            sev = str(v.get("Severity") or "UNKNOWN").upper()
            out["counts"][sev] = out["counts"].get(sev, 0) + 1
            if sev in ("CRITICAL", "HIGH"):
                out["findings"].append({
                    "severity": sev,
                    "vulnerability_id": v.get("VulnerabilityID"),
                    "package": v.get("PkgName"),
                    "installed_version": v.get("InstalledVersion"),
                    "fixed_version": v.get("FixedVersion"),
                    "title": (v.get("Title") or "")[:160],
                    "target": res.get("Target"),
                })
    out["gate_findings"] = out["counts"]["CRITICAL"] + out["counts"]["HIGH"]
    return out


def run_trivy(args: list[str], trivy: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        [trivy] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Trivy CRITICAL/HIGH vulnerability gate on final frozen images")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--out-dir", default="reports/release-closure/OPENS-2026-013/evidence/ci/supply-chain/trivy")
    ap.add_argument("--reports-dir", default=None, help="evaluate existing reports only (no Trivy execution)")
    ap.add_argument("--trivy", default=os.environ.get("TRIVY_BIN") or "trivy")
    ap.add_argument("--expected-trivy-version", default=os.environ.get("TRIVY_VERSION") or None)
    ap.add_argument("--timeout", default="30m")
    ap.add_argument("--timeout-seconds", type=int, default=2400)
    ap.add_argument("--skip-db-update", action="store_true", help="offline/local evidence runs only; CI uses a fresh DB")
    ap.add_argument("--cache-dir", default=None)
    ap.add_argument("--severity", default="CRITICAL,HIGH")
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
    reports_dir = Path(ns.reports_dir) if ns.reports_dir else out_dir
    if not reports_dir.is_absolute():
        reports_dir = lib.ROOT / reports_dir
    manifest_path = ev / "release" / "release-manifest.json"
    report: dict = {
        "schema": "opensmith-release-ci-trivy-gate/1",
        "mode": "evaluate-only" if ns.reports_dir else "run",
        "lock": lib.rel(lock_path),
        "reports_dir": lib.rel(reports_dir),
        "severity_gate": ns.severity,
        "ignore_unfixed": False,
        "images": [],
    }

    if not lock_path.is_file() or not manifest_path.is_file():
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", "EVIDENCE-MISSING: frozen lock or signed manifest absent; cannot bind Trivy reports")
    lock = lib.load_lock(lock_path)
    lock_errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    if lock_errors:
        report["errors"] = lock_errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL - frozen lock invalid/stale", lock_errors)
    manifest = lib.load_json(manifest_path)
    roles = lib.images_by_role(lock)
    m_images = manifest.get("images") or {}
    exec_errors: list[str] = []
    binding_errors: list[str] = []
    findings_all: list[dict] = []

    if not ns.reports_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        trivy_bin = shutil.which(ns.trivy) or ns.trivy
        if not (Path(trivy_bin).is_file() or shutil.which(ns.trivy)):
            return lib.finish(report, Path(ns.out) if ns.out else None, "TRIVY_EXEC_FAIL",
                              "", f"TRIVY-EXEC-FAIL: trivy executable not found: {ns.trivy}")
        # Best-effort tool/DB version capture (fresh DB metadata for the evidence).
        try:
            vproc = run_trivy(["version", "--format", "json"], trivy_bin, 120)
            if vproc.returncode == 0 and vproc.stdout.strip():
                (out_dir / "trivy-version.json").write_text(vproc.stdout, encoding="utf-8")
                report["trivy_version_json"] = lib.rel(out_dir / "trivy-version.json")
        except Exception as exc:  # noqa: BLE001
            report["trivy_version_error"] = str(exc)
        for role in ("api", "web", "postgres"):
            tar = lib.ROOT / roles[role]["tar"]
            report_path = out_dir / f"{role}.vuln.critical-high.json"
            cmd = [
                "image", "--input", str(tar), "--scanners", "vuln", "--severity", ns.severity,
                "--format", "json", "--output", str(report_path), "--no-progress",
                "--skip-java-db-update", "--timeout", ns.timeout,
            ]
            if ns.skip_db_update:
                cmd.append("--skip-db-update")
            if ns.cache_dir:
                cmd += ["--cache-dir", ns.cache_dir]
            try:
                proc = run_trivy(cmd, trivy_bin, ns.timeout_seconds)
            except Exception as exc:  # noqa: BLE001
                exec_errors.append(f"TRIVY-EXEC-FAIL: {role}: {exc}")
                continue
            if proc.returncode != 0 or not report_path.is_file():
                exec_errors.append(
                    f"TRIVY-EXEC-FAIL: trivy scan failed for {role} rc={proc.returncode}: "
                    f"{(proc.stderr or proc.stdout).strip()[-600:]}"
                )
                continue
            report.setdefault("commands", []).append({
                "role": role, "cmd": ["trivy"] + cmd, "rc": proc.returncode,
                "stderr_tail": (proc.stderr or "").strip()[-500:],
            })

    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        expected_oci = (m_images.get(role) or {}).get("oci_config_digest")
        report_path = reports_dir / f"{role}.vuln.critical-high.json"
        if not report_path.is_file():
            exec_errors.append(f"TRIVY-EXEC-FAIL: missing report for {role}: {lib.rel(report_path)}")
            continue
        try:
            doc = lib.load_json(report_path)
        except Exception as exc:  # noqa: BLE001
            exec_errors.append(f"TRIVY-EXEC-FAIL: unreadable report for {role}: {exc}")
            continue
        evr = evaluate_report(doc, expected_oci, tag)
        evr.update({"role": role, "tag": tag, "report": lib.rel(report_path), "report_sha256": lib.sha256_file(report_path)})
        report["images"].append(evr)
        if not evr["binding_ok"]:
            binding_errors.append(f"TRIVY-BINDING-FAIL: {role}: {evr['binding_detail']}")
        if ns.expected_trivy_version and evr["trivy_version"] and evr["trivy_version"] != ns.expected_trivy_version:
            binding_errors.append(
                f"TRIVY-BINDING-FAIL: {role}: report Trivy version {evr['trivy_version']} != pinned {ns.expected_trivy_version}"
            )
        for f in evr["findings"]:
            findings_all.append({"role": role, **f})

    totals = {"CRITICAL": 0, "HIGH": 0}
    for img in report["images"]:
        for sev in totals:
            totals[sev] += img["counts"].get(sev, 0)
    report["totals"] = totals
    report["gate_findings"] = totals["CRITICAL"] + totals["HIGH"]
    report["findings"] = findings_all
    report["exec_errors"] = exec_errors
    report["binding_errors"] = binding_errors
    report["errors"] = exec_errors + binding_errors
    report["vuln_gate_pass"] = bool(report["images"]) and report["gate_findings"] == 0 and not exec_errors and not binding_errors

    if exec_errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "TRIVY_EXEC_FAIL",
                          "", f"TRIVY-EXEC-FAIL: {len(exec_errors)} scan/report error(s)", exec_errors + binding_errors)
    if binding_errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "TRIVY_BINDING_FAIL",
                          "", f"TRIVY-BINDING-FAIL: reports are not bound to the frozen images ({len(binding_errors)})", binding_errors)
    if report["gate_findings"] > 0:
        details = [
            f"{f['severity']} {f['vulnerability_id']} pkg={f['package']} installed={f['installed_version']} fixed={f.get('fixed_version')} role={f['role']}"
            for f in findings_all
        ]
        return lib.finish(
            report, Path(ns.out) if ns.out else None, "VULN_GATE_FAIL",
            "",
            f"VULN-GATE-FAIL: {report['gate_findings']} CRITICAL/HIGH finding(s) on frozen final images "
            f"(CRITICAL={totals['CRITICAL']} HIGH={totals['HIGH']}); release blocked",
            details,
        )
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"TRIVY-GATE: PASS - 0 CRITICAL / 0 HIGH on the 3 frozen final images "
        f"(Trivy {ns.expected_trivy_version or 'unpinned'}; mode={report['mode']}; reports={lib.rel(reports_dir)})",
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
