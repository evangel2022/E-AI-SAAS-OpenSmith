# Release CI — frozen-image alignment, digest-drift and SBOM gates

This directory contains fail-closed CI gates for the OpenSmith v0.1.1 **frozen
release images** (`opensmith-api:0.1.1-public`, `opensmith-web:0.1.1-public`,
`opensmith-postgres:0.1.1-public`). It is intended for maintainers and release
engineers; it is not required to run OpenSmith or to verify the public release
bundle from a clean checkout.

> **Status:** v0.1.1 is a hardened Release Candidate; public-release GO is
> **NO_GO**. Remote GitHub Actions execution is **NOT_RUN** for this release
> state (no hosted run evidence; only local workflow validation). Public
> verification of the release bundle is documented in
> [`release/v0.1.1/README.md`](../../release/v0.1.1/README.md) and uses
> `scripts/public-release/signing/verify_public_release.py`.

No publish, no registry authentication, no commit/tag/push is performed by
these scripts. The workflow uses `permissions: contents: read` only and no
repository secrets.

## Release objects (frozen)

| role | frozen tag | frozen image ID | frozen tar SHA-256 |
|---|---|---|---|
| api | `opensmith-api:0.1.1-public` | `sha256:8a82a212af4a64e4918df2b42687503e0801283e59fe92e1f42943250acf566f` | `9a7dfd3046b720aec7aac87f2bed41a8f71206df49acc11aa3eafd85012db9e7` |
| web | `opensmith-web:0.1.1-public` | `sha256:5ab49f7b4b7ce98a59c9710ef2d78e03d649faecb5a40f879ad7fb726cfeecc4` | `bcc0eb769e2f2c93ca27e38d9a68205e2b67d03eb754cfc34cab24309333b337` |
| postgres | `opensmith-postgres:0.1.1-public` | `sha256:5dfdbbfc6429ee465774104088570f285524c2d096c2de367f94f2bf6f553a74` | `35875f456cd4d111e2437e7245fd4ea96dc7aefcb573996920b602adc4543add` |

Reference: `deploy/images.public-release.lock` (sha256
`654f64a0205114493cded8319e33ff7794ad93c7d565c77bae4955bac9cb7485`, pinned in the
workflow env `RELEASE_LOCK_SHA256` and in `tool_pins.json`).

The `release-gate` job runs on a **clean public checkout** using only the
`release/v0.1.1/` bundle, pinned cosign and the public verifier; it needs no
private key, image tars or other internal materials. `build-drift` and
`supply-chain` still consume a **frozen signing bundle** that is provisioned on
the release runner and is not part of the public repository. On a clean
checkout those gates fail closed with `EVIDENCE-MISSING` (exit 3); provisioning
that bundle is a documented release condition. For public clean-checkout
verification, use [`release/v0.1.1/README.md`](../../release/v0.1.1/README.md).

**Public clean-checkout release gate:** the `release-gate` job runs using
public materials only — the `release/v0.1.1/` bundle, pinned cosign v3.1.7 and
`scripts/public-release/signing/verify_public_release.py` (hard-coded release
key pin), with no private key, image tars or internal evidence. The public
bundle pins (dir `release/v0.1.1`, manifest sha256 `cb305e3a…`, key `bfa7a247…`)
are in `tool_pins.json` → `public_release` and enforced by
`scripts/ci/validate_workflow.py` via `scripts/release-ci/public_bundle.py`.
`build-drift` is unchanged; `supply-chain` still requires the provisioned
frozen tars. Public verification commands and trust-boundary notes are in
[`release/v0.1.1/README.md`](../../release/v0.1.1/README.md).

## Pipeline (jobs)

| job | what it does | fail-closed exit codes |
|---|---|---|
| `workflow-static` | `scripts/ci/validate_workflow.py`, `scripts/ci/test_validate_workflow.py`, `tests/release-closure/ci`, pinned actionlint v1.7.12 | 1 |
| `release-gate` | **clean-checkout public gate**: checkout → setup-python → pinned cosign v3.1.7 → `verify_public_release.py --repo-root . --release-dir "$PUBLIC_RELEASE_DIR" --json-out …` (public bundle `release/v0.1.1`, pinned key `bfa7a247…`, manifest sha256 `cb305e3a…`; no private key, image tars or internal evidence) → upload verification output | verifier non-zero, PUBLIC-RELEASE-DIGEST-DRIFT, key/bundle mismatch |
| `build-drift` | build-input/base preflight → build the three final recipes with `*-public` tags (compose postgres/web/api base + `deploy/api-flat` flatten) → compare rebuilt image IDs and `docker save` tar SHA-256 with the frozen lock | 31 BUILD-INPUT-DRIFT, 32 BASE-DRIFT, 42 DIGEST-DRIFT, 22 FROZEN-IMAGE-GUARD |
| `supply-chain` | frozen-bundle precondition → Trivy 0.77.0 vulnerability gate on the frozen final tars (fail on **any CRITICAL/HIGH**, fresh DB, no `--ignore-unfixed`, report bound to frozen OCI config digest + tag) → generate CycloneDX SBOMs → verify SBOM↔image digest binding | 3, 51 VULN-GATE-FAIL, 52 TRIVY-BINDING-FAIL, 53 TRIVY-EXEC-FAIL, 61 SBOM-BINDING-FAIL |
| `dependency-audit` | existing `run-audits.sh` + `audit-gate.py`; outputs go to a caller-selected output directory | audit-gate non-zero |
| `compose-e2e`, `linux-basic` | live E2E / health against the final recipes: `build_final_images.py` then `docker compose up -d --no-build` (no inline compose build; no quickstart rebuild) | various |

Why `supply-chain` scans the **frozen tars** rather than a fresh rebuild: a fresh
Docker rebuild is not byte-reproducible (build timestamps, npm/PyPI install,
floating `node:22-alpine` build stage), so it cannot be evidence about the
released image. The exact frozen images are scanned and SBOM-bound; the
fresh-rebuild comparison is the distinct `build-drift` gate.

## Build-drift policy (important)

The frozen lock records image IDs + tar hashes of the build made 2026-12-24
(local Docker Desktop, containerd image store). A fresh GitHub runner rebuild
will in general differ (Docker/BuildKit non-reproducibility; `node:22-alpine`
is tag-pinned in `frontend/Dockerfile` and the frozen build resolved it to
`sha256:fe4f6d74…`). `check_digest_drift.py` therefore **fails closed** with
exit 42 `DIGEST-DRIFT` and prints the remediation: an **authorized re-freeze +
re-sign** (rebuild + re-sign manifest/SBOM/tars, update
`deploy/images.public-release.lock`, `tool_pins.json` and workflow
`RELEASE_LOCK_SHA256` together) or reproducible-build work. It is intentionally
not a warning and must not be bypassed to make CI green. `check_build_inputs.py`
gives an early deterministic warning (`BUILD-INPUT-DRIFT` / `BASE-DRIFT`)
before the expensive build.

`build_final_images.py` refuses to overwrite images whose IDs equal the frozen
lock (or the frozen intermediate API base) unless `--allow-overwrite` is passed
as part of an authorized re-freeze, so it cannot clobber the frozen images on
the release host. Frozen build outputs are not part of the public repository.

## Files

| file | purpose |
|---|---|
| `release_ci_lib.py` | shared lock/manifest/tar/docker helpers, exit codes, key pin |
| `check_frozen_evidence.py` | fail-closed EVIDENCE-MISSING precondition |
| `public_bundle.py` | static public clean-checkout bundle pin/structure validation (`SHA256SUMS`, manifest/key pins, no private material); used by validator + tests |
| `check_release_lock.py` | lock ↔ signed manifest ↔ tars ↔ SBOMs ↔ key pin |
| `verify_frozen_docker_images.py` | optional `docker load` + Docker image ID == lock |
| `check_build_inputs.py` | deterministic recipe hashes + base-image/base-tag resolution preflight |
| `build_final_images.py` | builds the three final recipes (`*-public`), frozen-image guard |
| `check_digest_drift.py` | fail-closed rebuilt image ID + tar SHA-256 vs frozen lock (exit 42) |
| `trivy_gate.py` | Trivy CRITICAL/HIGH fail gate bound to frozen OCI digest/tag; evaluate-only mode for tests/offline |
| `generate_sboms.py` | CycloneDX SBOMs for the frozen final images (Trivy 0.77.0) |
| `verify_sbom_binding.py` | SBOM ImageID/RepoTag ↔ tar ↔ manifest ↔ lock binding |
| `install_cosign.sh`, `install_trivy.sh`, `install_actionlint.sh` | pinned, checksum-verified official-release installers |
| `pinned_actions.json` | verified action tags → 40-char commit SHAs (source URLs) |
| `tool_pins.json` | pinned tool versions/checksums, frozen lock sha256, release key pin |
| `requirements.txt` | `pyyaml==6.0.3` (lock parsing only) |

## Local checks from a clean checkout

These require only the public repository and standard Python tooling:

```bash
python scripts/ci/validate_workflow.py
python scripts/ci/test_validate_workflow.py
python -m unittest discover -s tests/release-closure/ci -p "test_*.py" -v
python scripts/public-release/signing/verify_public_release.py --repo-root .
```

The full frozen-image gates (`build-drift`, `supply-chain`) are defined in
`.github/workflows/ci.yml` and require the frozen signing bundle and frozen image
tars, which are not in the public repository; without them they intentionally
stop with `EVIDENCE-MISSING` (exit 3). `release-gate` is public-only (see
above) and runs on a clean checkout. Do not run
`build_final_images.py` without `--dry-run` on a release host: it must run on a
fresh runner. Local Trivy runs use a frozen offline DB
(`--skip-db-update`); a fresh DB is only available in CI/network.

Remote CI: **NOT_RUN / BLOCKED** — workflow exists and was statically validated
locally; no hosted run has been executed for this release state. See
`release/v0.1.1/README.md` for the public release status and verification
materials.
