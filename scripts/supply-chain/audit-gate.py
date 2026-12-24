#!/usr/bin/env python3
"""Enforce the v0.1.1 dependency-audit policy on raw pip-audit/npm-audit JSON.

Policy (v0.1.1):
  * Python: NO known vulnerabilities in backend runtime, backend dev/test,
    Python SDK runtime, Python SDK dev/test closures -> gate fails otherwise.
  * npm shipped dependencies: `npm audit --omit=dev` must report 0 for
    frontend and TypeScript SDK -> gate fails otherwise.
  * npm dev/build-only findings: allowed ONLY for the documented, accepted set
    (vitest/@vitest/mocker/tinypool/jsdom/parse5 in frontend;
    vitest/@vitest/mocker/tinypool/esbuild/vite/vite-node in TS SDK), and only
    when the production audit is clean. Any unexpected package -> gate fails.
  * examples/typescript and tests/e2e: must be 0.
  * Container/OS CVEs: recorded separately (Trivy) and NOT gated here; v0.1.1
    ships with documented base-image residual (see DEPENDENCY_AUDIT.md).

Writes artifacts/v0.1.1/supply-chain/audit-gate.json and exits non-zero on
policy violation.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("AUDIT_OUT", ROOT / "artifacts/v0.1.1/supply-chain"))

ALLOWED_DEV_ONLY = {
    "frontend": {"@vitest/mocker", "jsdom", "parse5", "tinypool", "vitest"},
    "sdks-typescript": {"@vitest/mocker", "esbuild", "tinypool", "vite", "vite-node", "vitest"},
}


def load(rel: str):
    p = OUT / rel
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"__parse_error__": repr(exc)}


def main() -> int:
    problems: list[str] = []
    result: dict = {"schema": "opensmith-audit-gate/1.0", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "policy": "v0.1.1", "checks": [], "problems": problems}

    # --- pip-audit ---------------------------------------------------------
    for name in ("backend-runtime", "backend-dev", "python-sdk-runtime", "python-sdk-dev"):
        data = load(f"pip-audit/{name}.json")
        if data is None:
            problems.append(f"missing pip-audit/{name}.json")
            continue
        if "__parse_error__" in data:
            problems.append(f"pip-audit/{name}.json unreadable: {data['__parse_error__']}")
            continue
        vulns = []
        for dep in data.get("dependencies", []):
            for v in dep.get("vulns", []) or []:
                vulns.append(f"{dep.get('name')}@{dep.get('version')}: {v.get('id')}")
        ok = not vulns
        result["checks"].append({"check": f"pip-audit:{name}", "ok": ok, "dependencies": len(data.get("dependencies", [])), "vulnerabilities": vulns})
        if not ok:
            problems.append(f"pip-audit {name}: {len(vulns)} vulnerability(ies): {', '.join(vulns[:8])}")

    # --- npm prod gates ----------------------------------------------------
    for name in ("frontend-prod", "sdks-typescript-prod"):
        data = load(f"npm-audit/{name}.json")
        if data is None or "metadata" not in data:
            problems.append(f"missing/unreadable npm-audit/{name}.json")
            continue
        v = data["metadata"]["vulnerabilities"]
        ok = v.get("total", 1) == 0
        result["checks"].append({"check": f"npm-audit:{name}", "ok": ok, "vulnerabilities": v})
        if not ok:
            problems.append(f"npm audit --omit=dev {name}: {v}")

    # --- npm full audits: documented dev-only exceptions only --------------
    for name in ("frontend", "sdks-typescript"):
        data = load(f"npm-audit/{name}.json")
        if data is None or "metadata" not in data:
            problems.append(f"missing/unreadable npm-audit/{name}.json")
            continue
        v = data["metadata"]["vulnerabilities"]
        names = set((data.get("vulnerabilities") or {}).keys())
        allowed = ALLOWED_DEV_ONLY[name]
        unexpected = sorted(names - allowed)
        ok = not unexpected
        result["checks"].append({"check": f"npm-audit:{name} (dev-only allowlist)", "ok": ok, "vulnerabilities": v, "packages": sorted(names), "allowed": sorted(allowed), "unexpected": unexpected})
        if unexpected:
            problems.append(f"npm audit {name}: unexpected non-allowlisted packages {unexpected} (prod audit is the primary gate)")

    for name in ("examples-typescript", "tests-e2e"):
        data = load(f"npm-audit/{name}.json")
        if data is None or "metadata" not in data:
            problems.append(f"missing/unreadable npm-audit/{name}.json")
            continue
        v = data["metadata"]["vulnerabilities"]
        ok = v.get("total", 1) == 0
        result["checks"].append({"check": f"npm-audit:{name}", "ok": ok, "vulnerabilities": v})
        if not ok:
            problems.append(f"npm audit {name}: {v}")

    # --- informational: Trivy image counts (not gated) ----------------------
    trivy = {}
    for img in ("opensmith-api-0.1.1", "opensmith-web-0.1.1", "postgres-16-alpine", "nginx-1.27-alpine", "python-3.12-slim", "node-22-alpine"):
        p = OUT / "trivy" / f"{img}.vuln.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        vs = [v for r in d.get("Results", []) for v in (r.get("Vulnerabilities") or [])]
        counts: dict[str, int] = {}
        for v in vs:
            counts[v.get("Severity", "UNKNOWN")] = counts.get(v.get("Severity", "UNKNOWN"), 0) + 1
        trivy[img] = {"total": len(vs), "counts": counts, "gated": False}
    result["trivy_informational"] = {
        "images": trivy,
        "note": "Base-image/OS findings are recorded and accepted with reservations for v0.1.1; see reports/v0.1.1/DEPENDENCY_AUDIT.md. Not a pass/fail gate.",
    }

    result["ok"] = not problems
    out = OUT / "audit-gate.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"audit gate: {'PASS' if result['ok'] else 'FAIL'} -> {out}")
    for c in result["checks"]:
        print(f"  {'OK  ' if c['ok'] else 'FAIL'} {c['check']}")
    for p in problems:
        print(f"  PROBLEM: {p}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
