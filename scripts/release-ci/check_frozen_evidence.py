#!/usr/bin/env python3
"""Fail-closed precondition: the frozen signed release evidence must be present.

The signed release manifest, image tars, SBOMs and signature bundles live under
``artifacts/public-release-hardening/signing/`` (git-ignored).  A clean GitHub
Actions checkout does NOT contain them; this script turns that into an explicit
``EVIDENCE-MISSING`` failure (exit 3) instead of a misleading tool traceback or,
worse, a skipped gate.  Provisioning the frozen evidence on the runner is a
documented release condition (see reports/release-closure/OPENS-2026-013/CI_SUPPLY_CHAIN_AUDIT.md).

Usage:
  python scripts/release-ci/check_frozen_evidence.py \
      --evidence-root artifacts/public-release-hardening/signing \
      --out reports/release-closure/OPENS-2026-013/evidence/ci/release-gate/frozen-evidence.json
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Check frozen signed release evidence is present (fail-closed)")
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()
    root = Path(ns.evidence_root)
    if not root.is_absolute():
        root = lib.ROOT / root
    result = lib.check_frozen_evidence(root)
    result["schema"] = "opensmith-release-ci-frozen-evidence/1"
    result["generated_at"] = lib.utc_now()
    # A helper file: list the missing set for the failure summary.
    missing = [m["path"] for m in result["missing"]]
    if result["ok"]:
        code = lib.finish(
            result, Path(ns.out) if ns.out else None, None,
            f"FROZEN-EVIDENCE: PASS - {len(result['present'])} required files present under {result['evidence_root']}",
            "",
        )
        return code
    result["error_code"] = "EVIDENCE-MISSING"
    return lib.finish(
        result, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
        "",
        f"EVIDENCE-MISSING: {len(missing)} required frozen release file(s) absent under {result['evidence_root']}; "
        "this clean checkout cannot run the signed release gate. Restore the frozen signing bundle on the runner "
        "(authorized evidence provisioning) - do NOT rebuild/re-sign to make this pass.",
        missing,
    )


if __name__ == "__main__":
    raise SystemExit(main())
