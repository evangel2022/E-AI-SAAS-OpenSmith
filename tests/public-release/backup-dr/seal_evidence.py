#!/usr/bin/env python3
"""Recompute artifacts/public-release-hardening/backup-dr/sha256sums.txt.

Used after adding non-drill evidence (e.g. windows-acl-check.json) or re-running
the vault unit tests, so the evidence hash manifest covers every file in the
backup-dr evidence directory. Run inside WSL/Linux:

  wsl -d Ubuntu-20.04 -- python3 tests/public-release/backup-dr/seal_evidence.py

Prints the hashes of the main evidence files and exits non-zero if any file
listed in sha256sums.txt is missing/mismatched after writing (self-check).
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ART = ROOT / "artifacts" / "public-release-hardening" / "backup-dr"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    if not ART.is_dir():
        sys.stderr.write("evidence dir not found: %s\n" % ART)
        return 2
    lines = []
    for p in sorted(ART.rglob("*")):
        if p.is_file() and p.name != "sha256sums.txt":
            lines.append("%s  %s" % (sha256(p), p.relative_to(ART).as_posix()))
    (ART / "sha256sums.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # self-check: every listed file still matches
    bad = []
    listed = 0
    for line in (ART / "sha256sums.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        want, name = line.split("  ", 1)
        listed += 1
        p = ART / name
        if not p.is_file() or sha256(p) != want:
            bad.append(name)
    print("sealed %d evidence files under %s" % (listed, ART))
    for name in ("drill-results.json", "vault-unit-results.json", "secret-scan.json", "windows-acl-check.json",
                 "backups/backup-A.osmbackup", "backups/backup-B.rotated.osmbackup",
                 "offsite-manifest.json", "offsite-retention-manifest.json", "run-console.log"):
        p = ART / name
        if p.is_file():
            print("  %s  %s" % (sha256(p), name))
    if bad:
        print("FAIL: hash mismatch/missing: %s" % ", ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
