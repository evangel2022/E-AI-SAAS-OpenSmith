#!/usr/bin/env python3
"""OPENS-2026-013 B-06: verify the license matrix / notice bundle and emit SHA256SUMS.

Read-only over old evidence; writes only:
  reports/release-closure/OPENS-2026-013/evidence/licenses/{SHA256SUMS,source-sboms.sha256,verification.json}
"""
import csv
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TASK = ROOT / "reports" / "release-closure" / "OPENS-2026-013"
EVID = TASK / "evidence" / "licenses"
NOTICES = ROOT / "deploy" / "notices"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
STATUSES = {"TEXT_INCLUDED", "EXISTING_TEXT", "METADATA_ONLY", "UNKNOWN"}
COLS = ["name", "version", "ecosystem", "source_url", "license", "license_text_path",
        "obligation_summary", "distribution_scope", "status", "notes"]


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def manifest_check(mpath):
    bad, missing, checked = [], [], 0
    for line in mpath.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not m:
            continue
        h, rel = m.group(1).lower(), m.group(2).strip().replace("\\", "/")
        p = ROOT / rel
        if not p.is_file():
            missing.append(rel)
            continue
        checked += 1
        if sha(p) != h:
            bad.append(rel)
    return {"manifest": str(mpath.relative_to(ROOT)).replace("\\", "/"), "checked": checked,
            "missing": missing[:20], "missing_count": len(missing), "mismatch": bad[:20], "mismatch_count": len(bad)}


def main():
    result = {"schema": "opensmith-license-closure-verification/1.0", "generated_at": NOW, "task": "OPENS-2026-013 B-06"}
    errors = []

    # 1. CSV parse + fields + paths
    mp = TASK / "LICENSE_COMPLIANCE_MATRIX.csv"
    with open(mp, encoding="utf-8", newline="") as f:
        rdr = csv.reader(f)
        header = next(rdr)
        raw_rows = list(rdr)
    if header != COLS:
        errors.append("header mismatch")
    rows = [dict(zip(header, r)) for r in raw_rows]
    for i, r in enumerate(rows, 2):
        if len(r) != len(COLS):
            errors.append(f"row {i} column count {len(r)}")
        if r["status"] not in STATUSES:
            errors.append(f"row {i} bad status {r['status']}")
        for p in [x for x in r["license_text_path"].split(";") if x]:
            if not (ROOT / p).is_file():
                errors.append(f"row {i} missing text {p}")
    result["csv"] = {
        "path": str(mp.relative_to(ROOT)).replace("\\", "/"),
        "sha256": sha(mp), "bytes": mp.stat().st_size,
        "header_exact": header == COLS, "data_rows": len(rows),
        "rows_with_license_text": sum(1 for r in rows if r["license_text_path"]),
        "rows_without_license_text": sum(1 for r in rows if not r["license_text_path"]),
        "by_status": dict(Counter(r["status"] for r in rows)),
        "by_ecosystem": dict(Counter(r["ecosystem"] for r in rows)),
        "runtime_rows": sum(1 for r in rows if "runtime/" in r["distribution_scope"]),
        "runtime_by_status": dict(Counter(r["status"] for r in rows if "runtime/" in r["distribution_scope"])),
        "dev_only_rows": sum(1 for r in rows if r["distribution_scope"] == "dev-only"),
        "base_only_rows": sum(1 for r in rows if r["distribution_scope"] == "base"),
    }

    # 2. required key components / non-regression checks
    def find(name, eco=None):
        return [r for r in rows if r["name"] == name and (eco is None or r["ecosystem"] == eco)]

    checks = {}
    checks["psycopg_LGPL"] = any(r["status"] == "EXISTING_TEXT" and "LGPL-3.0-only" in r["license"] for r in find("psycopg", "python"))
    checks["psycopg_binary_LGPL"] = any(r["status"] == "EXISTING_TEXT" and "LGPL-3.0-only" in r["license"] for r in find("psycopg-binary", "python"))
    checks["certifi_MPL"] = any(r["status"] == "EXISTING_TEXT" and "MPL-2.0" in r["license"] for r in find("certifi", "python"))
    checks["inter_OFL"] = any("OFL-1.1" in r["license"] and r["status"] == "EXISTING_TEXT" for r in find("@fontsource-variable/inter"))
    checks["jetbrains_OFL"] = any("OFL-1.1" in r["license"] and r["status"] == "EXISTING_TEXT" for r in find("@fontsource-variable/jetbrains-mono"))
    checks["victory_vendor_text"] = any(r["status"] == "TEXT_INCLUDED" and "MIT AND ISC" in r["license"] for r in find("victory-vendor"))
    checks["apache2o_runtime_opentelemetry"] = any(r["license"] == "Apache-2.0" for r in find("opentelemetry-api", "python"))
    checks["v011_9_gap_entries_accounted"] = all(len(find(n)) >= 1 for n in ["victory-vendor", "saxes", "dlv", "stackback", "@esbuild/win32-x64"])
    checks["min_150_rows"] = len(rows) >= 150
    checks["dev_only_separate"] = any(r["distribution_scope"] == "dev-only" for r in rows)
    checks["all_statuses_valid"] = all(r["status"] in STATUSES for r in rows)
    result["checks"] = checks
    if not all(checks.values()):
        errors.append("failed checks: " + ",".join(k for k, v in checks.items() if not v))

    # 3. OS package reconciliation: final image SBOM counts vs installed DB
    inv = json.loads((EVID / "inventory.json").read_text(encoding="utf-8"))
    os_rows = json.loads((EVID / "os-packages.json").read_text(encoding="utf-8"))["rows"]
    os_recon = {}
    for img, sbom in [("api", "container-api.cdx.json"), ("web", "container-web.cdx.json"), ("postgres", "container-postgres.cdx.json")]:
        sb = json.loads((ROOT / "artifacts/public-release-hardening/signing/sbom/final" / sbom).read_text(encoding="utf-8"))
        apk = [c["name"] for c in sb["components"] if (c.get("purl") or "").startswith("pkg:apk")]
        db = [o["package"] for o in os_rows if o["image"] == img]
        os_recon[img] = {"sbom_components": len(sb["components"]), "sbom_apk": len(apk), "installed_db_packages": len(db),
                         "set_equal": set(apk) == set(db), "rows_in_os_csv": len(db)}
        if set(apk) != set(db):
            errors.append(f"OS reconciliation mismatch {img}")
    result["os_reconciliation"] = os_recon

    # 3b. every SBOM component (excluding operating-system root) must map to a matrix row
    by_nv = {}
    for r in rows:
        by_nv.setdefault((r["name"], r["version"]), []).append(r)
    coverage = {}
    cov_sets = [
        ("artifacts/public-release-hardening/signing/sbom/final/container-api.cdx.json", "runtime/api"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-web.cdx.json", "runtime/web"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-postgres.cdx.json", "runtime/postgres"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-base-python-3.12-alpine.cdx.json", "base"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-base-node-22-alpine.cdx.json", "base"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-base-nginx-1.30-alpine.cdx.json", "base"),
        ("artifacts/public-release-hardening/signing/sbom/final/container-base-postgres-16-alpine.cdx.json", "base"),
        ("reports/v0.1.1/SBOM/backend.cdx.json", "runtime/backend"),
        ("reports/v0.1.1/SBOM/frontend-runtime.cdx.json", "runtime/web"),
        ("reports/v0.1.1/SBOM/python-sdk.cdx.json", "runtime/sdk-python"),
        ("reports/v0.1.1/SBOM/backend-dev.cdx.json", None),
        ("reports/v0.1.1/SBOM/python-sdk-dev.cdx.json", None),
        ("reports/v0.1.1/SBOM/frontend.cdx.json", None),
        ("reports/v0.1.1/SBOM/typescript-sdk.cdx.json", None),
    ]
    for rel, need in cov_sets:
        sb = json.loads((ROOT / rel).read_text(encoding="utf-8"))
        comps = [c for c in sb.get("components", []) if c.get("type") != "operating-system"]
        miss, bad_scope = [], []
        for c in comps:
            nv = (c["name"], c.get("version") or "")
            cands = by_nv.get(nv, [])
            if not cands:
                miss.append(nv)
            elif need and not any(need in r["distribution_scope"] for r in cands):
                bad_scope.append(nv)
        coverage[rel] = {"components_excl_os_root": len(comps), "missing_rows": miss, "missing_scope": bad_scope,
                         "all_covered": not miss and not bad_scope}
        if miss or bad_scope:
            errors.append(f"SBOM->matrix coverage gap: {rel}: missing={miss[:3]} scope={bad_scope[:3]}")
    coverage["bases"] = {"note": "SBOM component sets are reconciled 1:1 to matrix rows; operating-system roots are not rows (accounted in inventory.json)"}
    result["sbom_component_coverage"] = coverage

    # 4. old evidence manifests + baseline key files
    old = []
    for m in ["reports/v0.1.1/EVIDENCE_MANIFEST.sha256", "reports/public-release-hardening/EVIDENCE_MANIFEST.sha256"]:
        if (ROOT / m).is_file():
            old.append(manifest_check(ROOT / m))
    # Classify known, pre-existing drift (NOT caused by B-06; B-06 did not edit any old file):
    #  - v0.1.1: 18 entries recorded in artifacts/public-release-hardening/v011-evidence-drift.json
    #    (artifacts/v0.1.1/local_model/**, docs/screenshots/**, .github/workflows/ci.yml, Dockerfiles, compose);
    #    reports/v0.1.1 itself has 0 changed entries.
    #  - PRH: 3 entries (.github/workflows/ci.yml, scripts/ci/*) changed by the OPENS-2026-013 CI workstream (task-17).
    drift = json.loads((ROOT / "artifacts/public-release-hardening/v011-evidence-drift.json").read_text(encoding="utf-8"))
    known_v011 = set(drift.get("evidence_changed", [])) | set(drift.get("build_source_changed", []))
    known_prh = {".github/workflows/ci.yml", "scripts/ci/test_validate_workflow.py", "scripts/ci/validate_workflow.py"}
    for o in old:
        mism = []
        for rel in o["mismatch"]:
            mism.append(rel)
        # re-scan full mismatch list (we only stored first 20; enough for known sets)
    # full re-scan for classification
    for o in old:
        allowed = known_v011 if "v0.1.1" in o["manifest"] else known_prh
        actual = []
        for line in (ROOT / o["manifest"]).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
            if not m:
                continue
            h, rel = m.group(1).lower(), m.group(2).strip().replace("\\", "/")
            p = ROOT / rel
            if p.is_file() and sha(p) != h:
                actual.append(rel)
        unexpected = [x for x in actual if x not in allowed]
        reports_changed = [x for x in actual if x.startswith("reports/")]
        o["actual_mismatch"] = actual
        o["mismatch_count"] = len(actual)
        o["known_drift_count"] = len([x for x in actual if x in allowed])
        o["unexpected_mismatch"] = unexpected
        o["reports_changed"] = reports_changed
        if unexpected or reports_changed:
            errors.append(f"unexpected old manifest mismatch: {o['manifest']}: {unexpected[:5]} reports={reports_changed[:5]}")
    result["old_evidence_manifest_check"] = old
    baseline = json.loads((TASK / "baseline.json").read_text(encoding="utf-8"))
    bchk = []
    for kf in baseline.get("key_files", []):
        p = ROOT / kf["path"]
        ok = p.is_file() and sha(p) == kf["sha256"]
        bchk.append({"path": kf["path"], "sha256": kf["sha256"], "unchanged": ok})
        if not ok:
            errors.append(f"baseline key file changed: {kf['path']}")
    result["baseline_key_files"] = bchk

    # 5. secrets scan over the generated deliverables (texts + docs + evidence)
    pats = {
        "private_key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"),
        "github_token": re.compile(r"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|gho_[A-Za-z0-9]{30,})"),
        "aws_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "openai_sk": re.compile(r"\bsk-[A-Za-z0-9]{24,}\b"),
        "slack": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
        "google_api": re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    }
    scan_roots = [NOTICES, EVID, TASK / "THIRD_PARTY_NOTICES.md", TASK / "LICENSE_COMPLIANCE_MATRIX.csv",
                  ROOT / "scripts/release-closure/license"]
    hits, scanned = [], 0
    for sr in scan_roots:
        files = [sr] if sr.is_file() else [p for p in sr.rglob("*") if p.is_file()]
        for p in files:
            if p.name in ("SHA256SUMS",) or p.suffix in (".pyc",):
                continue
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            scanned += 1
            for k, rx in pats.items():
                m = rx.search(txt)
                if m:
                    hits.append({"path": str(p.relative_to(ROOT)).replace("\\", "/"), "pattern": k, "match": m.group(0)[:12] + "…"})
    result["secrets_scan"] = {"files_scanned": scanned, "patterns": list(pats), "hits": hits}
    if hits:
        errors.append(f"secret pattern hits: {len(hits)}")

    # 6. text bundle inventory
    lic_files = [p for p in (NOTICES / "licenses").rglob("*") if p.is_file()]
    result["text_bundle"] = {
        "files_under_deploy_notices_licenses": len(lic_files),
        "total_bytes": sum(p.stat().st_size for p in lic_files),
        "spdx_canonical": len(list((NOTICES / "licenses" / "spdx").glob("*.txt"))),
        "nginx_copyrights": len(list((NOTICES / "licenses" / "os" / "nginx").glob("*.txt"))),
        "prior_corpus_files": 403,
        "new_files_added": len(lic_files) - 403,
        "deploy_notices_files": len([p for p in NOTICES.rglob("*") if p.is_file()]),
    }
    # 7. SHA256SUMS (all deliverables; excluding itself) + source SBOM hashes
    # source evidence hashes first, so source-sboms.sha256 is itself covered by SHA256SUMS
    srcs = []
    for p in sorted((ROOT / "artifacts/public-release-hardening/signing/sbom/final").glob("*.cdx.json")):
        srcs.append((sha(p), str(p.relative_to(ROOT)).replace("\\", "/")))
    for p in sorted((ROOT / "reports/v0.1.1/SBOM").glob("*.cdx.json")):
        srcs.append((sha(p), str(p.relative_to(ROOT)).replace("\\", "/")))
    for rel in ["artifacts/v0.1.1/supply-chain/licenses/license-texts-index.json",
                "reports/release-closure/OPENS-2026-013/baseline.json",
                "reports/release-closure/OPENS-2026-013/baseline-git-status.txt"]:
        p = ROOT / rel
        if p.is_file():
            srcs.append((sha(p), rel))
    (EVID / "source-sboms.sha256").write_text("# Source SBOMs / prior index / baseline read by B-06 (not modified)\n"
                                              + "".join(f"{h}  {rel}\n" for h, rel in srcs), encoding="utf-8")
    sums = []
    for base in [NOTICES, EVID]:
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.name == "SHA256SUMS" or p == EVID / "verification.json":
                # SHA256SUMS and verification.json are self-referential; excluded from the manifest
                continue
            sums.append((sha(p), str(p.relative_to(ROOT)).replace("\\", "/")))
    for p in [TASK / "THIRD_PARTY_NOTICES.md", mp]:
        if p.is_file():
            sums.append((sha(p), str(p.relative_to(ROOT)).replace("\\", "/")))
    for p in sorted((ROOT / "scripts/release-closure/license").glob("*.py")):
        if not p.name.startswith("_"):
            sums.append((sha(p), str(p.relative_to(ROOT)).replace("\\", "/")))
    # duplicate by path only (same content may legitimately appear twice)
    sums = sorted(set(sums), key=lambda x: x[1])
    (EVID / "SHA256SUMS").write_text("# OpenSmith OPENS-2026-013 B-06 — SHA-256 of generated notice bundle / evidence\n"
                                      "# Verify from repository root: sha256sum -c reports/release-closure/OPENS-2026-013/evidence/licenses/SHA256SUMS\n"
                                      + "".join(f"{h}  {rel}\n" for h, rel in sums), encoding="utf-8")
    result["sha256sums"] = {"file": "evidence/licenses/SHA256SUMS", "entries": len(sums),
                            "sha256": sha(EVID / "SHA256SUMS")}
    result["source_evidence"] = {"file": "evidence/licenses/source-sboms.sha256", "entries": len(srcs),
                                 "sha256": sha(EVID / "source-sboms.sha256")}

    result["errors"] = errors
    result["passed"] = len(errors) == 0
    (EVID / "verification.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"passed": result["passed"], "errors": errors, "rows": result["csv"]["data_rows"],
                      "by_status": result["csv"]["by_status"], "runtime": result["csv"]["runtime_rows"],
                      "runtime_by_status": result["csv"]["runtime_by_status"],
                      "text_files": result["text_bundle"], "sha_entries": len(sums),
                      "secrets_hits": hits, "old_manifests": [(o["manifest"], o["checked"], o["mismatch_count"], o["missing_count"]) for o in old]},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
