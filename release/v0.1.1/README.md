# OpenSmith v0.1.1 — Public Release Verification Bundle

This directory contains the **public, clean-checkout verification materials** for the OpenSmith v0.1.1 hardened Release Candidate. It is designed so that a fresh clone of the public repository can verify the release signature and SBOM/source bindings **without any private key, local temp directory, build artifact, or internal report**.

> **Status:** v0.1.1 hardened Release Candidate — controlled pilot / private evaluation. Public release GO is **NO_GO**; external gates (real public HTTPS, independent pentest, remote CI, registry/transparency signing, legal clearance, external KMS/offsite, production topology) remain open. This bundle is **not** a registry signature, not Rekor-logged, not keyless, and not a legal/trademark clearance.

## What is here

| File | Purpose |
|---|---|
| `release-manifest.json` | Deterministic public manifest: source tree hash, image IDs/config digests/tar SHA-256, SBOM hashes, build provenance, key fingerprint |
| `release-manifest.json.sigstore.json` | Detached offline cosign (Sigstore bundle) signature over the manifest |
| `release-manifest.json.sig`, `.sha256`, `SIGNATURE-INFO.json` | Detached signature convenience copy, manifest hash, public metadata |
| `release-public-key.pem` | Release public key (ECDSA P-256); SHA-256 `bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2` |
| `signing-config-no-tlog.json` | Offline signing config (empty Rekor/TSA config) |
| `descriptors/*.descriptor.json` (+ `.sigstore.json`, `.sig`) | Per-image signed descriptors binding role → image entry → manifest SHA-256 |
| `sbom/container-{api,web,postgres}.cdx.json` | Final CycloneDX 1.7 SBOMs (API 64 / Web 72 / Postgres 47 components) |
| `sbom/base/*.cdx.json` | Base-image SBOMs (python 40 / node 218 / nginx 72 / postgres 51) |
| `source-files.sha256` | 176 build-input files (backend, frontend, deploy recipes, compose, .env.example) |
| `notices-files.sha256` | File list + tree hash for the companion notices bundle in `deploy/notices/` (469 files incl. LICENSE_COMPLIANCE_MATRIX.csv, BUNDLE_MANIFEST.csv and SHA256SUMS) |
| `SHA256SUMS` | SHA-256 of every file in this bundle |
| `../deploy/notices/` | Companion third-party notice bundle (461 license/notice texts + OS package appendix + component matrix); **not baked into frozen images** |

**Not in Git (too large):** image tarballs (`opensmith-{api,web,postgres}-0.1.1-public.tar`). Their SHA-256, byte size and OCI config digests are bound in the manifest; provide them with `--tars-dir` to verify them (they are separate release assets). SBOMs for these exact images are in this bundle.

## Verify from a clean checkout

Requirements: Python 3.10+ and cosign v3.1.7 (or compatible). Nothing else; no private key.

```bash
# from repository root (clean checkout — no private key, local temp files, artifacts or internal reports needed)
python scripts/public-release/signing/verify_public_release.py --repo-root .
# optional: also verify the image tarballs (release assets) and local Docker image IDs
python scripts/public-release/signing/verify_public_release.py --repo-root . \
  --tars-dir /path/to/release-tars --check-docker
```

`cosign` must be on `PATH`, or set `OPENSMITH_COSIGN_CMD` (for example on Windows/WSL: `OPENSMITH_COSIGN_CMD="wsl -d Ubuntu-20.04 -e /path/to/cosign"`).

The verifier **fails closed** (non-zero exit) on: missing manifest/signature/descriptor/SBOM/notices, wrong or changed public key/pin, bad signature, Rekor/TSA/certificate material in an offline bundle, manifest/descriptor/SBOM/source/notices mismatch, unexpected private key material in the bundle. There are no flags to skip these checks.

What the verifier checks:

1. Public key PEM SHA-256 + SPKI fingerprint pinned to the original release identity (no rotation).
2. Offline cosign bundle signature for the manifest and all 3 descriptors (`Verified OK`; 0 Rekor entries, 0 TSA, `publicKey`-only; message digest matches).
3. Descriptor `release_manifest_sha256` equals the manifest and descriptor image entries equal manifest image entries.
4. SBOM SHA-256/byte size/canonical hash/component count/format/spec match; Trivy `ImageID` equals the manifest OCI config digest; `RepoTag` equals the image tag.
5. Source tree hash/count (176 files) and `source-files.sha256` hash.
6. Notices tree hash/count (469 files) and `notices-files.sha256` hash.
7. No private key blocks inside the public bundle.
8. Optional: tar SHA-256/size/OCI config digest (`--tars-dir`) and local Docker image IDs (`--check-docker`).

If you only want to check signatures manually:

```bash
cosign verify-blob --key release/v0.1.1/release-public-key.pem --rekor-threshold=0 \
  --bundle release/v0.1.1/release-manifest.json.sigstore.json release/v0.1.1/release-manifest.json
# repeat for descriptors/<role>.descriptor.json with its .sigstore.json
```

## Trust boundary and limitations

- This is a **detached offline signature with a local ECDSA P-256 key**; it proves integrity and control of the release key, not independent build provenance. There is **no** registry-attached signature, **no** Rekor transparency entry for release materials, **no** RFC3161 timestamp, **no** OIDC/Fulcio identity and **no** SLSA/in-toto attestation.
- The two public Rekor entries `4577761248` and `4577762467` belong to a throwaway test key (SPKI fingerprint `SHA256:76:74:FF:5A:46:8D:CF:BD:2C:FA:CB:9D:04:41:89:A3:7A:E6:AE:33:CC:28:AD:03:AD:0D:F1:BA:31:AD:F2:86`) and signing test blobs; they are **not** release signatures and bind no release material.
- Key custody is a single local key (ACL-protected, outside Git; no HSM/KMS, no dual control). The test key is quarantined, not destroyed.
- The release's vulnerability scans used Trivy DB `2026-12-24T07:22:07Z` (available at release time; newer DB rescan is still pending — B-05). See `README.md` for the full status and limitations.
- The companion notice bundle (`deploy/notices/`) is delivered with the source/distribution package; the frozen images were **not** rebuilt to embed it. The old notice document inside the frozen images describes the pre-hardening images; do not treat it as the final notice set.
- License/trademark review is **not** legal approval; `OpenSmith` name conflicts exist and are not cleared.

## Verification log (this repository state)

- `release/v0.1.1/release-manifest.json` SHA-256: `bff275e84fc984a2efd3f906ff6c0fa6e5cabbd5013942c00943358a5b7731e6` (see `release-manifest.json.sha256`).
- Clean-checkout positive/negative verification results are retained in the release audit archive (internal; not part of the public bundle).
- Release key fingerprint: `SHA256:86:35:DD:BC:77:88:B6:E1:0B:06:9D:2F:C4:D2:39:2C:84:6D:F5:44:A5:17:A1:38:B9:D7:AC:CA:E8:09:BA:FA`.
