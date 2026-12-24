# OpenSmith release signing keys (public material only)

This directory contains **public** verification material for OpenSmith release
signatures. **No private key or passphrase is stored in this repository.**
Private key material is never committed, packaged in the public bundle, or
documented with a repository path; signing-key custody and rotation are
operational details that are **not part of the public repository**.

| File | Purpose |
|---|---|
| `opensmith-release-v0.1.1.pub.pem` | Public ECDSA P-256 verification key for the v0.1.1 release manifest + per-image descriptors (Sigstore cosign `sign-blob`, offline local-key mode). |
| `signing-config-no-tlog.json` | Offline cosign signing config (`rekorTlogConfig: {}`, `tsaConfig: {}`), so `cosign sign-blob` does **not** upload to Rekor or request an RFC3161 timestamp. |
| `release-key.json` | Key metadata: fingerprint, PEM/SPKI SHA-256, algorithm, creation time, custody/rotation notes. Not signed itself — the fingerprints are also bound inside the signed release manifest and published in `release/v0.1.1/SIGNATURE-INFO.json` and `release/v0.1.1/README.md`. |

## v0.1.1 key

- Key ID: `opensmith-release-v0.1.1`
- Algorithm: ECDSA P-256 (`ecdsa-sha2-256-nistp256`)
- Public key PEM SHA-256: `bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2`
- SPKI DER SHA-256 / fingerprint: `SHA256:86:35:DD:BC:77:88:B6:E1:0B:06:9D:2F:C4:D2:39:2C:84:6D:F5:44:A5:17:A1:38:B9:D7:AC:CA:E8:09:BA:FA`
- Created: 2026-12-24 (cosign v3.1.7)

The private key and passphrase are held offline by the release operator, outside
this repository and outside the public verification bundle. Custody is a single
local key (no HSM/KMS, no dual control). See
[`../../release/v0.1.1/README.md`](../../release/v0.1.1/README.md) for public
verification, the trust boundary and release status, and
[`../public-release/signing/README.md`](../../scripts/public-release/signing/README.md)
for the public verification workflow.

## What this key does and does not prove

- **Does:** the holder of the private key signed the exact release manifest
  (image IDs, tar/config digests, SBOM hashes, source/evidence tree hashes,
  provenance metadata) and one descriptor per image; any modification of
  those bytes makes `cosign verify-blob` fail.
- **Does not:** prove who the holder is (no OIDC/Fulcio identity, no Rekor
  transparency-log entry, no RFC3161 trusted timestamp), prove registry
  attachment, or independently attest the build provenance (no SLSA/in-toto
  attestation). The signature is only as trustworthy as the distribution of
  the public key fingerprints above.

## Rotation

1. Generate a new key pair offline, and publish only the new public key
   (e.g. `opensmith-release-v0.1.2.pub.pem`). Never delete old public keys —
   they are needed to verify old releases.
2. Update the hard-coded public-key pin in the release verification scripts,
   `release-key.json`, and the signed manifest/descriptor set.
3. Rebuild and re-sign the release manifest and per-image descriptors; the
   manifest binds the new public-key fingerprints.
4. Re-run public verification and negative tests; publish the new fingerprint
   out-of-band.
