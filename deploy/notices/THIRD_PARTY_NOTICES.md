# OpenSmith v0.1.1 — Third-Party Notices and License Bundle

**Prepared:** 2026-12-24  
**Scope:** OpenSmith v0.1.1 source tree, the three frozen final images
(`opensmith-api:0.1.1-public`, `opensmith-web:0.1.1-public`, `opensmith-postgres:0.1.1-public`),
the Python and TypeScript SDK packages, and the base/build images referenced by their SBOMs.

> **STATUS: ENGINEERING NOTICE COLLECTION — NOT LEGAL ADVICE. LEGAL REVIEW IS NOT APPROVED.**
> No attorney has reviewed or approved this bundle, the project's distribution model, or any
> compatibility / source-offer position below. This bundle was prepared by engineers from SBOMs,
> package metadata, image contents and upstream license texts. It is not a legal opinion and must
> not be represented as legal clearance. See §6.

This directory is the **companion notice bundle** delivered with the OpenSmith v0.1.1 source and
distribution package. It is **not baked into the frozen container images** (no frozen image was
modified or rebuilt); see §3 for the relationship between the images and this bundle.

## 1. Bundle contents

| File | What it is |
|---|---|
| [LICENSE](LICENSE) | Project Apache-2.0 license, copied verbatim from the repository root ([`../../LICENSE`](../../LICENSE)) |
| [README.md](README.md) | Bundle scope, contents, verification and known gaps |
| [OS_PACKAGES.md](OS_PACKAGES.md) / [OS_PACKAGES.csv](OS_PACKAGES.csv) | Per-image Alpine OS package notice list: package, version, declared license, origin, upstream URL, aports commit, text status and text path |
| [LICENSE_COMPLIANCE_MATRIX.csv](LICENSE_COMPLIANCE_MATRIX.csv) | 704-row component matrix (deduplicated by ecosystem + name + version; scopes merged): package, version, source, license, license-text path, obligations, distribution scope, status, notes. License-text paths are **repository-root-relative** (`deploy/notices/licenses/...`) |
| [BUNDLE_MANIFEST.csv](BUNDLE_MANIFEST.csv) | Per-file manifest: path, bytes, SHA-256, group, matrix reference and historical provenance flags |
| [SHA256SUMS](SHA256SUMS) | SHA-256 checksums for the bundle; verify from the repository root with `sha256sum -c deploy/notices/SHA256SUMS` |
| [`licenses/`](licenses/) | License texts and notices: `npm/`, `python/`, `spdx/` (canonical SPDX texts), `KEY-LICENSE-TEXTS/` (key third-party texts), `os/` (nginx/module COPYRIGHT extracts, libgd COPYING, public-domain note), plus upstream-absent status notes |
| [release/v0.1.1](../../release/v0.1.1/README.md) | Public release verification bundle: SBOMs, release manifest, signatures and verification instructions |

Final-image CycloneDX SBOMs referenced by this bundle are in
[`release/v0.1.1/sbom/`](../../release/v0.1.1/sbom/):
[`container-api.cdx.json`](../../release/v0.1.1/sbom/container-api.cdx.json),
[`container-web.cdx.json`](../../release/v0.1.1/sbom/container-web.cdx.json),
[`container-postgres.cdx.json`](../../release/v0.1.1/sbom/container-postgres.cdx.json);
base-image SBOMs are in [`release/v0.1.1/sbom/base/`](../../release/v0.1.1/sbom/base/).

## 2. What is being distributed

| Artifact | OS | Third-party runtime content |
|---|---|---|
| `opensmith-api:0.1.1-public` | Alpine 3.25.1 | 25 PyPI packages (incl. `psycopg`/`psycopg-binary` 3.3.11) + 38 APK packages (37 real + `.python-rundeps` meta) |
| `opensmith-web:0.1.1-public` | Alpine 3.24.4 | 71 APK packages + built SPA (99 npm runtime components, 12 `.woff2` Inter/JetBrains Mono assets) |
| `opensmith-postgres:0.1.1-public` | Alpine 3.25.1 | 46 APK packages (45 real + `.postgresql-rundeps` meta; PostgreSQL 16 etc.) |

The 704-row matrix covers the final images, the Python/TypeScript SDK packages, frontend
runtime/dev closures, and base/build-image packages. Matrix status counts:
`EXISTING_TEXT` 389, `TEXT_INCLUDED` 13, `METADATA_ONLY` 294, `UNKNOWN` 8; 522 rows carry a
license-text path (563 references to 440 unique files). Scope partitions: 241 runtime,
269 non-runtime/dev, 194 base-only.

## 3. Relationship to the frozen images

- The API and web images already contain the project `LICENSE` and an **older** third-party
  notice document whose appendices include LGPL-3.0, MPL-2.0 and OFL-1.1 texts. That old
  document describes the pre-hardening Debian/Alpine images and does **not** include the
  Alpine OS notice list or all npm texts.
- The PostgreSQL image contains no license/notice files at all.
- **This bundle is the corrected, complete companion notice set for the v0.1.1 distribution.**
  It is delivered with the source/distribution package and is not embedded in the frozen
  images. Embedding it in the images requires a future image build; that was outside the
  frozen-image boundary for this release.
- Where this document, `OS_PACKAGES.*` or `LICENSE_COMPLIANCE_MATRIX.csv` differ from the
  old in-image notice, **this bundle is authoritative for the v0.1.1 distribution**; the
  in-image copy is retained only because the images are frozen.

## 4. Key obligations and components

| Component(s) | License (declared / SPDX) | Obligation / handling |
|---|---|---|
| OpenSmith project | Apache-2.0 | Include [LICENSE](LICENSE); retain copyright/attribution notices; state changes if modified; no trademark grant. No repository-root `NOTICE` file exists. |
| `psycopg` / `psycopg-binary` 3.3.11 (API runtime) | LGPL-3.0-only | Include LGPL-3.0 text and notices; provide corresponding source / relinking information for the library. Texts: [`licenses/KEY-LICENSE-TEXTS/LGPL-3.0-only-psycopg-3.3.11.txt`](licenses/KEY-LICENSE-TEXTS/LGPL-3.0-only-psycopg-3.3.11.txt) and `...-psycopg-binary-3.3.11.txt`. A written source offer and full relinking package have **not** been produced (gap). |
| `certifi` 2026.11.20 (Python SDK runtime) | MPL-2.0 | Include MPL-2.0 text and source/notice information. Text: [`licenses/KEY-LICENSE-TEXTS/MPL-2.0.txt`](licenses/KEY-LICENSE-TEXTS/MPL-2.0.txt). MPL-2.0 also applies to `ca-certificates` packages in the images (metadata-only; see matrix). |
| Inter, JetBrains Mono (web fonts, 12 `.woff2` in the web image) | OFL-1.1 | Include OFL-1.1 texts and copyright notices; respect Reserved Font Names / no-sale conditions. Texts: [`licenses/KEY-LICENSE-TEXTS/OFL-1.1-Inter.txt`](licenses/KEY-LICENSE-TEXTS/OFL-1.1-Inter.txt), [`...-JetBrainsMono.txt`](licenses/KEY-LICENSE-TEXTS/OFL-1.1-JetBrainsMono.txt). |
| `victory-vendor` 36.9.2 (web runtime) | MIT AND ISC | Include MIT and ISC texts; note on the vendored d3 modules: [`licenses/npm/victory-vendor@36.9.2/`](licenses/npm/) (see matrix row). |
| Alpine OS packages | GPL-2.0-only / GPL-2.0-or-later / LGPL / MPL / MIT / BSD / PostgreSQL / FTL / other declared licenses | [OS_PACKAGES.md](OS_PACKAGES.md) lists each package's declared license, origin and text status. Canonical license texts are in [`licenses/spdx/`](licenses/spdx/). Per-package copyright notices, source archives and a written source offer are **not** included (gap). |
| npm / Python / dev dependencies | MIT, ISC, Apache-2.0, BSD, MPL-2.0, OFL-1.1, etc. | See [`LICENSE_COMPLIANCE_MATRIX.csv`](LICENSE_COMPLIANCE_MATRIX.csv) for the per-component license, text path, obligations and status. |

## 5. Gaps and unresolved items (do not overclaim)

These are engineering disclosures, not legal conclusions:

- **294 `METADATA_ONLY` rows** — license declared in package metadata/SBOM and canonical SPDX
  text supplied, but no upstream per-package copyright file in the corpus: 104 OS runtime,
  13 OS base-only, 174 npm build-stage, 2 npm dev upstream-absent, 1 pip base-only.
- **8 `UNKNOWN` rows** — 2 virtual meta packages in the final images
  (`.python-rundeps`, `.postgresql-rundeps`) and 6 base-only entries (`gosu`, four Go modules,
  `qrcode-terminal`). Status is unknown; no license text claimed.
- **3 npm entries with no upstream license file** — `dlv` 1.1.3 and `stackback` 0.0.2 ×2
  (dev-only): upstream repository and npm tarball contain no license file; canonical SPDX MIT
  text supplied and this absence disclosed.
- **aom-libs** — custom AOM patent license not obtained; marked in the matrix/gaps.
- **Alpine OS packages** — no per-package copyright notices and no source archive or written
  source offer; aports origin/commit pointers are recorded in `OS_PACKAGES.csv`.
- **psycopg/psycopg-binary** — LGPL source offer and wheel-internal file audit not completed.
- **OFL fonts** — font subsetting and Reserved Font Name analysis not audited.
- **Apache-2.0 runtime NOTICE files** — no runtime third-party NOTICE files were found in the
  corpus; this is not a legal conclusion that none are required.
- **Frozen images** — companion bundle not embedded; in-image notice is older; PostgreSQL image
  has none.

## 6. Legal status

**This is an engineering notice compilation, not legal advice. Legal review and trademark
clearance have NOT been obtained or approved.** The `OpenSmith` name is used by other public
projects; this project is not affiliated with them and claims no trademark exclusivity.
Distribution decisions, source-offer positions and compatibility conclusions require
qualified counsel. See [`../../LICENSE`](../../LICENSE) and the repository
[`README.md`](../../README.md) for project status and limitations.

## 7. Verification

From the repository root:

```bash
sha256sum -c deploy/notices/SHA256SUMS
# License-text paths in LICENSE_COMPLIANCE_MATRIX.csv are repository-root-relative:
python - <<'PY'
import csv, pathlib
rows = list(csv.DictReader(open('deploy/notices/LICENSE_COMPLIANCE_MATRIX.csv', encoding='utf-8')))
missing = [p for r in rows for p in r['license_text_path'].split(';') if p and not pathlib.Path(p).is_file()]
print('rows', len(rows), 'missing text paths', len(missing))
PY
```

- `SHA256SUMS` covers all bundle files except itself; `BUNDLE_MANIFEST.csv` is generated alongside it.
- `OS_PACKAGES.md` / `OS_PACKAGES.csv` are generated from the final image APK databases and are
  reconciled 1:1 with the final CycloneDX SBOM package sets.
- Release signatures and SBOM bindings: see [`../../release/v0.1.1/README.md`](../../release/v0.1.1/README.md)
  and run `python scripts/public-release/signing/verify_public_release.py --repo-root .`.

**FINAL LEGAL ITEM:** This is an engineering compilation, not legal advice, and no attorney has
reviewed it. Do not represent it as legal clearance or as a completed source-offer package.
