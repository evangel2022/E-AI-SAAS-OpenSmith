#!/usr/bin/env python3
"""Static validation of .github/workflows/ci.yml and .github/dependabot.yml.

Not a GitHub Actions runner/schema validator (actionlint is not available here):
  * PyYAML parse of workflow + dependabot + deploy/images.lock;
  * job/step structure, permissions, no publish/push/release/secret usage;
  * every repo-relative path referenced in `run` blocks exists;
  * npm script names referenced via `npm run <x>` exist in the relevant package;
  * local helper scripts referenced exist and are executable/bash-parseable
    separately (see CI_VALIDATION_REPORT.md).
Writes artifacts/v0.1.1/supply-chain/ci-static-validation.json.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts/v0.1.1/supply-chain/ci-static-validation.json"
WORKFLOW = ROOT / ".github/workflows/ci.yml"
DEPENDABOT = ROOT / ".github/dependabot.yml"
LOCK = ROOT / "deploy/images.lock"

PATH_RE = re.compile(r"(?<![\w/.-])((?:\.github|backend|frontend|sdks|tests|scripts|examples|deploy|reports|docs|artifacts)/[A-Za-z0-9_./*@-]+)")
NPM_RUN_RE = re.compile(r"npm run ([A-Za-z0-9:_-]+)")
WORKDIR_RE = re.compile(r"working-directory:\s*([^\s]+)")


def main() -> int:
    result: dict = {"schema": "opensmith-ci-static-validation/1.0", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "checks": [], "errors": [], "warnings": []}
    errors: list[str] = result["errors"]
    warnings: list[str] = result["warnings"]
    checks: list[dict] = result["checks"]

    def check(name: str, ok: bool, detail="") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    # --- YAML syntax -------------------------------------------------------
    try:
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        check("ci.yml YAML parses", isinstance(wf, dict))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ci.yml YAML parse failed: {exc}")
        wf = {}
    try:
        dep = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
        check("dependabot.yml YAML parses", isinstance(dep, dict) and dep.get("version") == 2)
    except Exception as exc:  # noqa: BLE001
        dep = {}
        errors.append(f"dependabot.yml parse failed: {exc}")
    try:
        lock = yaml.safe_load(LOCK.read_text(encoding="utf-8"))
        check("deploy/images.lock YAML parses", isinstance(lock, dict) and "release_images" in lock)
    except Exception as exc:  # noqa: BLE001
        lock = {}
        errors.append(f"deploy/images.lock parse failed: {exc}")

    # PyYAML implements YAML 1.1, where unquoted `on:` becomes boolean True.
    on = wf.get("on", wf.get(True))
    check("workflow has on trigger (YAML 1.1: parsed as key True by PyYAML; GitHub reads as 'on')", isinstance(on, (dict, list)))
    check("workflow has permissions contents: read", (wf.get("permissions") or {}).get("contents") == "read", str(wf.get("permissions")))
    check("workflow has no write permissions", all(v == "read" for v in (wf.get("permissions") or {}).values()) and "write" not in json.dumps(wf.get("permissions") or {}))
    jobs = wf.get("jobs") or {}
    check("workflow declares jobs", isinstance(jobs, dict) and len(jobs) >= 8, f"jobs={list(jobs)}")
    expected_jobs = {"backend", "otlp", "frontend", "python-sdk", "typescript-sdk", "compose-config", "supply-chain", "compose-e2e", "linux-basic"}
    check("expected v0.1.1 jobs present", expected_jobs.issubset(set(jobs)), f"missing={sorted(expected_jobs - set(jobs))}")

    # --- no publish/secret/write patterns ----------------------------------
    raw = WORKFLOW.read_text(encoding="utf-8")
    forbidden = re.findall(r"\b(?:npm publish|twine upload|docker push|gh release|git push|git tag|secrets\.[A-Za-z_]+|permissions:\s*write|contents:\s*write|id-token:\s*write)\b", raw)
    check("no publish/push/tag/release steps, no secrets.* usage, no write permission", not forbidden, f"found={forbidden}")
    check("no docker/login-action or registry login", "docker/login-action" not in raw and "registry login" not in raw.lower())

    # --- step structure + path/command references ---------------------------
    step_count = 0
    path_refs: list[dict] = []
    npm_runs: list[dict] = []
    for jid, job in jobs.items():
        if not isinstance(job, dict):
            errors.append(f"job {jid} is not a mapping")
            continue
        check(f"job {jid} has runs-on", bool(job.get("runs-on")), str(job.get("runs-on")))
        steps = job.get("steps") or []
        if not steps:
            errors.append(f"job {jid} has no steps")
        for i, st in enumerate(steps):
            step_count += 1
            if "uses" not in st and "run" not in st:
                errors.append(f"{jid} step {i}: neither uses nor run")
            run = st.get("run") or ""
            # repo-relative path mentions; ignore URL fragments and wildcard-only patterns
            for m in PATH_RE.findall(run):
                p = m.rstrip(".,);:`\"'")
                if any(ch in p for ch in "*?") or p.startswith("artifacts/"):
                    continue
                exists = (ROOT / p).exists()
                resolved = p
                if not exists:
                    for base in ("backend", "frontend", "sdks/typescript", "tests/e2e"):
                        if (ROOT / base / p).exists():
                            exists = True
                            resolved = f"{base}/{p}"
                            break
                path_refs.append({"job": jid, "step": st.get("name", ""), "path": p, "resolved": resolved, "exists": exists})
                if not exists:
                    errors.append(f"{jid} step {st.get('name')}: referenced path missing: {p}")
            for script in NPM_RUN_RE.findall(run):
                npm_runs.append({"job": jid, "step": st.get("name", ""), "script": script})
            if "npm run build --prefix sdks/typescript" in run:
                pass
    result["step_count"] = step_count
    result["path_references"] = path_refs

    # npm scripts referenced: map to package (frontend when job frontend, sdks/typescript when typescript-sdk or inline)
    for nr in npm_runs:
        job = nr["job"]
        if job == "frontend":
            pkg = ROOT / "frontend/package.json"
        elif job == "typescript-sdk":
            pkg = ROOT / "sdks/typescript/package.json"
        else:
            pkg = None
        if pkg:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
            ok = nr["script"] in scripts
            nr["package"] = str(pkg.relative_to(ROOT))
            nr["ok"] = ok
            check(f"npm script {nr['script']} in {nr['package']}", ok, str(sorted(scripts)))
    check("supply-chain job builds opensmith images", "docker build -t opensmith-api:0.1.1 backend" in raw and "docker build -t opensmith-web:0.1.1 frontend" in raw)
    check("supply-chain job runs finalize + audit gate", "audit-gate.py" in raw and "finalize_sbom.py" in raw)
    check("compose-e2e bootstraps via script and runs existing QA scripts", all(x in raw for x in ["ci-bootstrap.py", "tests/qa/smoke_contract.py", "tests/qa/security.py", "tests/qa/e2e_otlp.py", "tests/qa/e2e_python_sdk.py", "tests/qa/e2e_typescript_sdk.py", "tests/qa/e2e_example.py", "tests/qa/seed_ui.py", "specs/acceptance.spec.ts"]))
    check("linux-basic uses quickstart.sh", "bash scripts/quickstart.sh" in raw)
    check("OTLP job runs backend test_otlp.py", "pytest tests/test_otlp.py" in raw)

    # --- dependabot ---------------------------------------------------------
    ecosystems = [u.get("package-ecosystem") for u in (dep.get("updates") or [])]
    dirs = [u.get("directory") for u in (dep.get("updates") or [])]
    check("dependabot covers pip/npm/docker/github-actions", {"pip", "npm", "docker", "github-actions"}.issubset(set(ecosystems)), str(ecosystems))
    missing_dirs = [d for d in dirs if d and d != "/" and not (ROOT / d.lstrip("/")).exists()]
    check("dependabot directories exist", not missing_dirs, f"missing={missing_dirs}")

    result["ok"] = not errors
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"CI static validation: {'PASS' if result['ok'] else 'FAIL'} ({len(checks)} checks, {step_count} steps, {len(path_refs)} path refs)")
    for e in errors:
        print("  ERROR:", e, file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
