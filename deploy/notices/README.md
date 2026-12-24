# OpenSmith v0.1.1 — Consolidated Notice Bundle (`deploy/notices/`)

**Engineering notice bundle for OpenSmith v0.1.1 · NOT LEGAL ADVICE · LEGAL REVIEW NOT APPROVED.**

This directory is the shippable consolidated third-party notice bundle for OpenSmith
v0.1.1, prepared on 2026-12-24 from the frozen final SBOMs, image APK databases, the
v0.1.1 license corpus and upstream license texts. It currently contains **469 files**:
461 license/notice files, 5 bundle/project documents, `LICENSE_COMPLIANCE_MATRIX.csv`, `BUNDLE_MANIFEST.csv` and `SHA256SUMS`. **It is not
currently baked into the frozen images** (no image was modified/rebuilt) and it is
**not** a legal opinion or a source-offer package.

Contents:
- `LICENSE` — project Apache-2.0 license (verbatim; sha256 3ccc6dd7…).
- `THIRD_PARTY_NOTICES.md` — full notice document for this bundle; read its scope,
  gaps, LGPL/MPL/OFL obligations and legal item first.
- `OS_PACKAGES.md` / `OS_PACKAGES.csv` — final-image Alpine OS package notice list
  (155 rows: api 38, web 71, postgres 46) with declared license, origin, upstream URL,
  aports commit, text status and text path. 146 rows are METADATA_ONLY (no per-package
  copyright notice/source text); 7 TEXT_INCLUDED (nginx + 5 modules COPYRIGHT from the
  web image; libgd upstream COPYING); 2 UNKNOWN virtual meta packages.
- `licenses/` — 461 text/notice files (453 earlier texts plus 6 Rollup `LICENSE-APACHE`/`LICENSE-MIT` texts and 2 key-license status/extra texts; ~1.8 MB):
  - `npm/`, `python/`, `KEY-LICENSE-TEXTS/` — prior v0.1.1 corpus (403 files) + new
    npm gap texts (victory-vendor MIT+ISC, esbuild ×4, saxes, dlv/stackback canonical
    MIT + status notes);
  - `spdx/` — 32 canonical SPDX license texts (GPL/LGPL/MPL/Apache/MIT/BSD/…);
  - `os/nginx/` — 6 nginx/module COPYRIGHT texts extracted from the final web image;
  - `os/libgd-COPYING.txt`, `os/Public-Domain-NOTE.txt`.
- `BUNDLE_MANIFEST.csv` — per-file manifest (path, bytes, SHA-256, group, whether the
  file is referenced by the 704-row component licence matrix).
- `SHA256SUMS` — SHA-256 checksums for **all bundle files except itself** (468 entries);
  verify from the repository root with
  `sha256sum -c deploy/notices/SHA256SUMS`.
- `LICENSE_COMPLIANCE_MATRIX.csv` — 704-row component license matrix included in this bundle;
  its license-text paths are repository-root-relative (`deploy/notices/licenses/...`).

**Known gaps (do not overclaim):** no per-package OS copyright notices or written
source offer; `aom-libs` custom AOM patent license not obtained; `dlv`/`stackback`
upstream have no license file (canonical MIT only); 2 meta packages + base-only
Go/gosu/qrcode-terminal unknown; no Apache runtime NOTICE files collected; frozen
images still carry the old v0.1.1 notice (or none for postgres); no attorney review.

Integrity and verification: `deploy/notices/SHA256SUMS`, `deploy/notices/BUNDLE_MANIFEST.csv`,
and the release manifests/checksum lists under `release/v0.1.1/` (`notices-files.sha256`,
`release-manifest.json`). The bundle is distributed with the release source; it is not
baked into the frozen images.
