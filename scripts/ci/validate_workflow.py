#!/usr/bin/env python3
"""Static release-closure validation of the GitHub Actions CI workflow.

Validates .github/workflows/ci.yml for OPENS-2026-013 (B-10) without a GitHub
runner.  It is a static validator: PASS does NOT mean CI ran; remote execution
remains NOT_RUN/BLOCKED until an authorized push + run is observed.

Checks:
  * YAML parses; triggers; `permissions: contents: read` only; no write
    permissions, no secrets.*, no publish/tag/push/release steps, no registry
    login, no continue-on-error weakening;
  * ALL third-party actions are pinned to verified 40-char commit SHAs from
    scripts/release-ci/pinned_actions.json (with a matching version comment);
    floating tags/branches and unknown actions are rejected;
  * final-release alignment: the workflow targets ONLY the frozen `*-public`
    images via deploy/images.public-release.lock (sha256 pinned in env and
    checked against the real file + tool_pins.json); old non-public tags, old
    base images used as release objects, old supply-chain scripts/SBOM outputs
    and the old deploy/images.lock are rejected; no inline `docker build` /
    `docker pull` / `docker compose build` (all builds go through
    scripts/release-ci/build_final_images.py with its frozen-image guard);
  * pinned tool versions/checksums (cosign/trivy/actionlint) match
    scripts/release-ci/tool_pins.json; the release key pin in verify-release.sh
    and the tracked public key match; the workflow must not override the key
    pin / skip verification checks;
  * required gate jobs + concrete steps exist:
      - release-gate : frozen evidence, lock consistency, load tars, signed
                       release gate (verify-release.sh --check-docker);
      - build-drift  : build-input/base preflight, build final recipes,
                       fail-closed digest drift gate (check_digest_drift.py);
      - supply-chain : pinned Trivy, fail gate on CRITICAL/HIGH (no
                       --ignore-unfixed, no --skip-db-update), SBOM generation,
                       SBOM<->image digest binding;
      - workflow-static : validator + negative tests + release-ci unit tests +
                          pinned actionlint;
  * gate steps in release-gate/build-drift/supply-chain must not be skipped
    with `if:` (only artifact uploads may use `if: always()`);
  * every repo-relative path in `run:` blocks exists, every npm script exists,
    working-directories exist; upload-artifact has name/path/retention.

Usage:
  python scripts/ci/validate_workflow.py
Writes reports/release-closure/OPENS-2026-013/evidence/ci/validation/workflow-static-validation.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
OUT = ROOT / "reports" / "pre-push-audit" / "OPENS-2026-014" / "evidence" / "signature" / "ci" / "validation" / "workflow-static-validation.json"
PINS_PATH = ROOT / "scripts" / "release-ci" / "pinned_actions.json"
TOOLS_PATH = ROOT / "scripts" / "release-ci" / "tool_pins.json"
LOCK_PATH = ROOT / "deploy" / "images.public-release.lock"
VERIFY_SH = ROOT / "scripts" / "public-release" / "signing" / "verify-release.sh"
PUBKEY = ROOT / "deploy" / "release-keys" / "opensmith-release-v0.1.1.pub.pem"
sys.path.insert(0, str(ROOT / "scripts" / "release-ci"))
import public_bundle  # noqa: E402  (OPENS-2026-014 P0-A public clean-checkout bundle pins)

REQUIRED_JOBS = {
    "backend", "otlp", "frontend", "python-sdk", "typescript-sdk", "compose-config",
    "workflow-static", "release-gate", "build-drift", "supply-chain",
    "dependency-audit", "compose-e2e", "linux-basic",
}

COVERAGE: dict[str, list[str]] = {
    "Python Tests": ["backend", "python-sdk"],
    "TypeScript Tests": ["frontend", "typescript-sdk"],
    "Backend Tests": ["backend"],
    "Frontend Build": ["frontend"],
    "SDK Tests": ["python-sdk", "typescript-sdk"],
    "OTLP Tests": ["otlp", "compose-e2e"],
    "Security Tests": ["backend", "compose-e2e"],
    "Docker Build": ["build-drift", "compose-e2e", "linux-basic"],
    "Dependency Audit": ["dependency-audit"],
    "SBOM Generation": ["supply-chain"],
    "Signed Release Gate": ["release-gate"],
    "Digest Drift Gate": ["build-drift"],
    "Final Image Vulnerability Gate": ["supply-chain"],
}

EVIDENCE: list[tuple[str, str, str]] = [
    ("Backend Tests", "backend", "pytest"),
    ("Backend Tests", "backend", "postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"),
    ("Backend Tests", "backend", "TEST_DATABASE_URL"),
    ("Python Tests", "python-sdk", "pip install -e \".[dev]\""),
    ("Python Tests", "python-sdk", "pytest"),
    ("TypeScript Tests", "frontend", "npm run typecheck"),
    ("TypeScript Tests", "frontend", "npm run test:run"),
    ("Frontend Build", "frontend", "npm run build"),
    ("TypeScript Tests", "typescript-sdk", "npm run typecheck"),
    ("TypeScript Tests", "typescript-sdk", "npm test"),
    ("SDK Tests", "typescript-sdk", "npm run build"),
    ("OTLP Tests", "otlp", "pytest tests/test_otlp.py"),
    ("OTLP Tests", "compose-e2e", "tests/qa/e2e_otlp.py"),
    ("Security Tests", "backend", "pytest"),
    ("Security Tests", "compose-e2e", "tests/qa/security.py"),
    ("Security Tests", "compose-e2e", "tests/v011/security_hardening.py"),
    ("Docker Build", "build-drift", "scripts/release-ci/build_final_images.py"),
    ("Docker Build", "build-drift", "scripts/release-ci/check_digest_drift.py"),
    ("Docker Build", "compose-e2e", "scripts/release-ci/build_final_images.py"),
    ("Docker Build", "linux-basic", "scripts/release-ci/build_final_images.py"),
    ("Dependency Audit", "dependency-audit", "scripts/supply-chain/run-audits.sh"),
    ("Dependency Audit", "dependency-audit", "scripts/supply-chain/audit-gate.py"),
    ("SBOM Generation", "supply-chain", "scripts/release-ci/generate_sboms.py"),
    ("SBOM Generation", "supply-chain", "scripts/release-ci/verify_sbom_binding.py"),
    ("Signed Release Gate", "release-gate", "scripts/public-release/signing/verify_public_release.py"),
    ("Signed Release Gate", "release-gate", "scripts/release-ci/install_cosign.sh"),
    ("Signed Release Gate", "release-gate", "--release-dir"),
    ("Digest Drift Gate", "build-drift", "scripts/release-ci/check_digest_drift.py"),
    ("Final Image Vulnerability Gate", "supply-chain", "scripts/release-ci/trivy_gate.py"),
    ("CI workflow static validation", "workflow-static", "scripts/ci/validate_workflow.py"),
]

# Gate command markers; name -> required substring in the job's step text.
GATE_MARKERS: list[tuple[str, str, str]] = [
    ("release-gate", "scripts/release-ci/install_cosign.sh", "release-gate installs pinned cosign"),
    ("release-gate", "scripts/public-release/signing/verify_public_release.py", "release-gate runs the clean-checkout public release verifier (verify_public_release.py)"),
    ("release-gate", "--repo-root .", "release-gate verifies the checked-out repository root (--repo-root .)"),
    ("release-gate", '--release-dir "$PUBLIC_RELEASE_DIR"', "release-gate passes the pinned public bundle path (--release-dir \"$PUBLIC_RELEASE_DIR\")"),
    ("release-gate", "--json-out", "release-gate writes the verification JSON evidence (--json-out)"),
    ("release-gate", "PUBLIC_RELEASE_CI_EVIDENCE_DIR", "release-gate writes evidence under PUBLIC_RELEASE_CI_EVIDENCE_DIR (OPENS-2026-014 signature dir)"),
    ("build-drift", "scripts/release-ci/check_build_inputs.py", "build-drift runs deterministic build-input preflight"),
    ("build-drift", "--check-docker-bases", "build-drift preflights base-image resolution"),
    ("build-drift", "scripts/release-ci/build_final_images.py", "build-drift builds the final recipes via build_final_images.py"),
    ("build-drift", "scripts/release-ci/check_digest_drift.py", "build-drift runs the fail-closed digest-drift gate"),
    ("build-drift", "--expected-lock-sha256", "build-drift pins the frozen lock sha256"),
    ("supply-chain", "scripts/release-ci/install_trivy.sh", "supply-chain installs pinned Trivy"),
    ("supply-chain", "scripts/release-ci/check_frozen_evidence.py", "supply-chain checks frozen evidence (EVIDENCE-MISSING precondition)"),
    ("supply-chain", "scripts/release-ci/trivy_gate.py", "supply-chain runs the Trivy CRITICAL/HIGH fail gate"),
    ("supply-chain", "--expected-trivy-version", "supply-chain pins the Trivy version"),
    ("supply-chain", "scripts/release-ci/generate_sboms.py", "supply-chain generates SBOMs for the final images"),
    ("supply-chain", "scripts/release-ci/verify_sbom_binding.py", "supply-chain verifies SBOM<->image digest binding"),
    ("supply-chain", "--expected-lock-sha256", "supply-chain pins the frozen lock sha256"),
    ("workflow-static", "scripts/ci/validate_workflow.py", "workflow-static runs the workflow validator"),
    ("workflow-static", "scripts/ci/test_validate_workflow.py", "workflow-static runs validator negative mutations"),
    ("workflow-static", "tests/release-closure/ci", "workflow-static runs release-ci gate unit tests"),
    ("workflow-static", "scripts/release-ci/install_actionlint.sh", "workflow-static installs pinned actionlint"),
    ("workflow-static", "actionlint -no-color -oneline .github/workflows/ci.yml", "workflow-static runs actionlint"),
]

FORBIDDEN: dict[str, tuple[str, str]] = {
    "npm publish": (r"\bnpm publish\b", "publish"),
    "twine upload": (r"\btwine upload\b", "publish"),
    "docker push": (r"\bdocker push\b", "registry push"),
    "gh release": (r"\bgh release\b", "release"),
    "git push/tag": (r"\bgit (?:push|tag)\b", "push/tag"),
    "secrets.* usage": (r"\bsecrets\.[A-Za-z_]+", "repository secrets"),
    "write permission": (r"\b(?:contents|id-token|packages|actions|pull-requests):\s*write\b", "write permission"),
    "registry login": (r"docker/login-action|registry login", "registry login"),
    "continue-on-error": (r"continue-on-error:\s*true", "continue-on-error"),
    "pull_request_target": (r"pull_request_target", "pull_request_target"),
    # --- stale release objects / old outputs (B-10) ---
    "stale non-public release tags": (r"opensmith-(?:api|web|postgres):0\.1\.1(?!-public)", "stale tag"),
    "stale nginx:1.27 release/base image": (r"nginx:1\.27", "stale nginx:1.27"),
    "stale python:3.12-slim base image": (r"python:3\.12-slim", "stale python:3.12-slim"),
    "unpinned postgres:16-alpine used as a release object": (r"postgres:16-alpine(?!@sha256:)", "stale postgres:16-alpine"),
    "old supply-chain image scan/SBOM scripts": (r"scripts/supply-chain/(?:scan-images|generate-sboms)\.sh", "old supply-chain script"),
    "old v0.1.1 SBOM output path": (r"reports/v0\.1\.1/SBOM", "old SBOM output"),
    "old v0.1.1 supply-chain evidence path": (r"artifacts/v0\.1\.1/supply-chain", "old supply-chain output"),
    "old release lock deploy/images.lock": (r"deploy/images\.lock\b", "stale lock"),
    "old v0.1.1 artifact names": (r"opensmith-v0\.1\.1-", "old artifact name"),
    # --- inline image builds/pulls (must go through scripts/release-ci with the frozen guard) ---
    "inline docker build/tag/pull/save": (r"\bdocker (?:build|buildx|tag|pull|save)\b", "inline docker image build/pull"),
    "inline docker compose build/pull": (r"\bdocker compose (?:build|pull)\b", "inline compose build/pull"),
    "unguarded compose up --build": (r"docker compose up[^\n]*--build", "compose up --build"),
    # --- weakening the release gates ---
    "release key pin override": (r"OPENSMITH_EXPECTED_KEY_SHA256\s*[:=]", "key pin override"),
    "public key override": (r"OPENSMITH_PUBLIC_KEY\s*[:=]", "public key override"),
    "verifier skip flags": (r"--no-check-(?:source|evidence)", "skipped verification"),
    "Trivy ignore-unfixed": (r"--ignore-unfixed", "ignore-unfixed"),
    "Trivy offline skip-db-update in workflow": (r"--skip-db-update", "skip-db-update"),
    "Trivy severity weakening": (r"--severity\s+(?:MEDIUM|LOW|UNKNOWN)", "weakened severity"),
    # --- OPENS-2026-014 P0-A: clean-checkout public gate only; no old full-evidence gate ---
    "old full-evidence verifier in CI": (r"scripts/public-release/signing/verify-release\.sh", "old full-evidence verifier"),
    "old verifier JSON override (OPENSMITH_VERIFY_JSON)": (r"\bOPENSMITH_VERIFY_JSON\b", "old verifier output override"),
    "tar/artifact precondition (--tars-dir)": (r"--tars-dir(?![\w-])", "tar/artifact precondition"),
    "local Docker check flag (--check-docker) in workflow": (r"--check-docker(?![\w-])", "docker check flag"),
    "cosign binary override (OPENSMITH_COSIGN_CMD)": (r"\bOPENSMITH_COSIGN_CMD\b", "cosign override"),
}

PATH_RE = re.compile(r"(?<![\w/.-])((?:\.github|backend|frontend|sdks|tests|scripts|examples|deploy|reports|docs|artifacts)/[A-Za-z0-9_./*@-]+)")
NPM_RUN_RE = re.compile(r"npm run ([A-Za-z0-9:_-]+)")
NPM_TEST_RE = re.compile(r"\bnpm test\b")
WORKFLOW_SKIP_DIRS = {"artifacts/", "reports/", "docs/"}  # outputs, not inputs; checked separately
USES_LINE_RE = re.compile(r"^\s*-\s*uses:\s*(\S+)(.*)$")


def sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    global WORKFLOW, OUT
    ap = argparse.ArgumentParser(description="Static release-closure validation of .github/workflows/ci.yml")
    ap.add_argument("--workflow", default=None, help="workflow file to validate (default: repository ci.yml)")
    ap.add_argument("--out", default=None, help="output JSON path (default: OPENS-2026-013 evidence dir)")
    ns = ap.parse_args()
    if ns.workflow:
        WORKFLOW = Path(ns.workflow).resolve()
    if ns.out:
        OUT = Path(ns.out).resolve()

    pins_doc = json.loads(PINS_PATH.read_text(encoding="utf-8"))
    pins: dict[str, dict] = pins_doc["actions"]
    tools_doc = json.loads(TOOLS_PATH.read_text(encoding="utf-8"))
    tools: dict[str, dict] = tools_doc["tools"]
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    result: dict = {"schema": "opensmith-ci-workflow-validation/1.1", "generated_at": generated,
                    "workflow": ".github/workflows/ci.yml", "checks": [], "coverage": {},
                    "actions": [], "warnings": [], "errors": [], "ok": False}
    errors: list[str] = result["errors"]
    warnings: list[str] = result["warnings"]
    checks: list[dict] = result["checks"]

    def check(cid: str, name: str, ok: bool, detail: str = "", *, required: bool = True) -> bool:
        checks.append({"id": cid, "name": name, "ok": bool(ok), "required": required, "detail": str(detail)[:1400]})
        if not ok and required:
            errors.append(f"{cid} {name}: {detail}")
        return bool(ok)

    raw = WORKFLOW.read_text(encoding="utf-8")
    try:
        wf = yaml.safe_load(raw)
        check("W01", "ci.yml parses as YAML", isinstance(wf, dict), type(wf).__name__)
    except Exception as exc:  # noqa: BLE001
        check("W01", "ci.yml parses as YAML", False, str(exc))
        wf = {}
    if not isinstance(wf, dict):
        wf = {}
    on = wf.get("on", wf.get(True))
    triggers = set(on.keys()) if isinstance(on, dict) else set(on or [])
    check("W02", "triggers include push/main, pull_request, workflow_dispatch",
          {"push", "pull_request", "workflow_dispatch"}.issubset(triggers), f"triggers={sorted(triggers)}")
    push = (on or {}).get("push") if isinstance(on, dict) else None
    check("W03", "push trigger is scoped to main", isinstance(push, dict) and push.get("branches") == ["main"], str(push))
    perms = wf.get("permissions")
    check("W04", "workflow permissions are exactly contents: read", perms == {"contents": "read"}, str(perms))
    check("W05", "no write permissions anywhere (workflow or job level)",
          "write" not in json.dumps(wf.get("permissions") or {}) and
          all("permissions" not in j or j.get("permissions") == {"contents": "read"} for j in (wf.get("jobs") or {}).values()),
          "checked workflow + job permissions")
    check("W06", "concurrency configured", isinstance(wf.get("concurrency"), dict), str(wf.get("concurrency")))
    env = wf.get("env") or {}
    check("W07", "pinned runtime versions (Python 3.12, Node 22)",
          env.get("PYTHON_VERSION") == "3.12" and env.get("NODE_VERSION") == "22", str({k: env.get(k) for k in ("PYTHON_VERSION", "NODE_VERSION")}))

    jobs = wf.get("jobs") or {}
    check("W08", "jobs declared", isinstance(jobs, dict) and len(jobs) >= len(REQUIRED_JOBS), f"jobs={sorted(jobs)}")
    check("W09", "required gate jobs present (incl. release-gate, build-drift, supply-chain, workflow-static)",
          REQUIRED_JOBS.issubset(set(jobs)), f"missing={sorted(REQUIRED_JOBS - set(jobs))}")

    # ---- forbidden patterns (no publish / secret use / stale release objects / weakening) ----
    for label, (pat, _kind) in FORBIDDEN.items():
        found = re.findall(pat, raw)
        check(f"W10-{label}", f"no {label} in workflow", not found, f"found={found[:5]}")

    # ---- action pins: verified full 40-char SHAs, matching version comments ----
    uses: list[dict] = []
    for jid, job in jobs.items():
        for st in (job.get("steps") or []):
            if "uses" in st:
                uses.append({"job": jid, "step": st.get("name", ""), "uses": st["uses"]})
    result["actions"] = uses
    bad_actions = []
    bad_sha = []
    for u in uses:
        ref = u["uses"]
        if "@" not in ref:
            bad_actions.append(ref)
            continue
        repo, rev = ref.rsplit("@", 1)
        pin = pins.get(repo)
        if pin is None:
            bad_actions.append(ref)
        elif rev != pin["sha"] or not re.fullmatch(r"[0-9a-f]{40}", rev):
            bad_sha.append({"uses": ref, "expected": pin["sha"], "version": pin["version"], "job": u["job"]})
    check("W11", "only allow-listed official actions at pinned 40-char commit SHAs (pinned_actions.json)",
          not bad_actions, f"unexpected={bad_actions}")
    check("W12", "every action reference uses its verified full 40-char commit SHA (no floating tag/branch/SHA drift)",
          not bad_sha, f"mismatched={bad_sha}")
    # version comment on each uses line
    uses_lines = [m.group(1) + " || " + m.group(2).strip() for m in (USES_LINE_RE.match(line) for line in raw.splitlines()) if m]
    comment_bad = []
    for entry in uses_lines:
        ref, comment = entry.split(" || ", 1)
        repo = ref.rsplit("@", 1)[0]
        pin = pins.get(repo)
        if pin is None:
            continue
        if f"# {pin['version']}" not in comment:
            comment_bad.append({"uses": ref, "expected_comment": f"# {pin['version']}", "got": comment})
    check("W13", "every action use carries a '# <verified version>' comment", not comment_bad, f"bad_comments={comment_bad}")
    # all pinned actions used; no unused/missing mapping (informational inventory)
    used_repos = {u["uses"].rsplit("@", 1)[0] for u in uses}
    result["action_inventory"] = [
        {"action": repo, "version": p["version"], "sha": p["sha"], "source_url": p["source_url"],
         "tag_object_type": p.get("tag_object_type"), "commit_date": p.get("commit_date"),
         "used": repo in used_repos, "uses_count": sum(1 for u in uses if u["uses"].rsplit("@", 1)[0] == repo)}
        for repo, p in pins.items()
    ]
    check("W14", "all pinned actions are used by the workflow (no stale pin entries)",
          all(p["used"] for p in result["action_inventory"]), str([p["action"] for p in result["action_inventory"] if not p["used"]]))
    for jid, job in jobs.items():
        for st in (job.get("steps") or []):
            if st.get("uses", "").startswith("actions/upload-artifact@"):
                ok = bool(st.get("with", {}).get("name")) and bool(st.get("with", {}).get("path")) and bool(st.get("with", {}).get("retention-days"))
                check(f"W15-{jid}", f"upload-artifact in {jid} has name/path/retention", ok, str(st.get("with", {})))

    # ---- pinned CI tools + frozen release references in env ----
    pin_errors = []
    for tool, spec in tools.items():
        key = tool.upper()
        if env.get(f"{key}_VERSION") != spec["version"]:
            pin_errors.append(f"{key}_VERSION={env.get(f'{key}_VERSION')!r} expected={spec['version']!r}")
        if env.get(f"{key}_SHA256") != spec["sha256"]:
            pin_errors.append(f"{key}_SHA256={env.get(f'{key}_SHA256')!r} expected={spec['sha256']!r} (tool pin mismatch)")
        inst = ROOT / spec["installer"]
        if not inst.is_file():
            pin_errors.append(f"installer missing: {spec['installer']}")
        elif spec["sha256"] not in inst.read_text(encoding="utf-8"):
            pin_errors.append(f"installer {spec['installer']} does not carry pinned sha256 {spec['sha256']}")
    check("W16", "pinned cosign/trivy/actionlint versions+checksums match tool_pins.json and installers",
          not pin_errors, "; ".join(pin_errors))
    lock_errs = []
    if env.get("RELEASE_LOCK") != tools_doc["release_lock"]["path"]:
        lock_errs.append(f"RELEASE_LOCK={env.get('RELEASE_LOCK')!r} expected={tools_doc['release_lock']['path']!r} (stale lock path)")
    actual_lock_sha = sha256_file(LOCK_PATH) if LOCK_PATH.is_file() else None
    if not LOCK_PATH.is_file():
        lock_errs.append("frozen lock file missing")
    else:
        if env.get("RELEASE_LOCK_SHA256") != tools_doc["release_lock"]["sha256"]:
            lock_errs.append(f"RELEASE_LOCK_SHA256={env.get('RELEASE_LOCK_SHA256')!r} expected={tools_doc['release_lock']['sha256']!r} (LOCK-DIGEST-DRIFT: stale lock pin)")
        if actual_lock_sha != tools_doc["release_lock"]["sha256"]:
            lock_errs.append(f"LOCK-DIGEST-DRIFT: {tools_doc['release_lock']['path']} sha256={actual_lock_sha} != pinned {tools_doc['release_lock']['sha256']}; authorized re-freeze must update lock+tool_pins+workflow together")
    if env.get("RELEASE_EVIDENCE_DIR") != "artifacts/public-release-hardening/signing":
        lock_errs.append(f"RELEASE_EVIDENCE_DIR={env.get('RELEASE_EVIDENCE_DIR')!r} is not the frozen signing bundle")
    if env.get("CI_EVIDENCE_DIR") != "reports/release-closure/OPENS-2026-013/evidence/ci":
        lock_errs.append(f"CI_EVIDENCE_DIR={env.get('CI_EVIDENCE_DIR')!r} is not the OPENS-2026-013 CI evidence dir")
    check("W17", "frozen lock path/sha256 and evidence dirs pinned and current (stale lock/digest rejected)",
          not lock_errs, "; ".join(lock_errs))
    result["frozen_references"] = {
        "lock": env.get("RELEASE_LOCK"), "lock_sha256": env.get("RELEASE_LOCK_SHA256"),
        "actual_lock_sha256": actual_lock_sha, "evidence_dir": env.get("RELEASE_EVIDENCE_DIR"),
        "ci_evidence_dir": env.get("CI_EVIDENCE_DIR"),
        "expected_tags": ["opensmith-api:0.1.1-public", "opensmith-web:0.1.1-public", "opensmith-postgres:0.1.1-public"],
    }

    # ---- OPENS-2026-014 P0-A: public clean-checkout release bundle pins -----
    public_pins = tools_doc.get("public_release") or {}
    pub_errs = []
    if not public_pins:
        pub_errs.append("tool_pins.public_release block missing")
    else:
        if env.get("PUBLIC_RELEASE_DIR") != public_pins.get("dir"):
            pub_errs.append(
                f"PUBLIC_RELEASE_DIR={env.get('PUBLIC_RELEASE_DIR')!r} expected={public_pins.get('dir')!r} "
                "(public bundle path mismatch / stale bundle dir)")
        if env.get("PUBLIC_RELEASE_MANIFEST_SHA256") != public_pins.get("manifest_sha256"):
            pub_errs.append(
                f"PUBLIC_RELEASE_MANIFEST_SHA256={env.get('PUBLIC_RELEASE_MANIFEST_SHA256')!r} "
                f"expected={public_pins.get('manifest_sha256')!r} (PUBLIC-RELEASE-DIGEST-DRIFT: stale/mismatched public manifest pin)")
        if env.get("PUBLIC_RELEASE_KEY_SHA256") != public_pins.get("public_key_pem_sha256"):
            pub_errs.append(
                f"PUBLIC_RELEASE_KEY_SHA256={env.get('PUBLIC_RELEASE_KEY_SHA256')!r} "
                f"expected={public_pins.get('public_key_pem_sha256')!r} (public key pin mismatch)")
        if env.get("PUBLIC_RELEASE_CI_EVIDENCE_DIR") != public_pins.get("ci_evidence_dir"):
            pub_errs.append(
                f"PUBLIC_RELEASE_CI_EVIDENCE_DIR={env.get('PUBLIC_RELEASE_CI_EVIDENCE_DIR')!r} "
                f"expected={public_pins.get('ci_evidence_dir')!r} (public gate evidence dir mismatch)")
    check("W30", "public release env pins (dir, manifest sha256, key sha256, evidence dir) match tool_pins.public_release",
          not pub_errs, "; ".join(pub_errs))
    result["public_release"] = {
        "dir": env.get("PUBLIC_RELEASE_DIR"), "manifest_sha256": env.get("PUBLIC_RELEASE_MANIFEST_SHA256"),
        "key_sha256": env.get("PUBLIC_RELEASE_KEY_SHA256"),
        "evidence_dir": env.get("PUBLIC_RELEASE_CI_EVIDENCE_DIR"),
    }
    if public_pins:
        pb = public_bundle.validate_public_bundle(ROOT, public_pins)
        result["public_bundle"] = {
            "ok": pb["ok"], "bundle_dir": pb.get("bundle_dir"), "manifest_sha256": pb.get("manifest_sha256"),
            "key_pem_sha256": pb.get("key_pem_sha256"), "files_checked": pb.get("files_checked"),
            "notices": pb.get("notices"), "errors": pb.get("errors"), "checks": pb.get("checks"),
        }
        check("W31", "public clean-checkout release bundle present, pinned and self-consistent "
                     "(manifest/key/SHA256SUMS/required files/no private key; missing/mismatched bundle rejected)",
              pb["ok"], str(pb.get("errors")))
    else:
        check("W31", "public clean-checkout release bundle present and pinned", False, "tool_pins.public_release missing")

    # ---- release key pin (verify-release.sh + tracked public key; workflow must not override) ----
    key_errs = []
    key_pin = tools_doc["release_key"]
    if not VERIFY_SH.is_file():
        key_errs.append("verify-release.sh missing")
    else:
        vtext = VERIFY_SH.read_text(encoding="utf-8")
        if key_pin["pem_sha256"] not in vtext:
            key_errs.append(f"verify-release.sh does not hard-code the pinned public-key SHA-256 {key_pin['pem_sha256']}")
    if not PUBKEY.is_file():
        key_errs.append(f"tracked release public key missing: {relpath(PUBKEY)}")
    elif sha256_file(PUBKEY) != key_pin["pem_sha256"]:
        key_errs.append(f"public key sha256={sha256_file(PUBKEY)} != pinned {key_pin['pem_sha256']}")
    check("W18", "release public-key pin matches verify-release.sh + tracked public key; workflow does not override it",
          not key_errs, "; ".join(key_errs))

    # ---- coverage mapping ----
    job_text = {
        jid: "\n".join(
            [json.dumps(job.get("services", {})), json.dumps(job.get("env", {}))]
            + [
                f"{st.get('name', '')}\n{st.get('run', '')}\n{st.get('uses', '')}\n"
                f"{json.dumps(st.get('with', {}))}\n{json.dumps(st.get('env', {}))}"
                for st in (job.get("steps") or [])
            ]
        )
        for jid, job in jobs.items()
    }
    for cat, jids in COVERAGE.items():
        mapped = [j for j in jids if j in jobs]
        ev_ok = all((substr in job_text.get(j, "")) for c, j, substr in EVIDENCE if c == cat) and any(c == cat for c, _, _ in EVIDENCE)
        missing_jobs = [j for j in jids if j not in jobs]
        ok = bool(mapped) and not missing_jobs and ev_ok
        result["coverage"][cat] = {"jobs": mapped, "evidence_ok": ev_ok, "ok": ok, "missing_jobs": missing_jobs}
        check(f"W19-{cat}", f"coverage: {cat} -> jobs {mapped} with concrete evidence", ok,
              f"evidence_ok={ev_ok} missing_jobs={missing_jobs}")
    for cat, jid, substr in EVIDENCE:
        check(f"W20-{cat}-{jid}-{substr[:28]}", f"evidence marker in {jid}: {substr[:64]}",
              substr in job_text.get(jid, ""), f"job={jid}")

    # ---- required gate steps (and messages used by the negative-mutation tests) ----
    gate_names = {
        "trivy_gate.py": "supply-chain contains the Trivy CRITICAL/HIGH fail gate (trivy_gate.py)",
        "check_digest_drift.py": "build-drift contains the fail-closed digest-drift gate (check_digest_drift.py)",
        "check_build_inputs.py": "build-drift contains the deterministic build-input preflight",
        "generate_sboms.py": "supply-chain contains SBOM generation for final images",
        "verify_sbom_binding.py": "supply-chain contains SBOM<->image digest binding verification",
        "check_frozen_evidence.py": "frozen-evidence EVIDENCE-MISSING precondition is present",
        "install_cosign.sh": "release-gate installs pinned cosign",
        "install_trivy.sh": "supply-chain installs pinned Trivy",
        "install_actionlint.sh": "workflow-static installs pinned actionlint",
        "build_final_images.py": "final recipe build uses scripts/release-ci/build_final_images.py",
        "verify_public_release.py": "release-gate contains the public clean-checkout release verifier (verify_public_release.py)",
    }
    for jid, substr, label in GATE_MARKERS:
        name = gate_names.get(substr, label)
        check(f"W21-{jid}-{substr[:30]}", f"{jid}: {name}", substr in job_text.get(jid, ""), f"marker={substr!r} job={jid}")

    # ---- jobs must not be skipped; gate jobs' non-upload steps must not have `if:` ----
    for jid in ("release-gate", "build-drift", "supply-chain", "workflow-static", "dependency-audit"):
        skipped_steps = []
        for st in (jobs.get(jid) or {}).get("steps") or []:
            if st.get("if") is not None and not str(st.get("uses", "")).startswith("actions/upload-artifact@"):
                skipped_steps.append(f"{st.get('name', st.get('run', '?'))[:60]} (if={st.get('if')})")
        check(f"W22-{jid}", f"{jid}: no gate step is conditionally skipped (only artifact uploads may use if: always())",
              not skipped_steps, f"conditional_gate_steps={skipped_steps}")
        bad_up = [st.get("name") for st in (jobs.get(jid) or {}).get("steps") or []
                  if str(st.get("uses", "")).startswith("actions/upload-artifact@") and st.get("if") != "always()"]
        check(f"W23-{jid}", f"{jid}: artifact upload runs even on failure (if: always())", not bad_up, str(bad_up))

    # ---- OPENS-2026-014 P0-A: release-gate is a clean-checkout PUBLIC gate only ----
    rg_text = job_text.get("release-gate", "")
    rg_bad = []
    for label, pat in {
        "frozen-evidence precondition (check_frozen_evidence.py)": r"check_frozen_evidence\.py",
        "full-evidence lock gate (check_release_lock.py)": r"check_release_lock\.py",
        "frozen tar/docker binding (verify_frozen_docker_images.py)": r"verify_frozen_docker_images\.py",
        "old full-evidence verifier (verify-release.sh)": r"verify-release\.sh",
        "artifacts/ evidence path": r"artifacts/",
        "RELEASE_EVIDENCE_DIR": r"RELEASE_EVIDENCE_DIR",
        "RELEASE_LOCK": r"RELEASE_LOCK",
        "OPENSMITH_VERIFY_JSON": r"OPENSMITH_VERIFY_JSON",
        "OPENSMITH_COSIGN_CMD": r"OPENSMITH_COSIGN_CMD",
        "tar/artifact or docker flags": r"--(?:tars-dir|check-docker)\b",
        "private key material": r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----",
    }.items():
        if re.search(pat, rg_text):
            rg_bad.append(label)
    check("W32", "release-gate is a clean-checkout public gate only (no artifacts/frozen evidence/tars/private-key precondition, no old full-evidence steps)",
          not rg_bad, f"release-gate must not depend on old full-evidence/precondition material: {rg_bad}")

    # ---- gate commands must not swallow failures ----
    for jid in ("release-gate", "build-drift", "supply-chain", "workflow-static", "dependency-audit"):
        bad_swallow = re.findall(r"\|\|\s*true\b|;\s*exit\s+0\b", job_text.get(jid, ""))
        check(f"W33-{jid}", f"{jid}: gate commands must not swallow failures (no '|| true' / '; exit 0')",
              not bad_swallow, f"found={bad_swallow}")

    # ---- path / npm / working-directory references ----
    path_refs: list[dict] = []
    npm_refs: list[dict] = []
    for jid, job in jobs.items():
        wd = (job.get("defaults") or {}).get("run", {}).get("working-directory")
        if wd:
            check(f"W24-{jid}", f"working-directory exists: {wd}", (ROOT / wd).is_dir(), wd)
        for st in (job.get("steps") or []):
            run = st.get("run") or ""
            for m in PATH_RE.findall(run):
                p = m.rstrip(".,);:`\"'")
                if any(ch in p for ch in "*?") or p.startswith(tuple(WORKFLOW_SKIP_DIRS)):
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
                check(f"W25-{jid}-{p}", f"referenced path exists: {p}", exists, f"resolved={resolved}")
            for script in NPM_RUN_RE.findall(run):
                npm_refs.append({"job": jid, "step": st.get("name", ""), "script": script, "kind": "npm run"})
            for _ in NPM_TEST_RE.findall(run):
                npm_refs.append({"job": jid, "step": st.get("name", ""), "script": "test", "kind": "npm test"})
    result["path_references"] = path_refs
    result["npm_references"] = npm_refs
    for nr in npm_refs:
        if nr["job"] == "frontend":
            pkg = ROOT / "frontend/package.json"
        elif nr["job"] == "typescript-sdk":
            pkg = ROOT / "sdks/typescript/package.json"
        else:
            pkg = None
        if pkg is not None:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
            ok = nr["script"] in scripts
            nr["package"] = str(pkg.relative_to(ROOT)).replace("\\", "/")
            nr["ok"] = ok
            check(f"W26-{nr['job']}-{nr['script']}", f"npm script '{nr['script']}' exists in {nr['package']}", ok, str(sorted(scripts)))

    # ---- expected explicit steps / job display names ----
    expected_steps = {
        "backend": ["Run tests against real PostgreSQL"],
        "otlp": ["OTLP/HTTP protobuf + JSON + gzip + real OTel SDK mapping"],
        "frontend": ["npm run typecheck", "npm run test:run", "npm run build"],
        "compose-e2e": ["Build final *-public recipes", "Security verification (real stack, non-destructive)",
                        "Live security hardening (throttling, audit, redaction; non-destructive)",
                        "Live OTLP via real OpenTelemetry SDK", "Browser acceptance (Chromium, real stack, no mocks)"],
        "dependency-audit": ["Run dependency audits (raw evidence", "Enforce shipped-dependency audit gate"],
        "workflow-static": ["Validate .github/workflows/ci.yml", "Self-test the workflow validator",
                            "Release-CI gate unit + negative-mutation tests", "Run actionlint on .github/workflows/ci.yml"],
    }
    for jid, markers in expected_steps.items():
        steps_text = json.dumps(jobs.get(jid, {}))
        for marker in markers:
            check(f"W27-{jid}-{marker[:30]}", f"{jid} contains required step: {marker[:70]}", marker in steps_text, f"marker={marker}")
    for jid, words in {
        "backend": ["Backend Tests"], "frontend": ["Frontend Build"], "python-sdk": ["SDK Tests"],
        "typescript-sdk": ["SDK Tests"], "otlp": ["OTLP Tests"], "supply-chain": ["Supply Chain", "Trivy", "CRITICAL/HIGH", "SBOM"],
        "compose-e2e": ["Security Tests"], "release-gate": ["Public Release Gate", "clean checkout", "pinned"], "build-drift": ["Digest Drift"],
        "dependency-audit": ["Dependency Audit"],
    }.items():
        name = str((jobs.get(jid) or {}).get("name", ""))
        for word in words:
            check(f"W28-{jid}-{word}", f"job display name exposes '{word}': {jid}", word in name, name)

    # ---- compose teardown ----
    compose_steps = (jobs.get("compose-e2e") or {}).get("steps") or []
    teardown = [s for s in compose_steps if "Tear down stack" in str(s.get("name", ""))]
    check("W29", "compose-e2e tears down stack with if: always()", bool(teardown) and teardown[0].get("if") == "always()", str(teardown))

    result["ok"] = not errors
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    passed = sum(1 for c in checks if c["ok"])
    print(f"Workflow static validation: {'PASS' if result['ok'] else 'FAIL'} — {passed}/{len(checks)} checks, {len(jobs)} jobs, "
          f"{len(uses)} action uses (all SHA-pinned), {len(path_refs)} path refs, {len(npm_refs)} npm refs, {len(warnings)} warnings")
    print(f"Coverage: {', '.join(k + '=' + ('OK' if v['ok'] else 'MISSING') for k, v in result['coverage'].items())}")
    for w in warnings:
        print("  WARN:", w)
    for e in errors:
        print("  ERROR:", e, file=sys.stderr)
    print(f"Validation JSON: {OUT}")
    return 0 if result["ok"] else 1


def relpath(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p)


if __name__ == "__main__":
    raise SystemExit(main())
