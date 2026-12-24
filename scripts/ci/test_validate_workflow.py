#!/usr/bin/env python3
"""Negative-mutation self-test for scripts/ci/validate_workflow.py.

Proves the workflow validator is not a rubber stamp: the real workflow must
PASS, and each deliberately weakened/stale mutation must FAIL with the expected
diagnostic.  Runs entirely on temp copies; never edits the real
.github/workflows/ci.yml.

OPENS-2026-013 B-10 mutations include:
  * wrong/stale image tag (opensmith-api:0.1.1) and inline old-tag build;
  * stale nginx:1.27 / unpinned postgres:16-alpine pulled as release objects;
  * old supply-chain scan/SBOM scripts and old reports/v0.1.1/SBOM outputs;
  * stale lock path deploy/images.lock and wrong RELEASE_LOCK_SHA256 digest;
  * wrong pinned tool digest (TRIVY_SHA256);
  * unpinned action tag (setup-python@v5) and unknown/floating action;
  * missing Trivy CRITICAL/HIGH fail gate, skipped/weakened Trivy gate;
  * missing digest-drift gate (check_digest_drift.py), missing SBOM binding;
  * key-pin override and verifier skip flags.

OPENS-2026-014 P0-A adds the clean-checkout PUBLIC release gate mutations:
  * missing public verifier / missing pinned cosign / missing --json-out;
  * missing or mismatched public bundle path (PUBLIC_RELEASE_DIR / --release-dir);
  * wrong PUBLIC_RELEASE_MANIFEST_SHA256 or PUBLIC_RELEASE_KEY_SHA256 pin;
  * old full-evidence precondition (frozen evidence, verify-release.sh,
    --check-docker, --tars-dir) re-added to release-gate;
  * gate skip (if: false), cosign override, key-pin override, swallowed failure,
    verifier skip flags.

Writes reports/pre-push-audit/OPENS-2026-014/evidence/signature/ci/validation/validator-selftest.json.
Usage: python scripts/ci/test_validate_workflow.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VALIDATOR = ROOT / "scripts" / "ci" / "validate_workflow.py"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
OUT = ROOT / "reports" / "pre-push-audit" / "OPENS-2026-014" / "evidence" / "signature" / "ci" / "validation" / "validator-selftest.json"

# (name, old, new, expected error substring)
MUTATIONS: list[tuple[str, str, str, str]] = [
    # --- pre-existing hardening mutations (anchors updated to the aligned workflow) ---
    ("remove live security-hardening gate",
     "      - name: Live security hardening (throttling, audit, redaction; non-destructive)\n"
     "        run: python tests/v011/security_hardening.py\n",
     "",
     "Security Tests"),
    ("write permission instead of contents: read",
     "permissions:\n  contents: read\n",
     "permissions:\n  contents: write\n",
     "permissions"),
    ("add npm publish step",
     "      - name: Run tests against real PostgreSQL (incl. test_otlp.py, migrations 0001–0002)\n",
     "      - run: npm publish\n"
     "      - name: Run tests against real PostgreSQL (incl. test_otlp.py, migrations 0001–0002)\n",
     "npm publish"),
    ("weaken a gate with continue-on-error",
     "      - run: npm run build\n",
     "      - run: npm run build\n        continue-on-error: true\n",
     "continue-on-error"),
    ("replace a pinned action with a floating untrusted action",
     "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n",
     "      - uses: evil/action@main\n",
     "allow-listed official actions"),
    ("reference a missing CI script",
     "        run: python scripts/ci/validate_workflow.py\n",
     "        run: python scripts/ci/does_not_exist.py\n",
     "does_not_exist"),
    ("drop the workflow validator step",
     "      - name: Validate .github/workflows/ci.yml (final release image alignment, SHA pins, release gates)\n"
     "        run: python scripts/ci/validate_workflow.py\n",
     "      - name: (validator removed for mutation test)\n"
     "        run: echo removed\n",
     "required step"),
    # --- B-10 required negative mutations ---
    ("stale old image tag (opensmith-api:0.1.1) built inline",
     "        run: bash scripts/release-ci/install_cosign.sh\n",
     "      - run: docker build -t opensmith-api:0.1.1 backend\n"
     "        run: bash scripts/release-ci/install_cosign.sh\n",
     "stale non-public release tags"),
    ("stale lock path deploy/images.lock",
     "  RELEASE_LOCK: deploy/images.public-release.lock\n",
     "  RELEASE_LOCK: deploy/images.lock\n",
     "stale lock"),
    ("wrong frozen lock digest pin (RELEASE_LOCK_SHA256)",
     '  RELEASE_LOCK_SHA256: "654f64a0205114493cded8319e33ff7794ad93c7d565c77bae4955bac9cb7485"\n',
     '  RELEASE_LOCK_SHA256: "0000000000000000000000000000000000000000000000000000000000000000"\n',
     "LOCK-DIGEST-DRIFT"),
    ("wrong pinned Trivy checksum digest",
     '  TRIVY_SHA256: "c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6"\n',
     '  TRIVY_SHA256: "1111111111111111111111111111111111111111111111111111111111111111"\n',
     "tool pin mismatch"),
    ("unpinned action tag (setup-python@v5) instead of verified SHA",
     "      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5.6.0\n",
     "      - uses: actions/setup-python@v5 # v5.6.0\n",
     "verified full 40-char commit SHA"),
    ("stale nginx:1.27 pulled as a release object",
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "      - run: docker pull nginx:1.27-alpine\n"
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "stale nginx:1.27"),
    ("stale postgres:16-alpine (unpinned) pulled as a release object",
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "      - run: docker pull postgres:16-alpine\n"
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "unpinned postgres:16-alpine"),
    ("old supply-chain scan-images.sh used for release scanning",
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "      - run: bash scripts/supply-chain/scan-images.sh\n"
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "old supply-chain image scan"),
    ("old v0.1.1 SBOM output path (reports/v0.1.1/SBOM)",
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "      - run: echo reports/v0.1.1/SBOM\n"
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "old v0.1.1 SBOM output"),
    ("old v0.1.1 artifact name",
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "      - run: echo opensmith-v0.1.1-supply-chain\n"
     "        run: bash scripts/release-ci/install_trivy.sh\n",
     "old v0.1.1 artifact names"),
    # --- OPENS-2026-014 P0-A: clean-checkout public release gate ---
    ("missing public release verifier (verify_public_release.py step removed)",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        run: |\n"
     "          mkdir -p \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR\"\n"
     "          python scripts/public-release/signing/verify_public_release.py --repo-root . --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "      - name: (public release verifier removed for mutation test)\n"
     "        run: echo removed\n",
     "public release verifier"),
    ("missing pinned cosign install step in release-gate",
     "      - name: Install pinned cosign v3.1.7 (checksum-verified official release; verification only)\n"
     "        run: bash scripts/release-ci/install_cosign.sh\n",
     "      - name: (cosign install removed for mutation test)\n"
     "        run: echo removed\n",
     "pinned cosign"),
    ("public verifier drops --json-out evidence",
     " --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     " --release-dir \"$PUBLIC_RELEASE_DIR\"\n",
     "json-out"),
    ("public verifier points at a wrong bundle path (--release-dir literal)",
     "--release-dir \"$PUBLIC_RELEASE_DIR\"",
     "--release-dir release/v0.1.0",
     "public bundle path"),
    ("wrong PUBLIC_RELEASE_DIR bundle path env",
     "  PUBLIC_RELEASE_DIR: release/v0.1.1\n",
     "  PUBLIC_RELEASE_DIR: release/v0.1.0\n",
     "public bundle path mismatch"),
    ("wrong PUBLIC_RELEASE_MANIFEST_SHA256 pin (public manifest digest drift)",
     '  PUBLIC_RELEASE_MANIFEST_SHA256: "bff275e84fc984a2efd3f906ff6c0fa6e5cabbd5013942c00943358a5b7731e6"\n',
     '  PUBLIC_RELEASE_MANIFEST_SHA256: "0000000000000000000000000000000000000000000000000000000000000000"\n',
     "PUBLIC-RELEASE-DIGEST-DRIFT"),
    ("wrong PUBLIC_RELEASE_KEY_SHA256 public key pin",
     '  PUBLIC_RELEASE_KEY_SHA256: "bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2"\n',
     '  PUBLIC_RELEASE_KEY_SHA256: "0000000000000000000000000000000000000000000000000000000000000000"\n',
     "public key pin mismatch"),
    ("old full-evidence precondition re-added to release-gate",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n",
     "      - run: python scripts/release-ci/check_frozen_evidence.py --evidence-root artifacts/public-release-hardening/signing\n"
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n",
     "clean-checkout public gate"),
    ("old full-evidence verifier re-added to release-gate",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n",
     "      - run: bash scripts/public-release/signing/verify-release.sh --check-docker\n"
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n",
     "old full-evidence verifier"),
    ("tar/artifact precondition (--tars-dir) added to clean-checkout public verifier",
     "--release-dir \"$PUBLIC_RELEASE_DIR\" --json-out",
     "--release-dir \"$PUBLIC_RELEASE_DIR\" --tars-dir artifacts/public-release-hardening/images --json-out",
     "tar/artifact precondition"),
    ("optional --check-docker flag added to clean-checkout public verifier",
     "--json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "--check-docker --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "docker check flag"),
    ("skip the public release gate with if: false",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        run: |\n",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        if: ${{ false }}\n"
     "        run: |\n",
     "conditionally skipped"),
    ("override cosign binary via OPENSMITH_COSIGN_CMD",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        run: |\n",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        env:\n          OPENSMITH_COSIGN_CMD: /tmp/evil-cosign\n"
     "        run: |\n",
     "cosign binary override"),
    ("re-add old OPENSMITH_VERIFY_JSON override to release-gate",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        run: |\n",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        env:\n          OPENSMITH_VERIFY_JSON: /tmp/old-verification.json\n"
     "        run: |\n",
     "old verifier JSON override"),
    ("override the pinned release public key via env in release-gate",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        run: |\n",
     "      - name: Verify public release bundle from clean checkout (public bundle + pinned key; no artifacts, tars or private key)\n"
     "        env:\n          OPENSMITH_EXPECTED_KEY_SHA256: \"0000000000000000000000000000000000000000000000000000000000000000\"\n"
     "        run: |\n",
     "key pin override"),
    ("swallow the public verifier failure with '|| true'",
     "          python scripts/public-release/signing/verify_public_release.py --repo-root . --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "          python scripts/public-release/signing/verify_public_release.py --repo-root . --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\" || true\n",
     "swallow failures"),
    ("pass --no-check-source to the public verifier",
     "          python scripts/public-release/signing/verify_public_release.py --repo-root . --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "          python scripts/public-release/signing/verify_public_release.py --repo-root . --no-check-source --release-dir \"$PUBLIC_RELEASE_DIR\" --json-out \"$PUBLIC_RELEASE_CI_EVIDENCE_DIR/public-release-verification.json\"\n",
     "verifier skip flags"),
    ("missing Trivy CRITICAL/HIGH fail gate (trivy_gate.py step removed)",
     "        run: python scripts/release-ci/trivy_gate.py --lock \"$RELEASE_LOCK\" --expected-lock-sha256 \"$RELEASE_LOCK_SHA256\" --evidence-root \"$RELEASE_EVIDENCE_DIR\" --expected-trivy-version \"$TRIVY_VERSION\" --out-dir \"$CI_EVIDENCE_DIR/supply-chain/trivy\" --out \"$CI_EVIDENCE_DIR/supply-chain/trivy-gate.json\"\n",
     "        run: echo 'trivy gate removed for mutation test'\n",
     "Trivy CRITICAL/HIGH fail gate"),
    ("missing SBOM<->image digest binding step",
     "        run: python scripts/release-ci/verify_sbom_binding.py --lock \"$RELEASE_LOCK\" --expected-lock-sha256 \"$RELEASE_LOCK_SHA256\" --evidence-root \"$RELEASE_EVIDENCE_DIR\" --sbom-dir \"$CI_EVIDENCE_DIR/supply-chain/sbom\" --out \"$CI_EVIDENCE_DIR/supply-chain/sbom-binding.json\"\n",
     "        run: echo 'sbom binding removed for mutation test'\n",
     "SBOM<->image digest binding"),
    ("missing fail-closed digest-drift gate",
     "        run: python scripts/release-ci/check_digest_drift.py --lock \"$RELEASE_LOCK\" --expected-lock-sha256 \"$RELEASE_LOCK_SHA256\" --out \"$CI_EVIDENCE_DIR/build-drift/digest-drift.json\"\n",
     "        run: echo 'digest drift gate removed for mutation test'\n",
     "digest-drift gate"),
    ("skip the Trivy fail gate with if: false",
     "      - name: \"Trivy vulnerability gate on frozen final images: fail on ANY CRITICAL/HIGH (fresh DB, no ignore-unfixed, scan bound to frozen OCI digests)\"\n"
     "        run: python scripts/release-ci/trivy_gate.py",
     "      - name: \"Trivy vulnerability gate on frozen final images: fail on ANY CRITICAL/HIGH (fresh DB, no ignore-unfixed, scan bound to frozen OCI digests)\"\n"
     "        if: ${{ false }}\n"
     "        run: python scripts/release-ci/trivy_gate.py",
     "conditionally skipped"),
    ("weaken Trivy gate with --ignore-unfixed",
     "        run: python scripts/release-ci/trivy_gate.py --lock \"$RELEASE_LOCK\"",
     "        run: python scripts/release-ci/trivy_gate.py --ignore-unfixed --lock \"$RELEASE_LOCK\"",
     "ignore-unfixed"),
    ("weaken Trivy gate with offline --skip-db-update in CI",
     "        run: python scripts/release-ci/trivy_gate.py --lock \"$RELEASE_LOCK\"",
     "        run: python scripts/release-ci/trivy_gate.py --skip-db-update --lock \"$RELEASE_LOCK\"",
     "skip-db-update"),
    ("inline docker build with a *-public tag bypassing the guarded builder",
     "        run: bash scripts/release-ci/install_cosign.sh\n",
     "      - run: docker build -t opensmith-api:0.1.1-public backend\n"
     "        run: bash scripts/release-ci/install_cosign.sh\n",
     "inline docker build/tag/pull/save"),
    ("unguarded compose up --build in the live E2E job",
     "          docker compose up -d --no-build\n",
     "          docker compose up -d --build\n",
     "compose up --build"),
]


def run_validator(workflow_path: Path, out_path: Path) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, str(VALIDATOR), "--workflow", str(workflow_path), "--out", str(out_path)],
                          cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.returncode, proc.stdout, proc.stderr


def main() -> int:
    base = WORKFLOW.read_text(encoding="utf-8")
    cases: list[dict] = []
    started = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    with tempfile.TemporaryDirectory(prefix="opensmith-ci-selftest-") as td:
        tmp = Path(td)
        # Baseline: the real workflow must pass.
        rc, out, err = run_validator(WORKFLOW, tmp / "baseline.json")
        ok = rc == 0
        cases.append({"case": "baseline (real ci.yml)", "expect": "PASS", "rc": rc, "ok": ok,
                      "stdout_tail": out.strip()[-800:], "stderr_tail": err.strip()[-800:]})
        print(f"{'PASS' if ok else 'FAIL'}  baseline rc={rc}")
        # Mutations: each must fail and mention the expected diagnostic.
        for i, (name, old, new, expect) in enumerate(MUTATIONS, 1):
            if old not in base:
                cases.append({"case": name, "expect": f"FAIL mentioning {expect!r}", "rc": None, "ok": False,
                              "detail": f"mutation anchor not found in ci.yml: {old[:100]!r}"})
                print(f"FAIL  mutation {i} anchor missing: {name}")
                continue
            mutated = base.replace(old, new, 1)
            if mutated == base:
                cases.append({"case": name, "expect": f"FAIL mentioning {expect!r}", "rc": None, "ok": False,
                              "detail": "mutation produced no change"})
                print(f"FAIL  mutation {i} no-op: {name}")
                continue
            mpath = tmp / f"mutated-{i}.yml"
            mpath.write_text(mutated, encoding="utf-8")
            rc, out, err = run_validator(mpath, tmp / f"mutated-{i}.json")
            combined = out + "\n" + err
            ok = rc != 0 and (expect.lower() in combined.lower())
            cases.append({"case": name, "expect": f"FAIL mentioning {expect!r}", "rc": rc, "ok": ok,
                          "expected_substring": expect, "stdout_tail": out.strip()[-600:], "stderr_tail": err.strip()[-900:]})
            print(f"{'PASS' if ok else 'FAIL'}  mutation {i}: {name} (rc={rc}, expected={expect!r})")
    all_ok = all(c["ok"] for c in cases)
    result = {
        "schema": "opensmith-ci-workflow-validator-selftest/1.1",
        "generated_at": started,
        "task": "OPENS-2026-013",
        "validator": "scripts/ci/validate_workflow.py",
        "workflow": ".github/workflows/ci.yml",
        "mutation_test_only": True,
        "real_workflow_modified": False,
        "ok": all_ok,
        "summary": {"total": len(cases), "passed": sum(1 for c in cases if c["ok"]), "failed": sum(1 for c in cases if not c["ok"]),
                    "mutations": len(MUTATIONS)},
        "cases": cases,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Validator self-test: {'PASS' if all_ok else 'FAIL'} — {result['summary']['passed']}/{result['summary']['total']} cases "
          f"({len(MUTATIONS)} negative mutations); artifact={OUT}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
