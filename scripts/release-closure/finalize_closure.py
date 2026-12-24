"""Finalize OPENS-2026-013 archive: git audit, evidence index, manifest, hashes, read-only.

Append-only: writes only under reports/release-closure/OPENS-2026-013/.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "reports" / "release-closure" / "OPENS-2026-013"
EV = DIR / "evidence"
MAN = DIR / "evidence-manifest.sha256"
MANH = DIR / "evidence-manifest.sha256.sha256"
IDX = DIR / "EVIDENCE_INDEX.csv"

SOURCE_GLOBS = [".github/workflows/ci.yml"]
SOURCE_DIRS = ["scripts/ci", "scripts/release-ci", "tests/release-closure", "scripts/release-closure", "deploy/notices"]
EXCLUDE_SUFFIX = (".pyc",)
EXCLUDE_PARTS = ("__pycache__", ".pytest_cache", ".tmp")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for b in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def included(p: Path) -> bool:
    s = p.as_posix()
    if any(x in s for x in EXCLUDE_PARTS):
        return False
    if p.name in ("evidence-manifest.sha256", "evidence-manifest.sha256.sha256", "EVIDENCE_INDEX.csv"):
        if p.parent == DIR:
            return False
    return True


def collect() -> list[str]:
    files: set[str] = set()
    for p in DIR.rglob("*"):
        if p.is_file() and included(p):
            files.add(p.relative_to(ROOT).as_posix())
    for g in SOURCE_GLOBS:
        p = ROOT / g
        if p.is_file():
            files.add(g)
    for d in SOURCE_DIRS:
        b = ROOT / d
        if b.exists():
            for p in b.rglob("*"):
                if p.is_file() and p.suffix not in EXCLUDE_SUFFIX and included(p):
                    files.add(p.relative_to(ROOT).as_posix())
    return sorted(files)


def git(args: list[str]) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    except Exception as e:  # noqa: BLE001
        return f"ERR: {e}"


def main() -> int:
    # 1) final git audit evidence
    gdir = EV / "git"
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / "git-status-final.txt").write_text(git(["status", "--short"]), encoding="utf-8")
    (gdir / "git-status-porcelain-v2.txt").write_text(git(["status", "--porcelain=v2"]), encoding="utf-8")
    (gdir / "git-remote.txt").write_text(git(["remote", "-v"]), encoding="utf-8")
    (gdir / "git-branch.txt").write_text(git(["branch", "--show-current"]), encoding="utf-8")
    (gdir / "git-head.txt").write_text(git(["rev-parse", "--verify", "HEAD"]) or "UNBORN/no commits\n", encoding="utf-8")
    (gdir / "git-tags.txt").write_text(git(["tag"]) or "(no tags)\n", encoding="utf-8")
    (gdir / "git-log.txt").write_text(git(["log", "--oneline", "-5"]) or "(no commits)\n", encoding="utf-8")
    baseline = json.loads((DIR / "baseline.json").read_text(encoding="utf-8-sig"))
    bt = time.mktime(time.strptime(baseline["captured_at"][:19], "%Y-%m-%dT%H:%M:%S"))
    changed: list[tuple[str, float, int]] = []
    skip_dirs = {".git", ".tmp", "node_modules", ".venv", "artifacts", "__pycache__", ".pytest_cache", "dist", "v0.1.1", "public-release-hardening", "screenshots"}
    for dirpath, dirnames, filenames in os.walk(ROOT, topdown=True, onerror=lambda e: None):
        rel_dir = Path(dirpath).relative_to(ROOT).as_posix()
        dirnames[:] = [d for d in dirnames if d not in skip_dirs and not (rel_dir == "reports" and d == "v0.1.1")]
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                rel = p.relative_to(ROOT).as_posix()
                mt = p.stat().st_mtime
                sz = p.stat().st_size
            except OSError:
                continue
            if mt >= bt - 2:
                changed.append((rel, mt, sz))
    changed.sort()
    (gdir / "changed-files-since-baseline.tsv").write_text("path\tmtime_epoch\tsize\n" + "".join(f"{r}\t{mt:.0f}\t{sz}\n" for r, mt, sz in changed), encoding="utf-8")
    print(f"git evidence: changed/new since baseline={len(changed)}")

    # 2) manifest
    entries = collect()
    lines = [
        "# OPENS-2026-013 OpenSmith v0.1.1 Final Release Closure & Pre-Push Audit — evidence manifest",
        "# Append-only archive; covers new reports/evidence + changed/new source (CI, notices, audit scripts).",
        "# Format: sha256<two spaces>path relative to repository root.",
        "# Excludes private keys, .tmp, artifacts, old reports/evidence, manifest itself and its hash.",
        f"# entries: {len(entries)}",
        "",
    ]
    rows = {}
    for rel in entries:
        p = ROOT / rel
        h = sha(p)
        lines.append(f"{h}  {rel}")
        rows[rel] = {"sha256": h, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
    MAN.write_text("\n".join(lines) + "\n", encoding="utf-8")
    man_sha = sha(MAN)
    MANH.write_text(f"{man_sha}  evidence-manifest.sha256\n", encoding="utf-8")
    print(f"manifest: entries={len(entries)} sha256={man_sha}")

    # 3) index (covers task reports/evidence; not manifest files)
    status_by_report = {
        "FINAL_ACCEPTANCE_REPORT.md": ("PASS_WITH_RESERVATIONS", "lead synthesis"),
        "RELEASE_READINESS.md": ("PASS_WITH_RESERVATIONS; public release NO_GO", "lead readiness"),
        "SECURITY_AND_SUPPLY_CHAIN_AUDIT.md": ("PASS_WITH_RESERVATIONS", "lead audit"),
        "TRIVY_SCAN_REPORT.md": ("PASS_WITH_RESERVATIONS; B-05 OPEN", "docker run aquasec/trivy:latest image --skip-db-update"),
        "CI_SUPPLY_CHAIN_AUDIT.md": ("PASS_WITH_RESERVATIONS; remote NOT_RUN", "scripts/ci/validate_workflow.py; tests/release-closure/ci"),
        "EVIDENCE_INTEGRITY_REPORT.md": ("PASS_WITH_RESERVATIONS; 14 IRRECOVERABLE", "scripts/release-closure sha256 audit"),
        "REKOR_KEY_ISOLATION_REVIEW.md": ("PASS_WITH_RESERVATIONS (test key quarantined)", "Rekor API + cosign verify-release"),
        "THIRD_PARTY_NOTICES.md": ("PASS_WITH_RESERVATIONS; legal NOT APPROVED", "scripts/release-closure/license/verify_licenses.py"),
        "LICENSE_COMPLIANCE_MATRIX.csv": ("PASS_WITH_RESERVATIONS", "scripts/release-closure/license/build_matrix.py"),
        "IMAGE_DIGEST_LOCK.md": ("PASS", "docker image inspect vs deploy/images.public-release.lock"),
        "REGRESSION_RESULTS.md": ("PASS_WITH_RESERVATIONS", "smoke + verify-release + PRH historical"),
        "BLOCKER_REGISTER.md": ("PASS_WITH_RESERVATIONS", "lead synthesis"),
        "GIT_WORKTREE_AUDIT.md": ("PASS_WITH_RESERVATIONS", "git status/remote/branch"),
        "PRE_PUSH_REVIEW_CHECKLIST.md": ("READY_FOR_USER_PRE_PUSH_REVIEW", "lead checklist"),
        "execution-log.md": ("PASS", "commands/evidence timeline"),
        "baseline.json": ("PASS", "pre-write baseline capture"),
        "baseline-git-status.txt": ("PASS", "git status --short"),
    }
    def meta(rel: str):
        name = Path(rel).name
        if rel.startswith("reports/release-closure/OPENS-2026-013/") and name in status_by_report and Path(rel).parent == DIR:
            st, cmd = status_by_report[name]
            return st, cmd
        if rel.startswith("evidence/trivy/"):
            return "PASS (available DB); B-05 OPEN", "docker run aquasec/trivy:latest image --skip-db-update"
        if rel.startswith("evidence/trivy-db/"):
            return "OPEN / BLOCKED (network)", "GHCR manifest + ranged fetch attempt"
        if rel.startswith("evidence/rekor/"):
            return "PASS_WITH_RESERVATIONS", "Rekor API GET /api/v1/log/entries; cosign verify-blob"
        if rel.startswith("evidence/licenses/"):
            return "PASS_WITH_RESERVATIONS", "scripts/release-closure/license/*.py"
        if rel.startswith("evidence/ci/"):
            return "PASS_WITH_RESERVATIONS (local); remote NOT_RUN", "validate_workflow.py; release-ci tests; actionlint"
        if rel.startswith("evidence/evidence-integrity/"):
            return "PASS_WITH_RESERVATIONS / IRRECOVERABLE", "sha256 audit over v0.1.1 manifest"
        if rel.startswith("evidence/signing/"):
            return "PASS", "scripts/public-release/signing/verify-release.ps1 -CheckDocker"
        if rel.startswith("evidence/smoke/"):
            return "PASS", "read-only + authenticated read HTTP smoke; psql counts"
        if rel.startswith("evidence/secrets/"):
            return "PASS", "scripts/release-closure/audit_secrets.py"
        if rel.startswith("evidence/git/"):
            return "PASS_WITH_RESERVATIONS", "git status/remote/diff/stat; mtime audit"
        if rel.startswith("evidence/image-lock/"):
            return "PASS", "docker image inspect"
        if rel.startswith("evidence/config/"):
            return "PASS", "docker compose config --quiet"
        if rel.startswith("scripts/"):
            return "SOURCE", "new/updated audit/CI/license script"
        if rel.startswith("deploy/notices/"):
            return "PASS_WITH_RESERVATIONS", "notice bundle generated from SBOM/license evidence"
        if rel.startswith(".github/"):
            return "SOURCE (aligned)", "B-10 workflow alignment"
        return "EVIDENCE", "see related report"
    idx_rows = []
    for rel in entries:
        if not rel.startswith("reports/release-closure/OPENS-2026-013/"):
            continue
        st, cmd = meta(rel.replace("reports/release-closure/OPENS-2026-013/", ""))
        m = rows[rel]
        idx_rows.append({
            "path": rel,
            "size": m["size"],
            "sha256": m["sha256"],
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(m["mtime"])),
            "source_command": cmd,
            "related_test_or_gate": st,
            "status": st.split(";")[0].split(" (")[0],
        })
    with IDX.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["path", "size", "sha256", "generated_at_utc", "source_command", "related_test_or_gate", "status"])
        w.writeheader()
        w.writerows(idx_rows)
    print(f"index rows={len(idx_rows)}")

    # 4) readonly protection list (set separately by caller to avoid mutation during hashing)
    ro_list = [r["path"] for r in idx_rows]
    (gdir / "readonly-protection-targets.txt").write_text("\n".join(ro_list) + "\n", encoding="utf-8")
    print("readonly targets listed:", len(ro_list), "— apply read-only flags after this script")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
