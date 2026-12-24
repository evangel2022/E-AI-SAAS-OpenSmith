# OpenSmith v0.1.1 release signing & public verification workflow

This directory contains the tooling for the OpenSmith v0.1.1 release signature
and — most importantly for users — the **public, clean-checkout verification
workflow**. No private key, internal report, or local build output is needed to
verify a release from the public repository.

> **Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
> pilot / private evaluation. Public-release GO is **NO_GO**: independent
> third-party penetration testing, public CA/domain HTTPS, remote GitHub
> Actions execution, and legal/trademark approval are not complete.
> **No registry publication, no registry-attached image signature, no Rekor
> transparency entry, no RFC3161 timestamp, no OIDC keyless flow and no
> SLSA/in-toto attestation exist for this release.**

## Verify the public release (start here)

The public verification materials live in
[`release/v0.1.1/`](../../../release/v0.1.1/README.md). The canonical entry point is
[`verify_public_release.py`](verify_public_release.py):

```bash
# from a clean checkout of the public repository; requires Python 3.10+ and cosign v3.1.7 on PATH
python scripts/public-release/signing/verify_public_release.py --repo-root .

# optional: also verify the image tarballs (separate release assets) and local Docker image IDs
python scripts/public-release/signing/verify_public_release.py --repo-root . \
  --tars-dir /path/to/release-tars --check-docker
```

`cosign` must be on `PATH`, or set `OPENSMITH_COSIGN_CMD` (for example on
Windows/WSL). See
[`release/v0.1.1/README.md`](../../../release/v0.1.1/README.md) for the exact
verification checks, manual `cosign verify-blob` commands, expected key
fingerprint, bundle contents, and the trust-boundary/limitations statement.

The public verifier **fails closed** (non-zero exit) on: missing manifest,
signature, descriptor, SBOM or notices; wrong/changed public key pin; bad
signature; Rekor/TSA/certificate material in an offline bundle; manifest,
descriptor, SBOM, source or notices mismatch; unexpected private-key material in
the bundle. There are no flags to skip these checks.

## What is signed

`release/v0.1.1/release-manifest.json` (`opensmith-release-manifest/1`,
deterministic canonical JSON, no timestamps) is signed with a detached Sigstore
cosign `sign-blob` bundle, plus one descriptor per image:

- **source**: SHA-256 tree hash of the image build inputs (`backend/**`,
  `frontend/**`, `docker-compose.yml`, `deploy/**` build recipes, `.env.example`).
- **notices**: SHA-256 tree hash + file count of the companion notice bundle in
  `deploy/notices/` (bound through `release/v0.1.1/notices-files.sha256`).
- **images** (api, web, postgres): tag, Docker image ID, OCI config digest,
  `docker save` tar SHA-256/size, RepoTags, layer count, created timestamp,
  platform, docker-save manifest hash.
- **SBOM** per image: SHA-256/size, CycloneDX spec version, component count,
  serial number, metadata timestamp, Trivy `ImageID` (== OCI config digest),
  `RepoTag`, canonical component-set hash.
- **provenance**: Dockerfile/compose hashes, base-image refs/IDs/config digests
  + base SBOMs, SBOM tool/DB info, reproducibility results, cosign version.
  This is signer-asserted build metadata, **not** an attested SLSA statement.
- **signing**: public-key fingerprint, signing-config hash, offline flags.

Each image also has a `release/v0.1.1/descriptors/<role>.descriptor.json`
(manifest entry + manifest SHA-256), signed with the same key.

## Files

| Path | Role |
|---|---|
| [`verify_public_release.py`](verify_public_release.py) | **Public** clean-checkout verifier: signature, key pin, descriptors, SBOM, source/notices hashes, private-key guard; optional tars/Docker checks. |
| [`verify-public-release.sh`](verify-public-release.sh) | Convenience wrapper for the public verifier. |
| `release_lib.py` | Pure-stdlib helpers: tree hash, tar/CDX inspection, cosign runner, key fingerprints. |
| `validate_sboms.py` | CycloneDX schema validation and SBOM/manifest binding checks. |
| `verify-release.ps1` / `verify-release.sh` | Maintainer-side verification wrappers with the release public-key pin; they require the full internal release materials and are not part of the public verification workflow. |
| `generate_release_key.py`, `sign_release.py`, `build_release_manifest.py`, `generate_final_sboms.py` | **Maintainer-only signing/build tooling.** They require the private release key and/or internal frozen materials, which are not in the public repository. |
| [`../../release-ci/README.md`](../../release-ci/README.md) | CI release gates (frozen image/tar/SBOM/digest consistency, build drift, remote-CI status). |

## Signing operations (maintainers only; not a public workflow)

Signing-key generation, private-key custody, passphrase handling, manifest
re-signing, and internal evidence provisioning are **operational details that
are not part of the public repository**. No private key, passphrase, `.env`
secret or private key path is committed, shipped, or required for public
verification.

At a high level, a signed release is produced by: freezing the three image
tarballs and SBOMs; building the deterministic public manifest; signing the
manifest and per-image descriptors offline with the release key; assembling the
public `release/v0.1.1/` bundle; and verifying it from a clean checkout with
`verify_public_release.py`. Any post-signing change to a bound file requires
rebuilding and re-signing the manifest.

## Release gate policy

**Refuse publish if verification fails.** The public verifier exits non-zero on
any bad/missing signature, key-pin mismatch, tar hash/size/config/ID/tag
mismatch, SBOM hash/count/canonical/ImageID/RepoTag mismatch, descriptor content
or signature mismatch, source/notices digest drift, or private-key material in
the bundle. The gate must not be bypassed for a release.

## Known limitations

- No registry-attached image signatures (OCI 1.1 referrers / `cosign sign`); the
  release is not pushed to any registry. The signature is a detached offline
  signature over the manifest and descriptors.
- No Rekor transparency-log entry and no RFC3161 timestamp; no OIDC/Fulcio
  identity. Offline verification therefore needs `--rekor-threshold=0` when
  verifying manually with cosign (cosign warns that tlog verification is
  skipped).
- Key custody is a single local offline key; no HSM/KMS and no dual control.
  This is not independent build provenance, not a registry attestation, and not
  legal/trademark clearance.
- Provenance fields are signer-asserted, not independently attested
  (no SLSA/in-toto).
- The companion notice bundle in `deploy/notices/` is delivered with the public
  source/distribution package; it is **not baked into the frozen images**. See
  [`release/v0.1.1/README.md`](../../../release/v0.1.1/README.md).
