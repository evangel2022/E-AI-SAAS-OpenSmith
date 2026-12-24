# OpenSmith — Third-Party Notices

> **Important — this is the older v0.1.1 notice, retained for history.**
> The **final companion notice bundle** for the OpenSmith v0.1.1 hardened
> Release Candidate is
> [`deploy/notices/THIRD_PARTY_NOTICES.md`](deploy/notices/THIRD_PARTY_NOTICES.md),
> with OS package disclosures in
> [`deploy/notices/OS_PACKAGES.md`](deploy/notices/OS_PACKAGES.md) /
> [`deploy/notices/OS_PACKAGES.csv`](deploy/notices/OS_PACKAGES.csv) and
> license texts under [`deploy/notices/licenses/`](deploy/notices/licenses/).
> The frozen images (`opensmith-api:0.1.1-public`, `opensmith-web:0.1.1-public`)
> still carry **this older notice** (or none for postgres); the companion
> bundle was **not baked into the frozen images**. Read the companion bundle
> for the current scope, gaps and legal caveats.
>
> This notice is an engineering record — **not legal advice**, and legal
> review is **not approved**. Public release verification and status:
> [`release/v0.1.1/README.md`](release/v0.1.1/README.md).

**Audit date:** 2026-12-24 (Asia/Shanghai, UTC+08:00)
**Applies to:** the historical OpenSmith v0.1.0 baseline audit, retained as the
older v0.1.1 notice. The refreshed v0.1.1 companion bundle is delivered under
`deploy/notices/` (see the note above); raw internal audit reports are not part
of the public repository.

OpenSmith is licensed under the Apache License, Version 2.0 (see
[LICENSE](LICENSE)). Copyright 2026 OpenSmith Contributors.

This file summarizes third-party components used by the project and the
originality/licensing status of project assets. It is an attribution summary
prepared from package manifests, lockfiles, registry metadata, and upstream
license files — **not legal advice**. Full license texts for dependencies remain
with their respective packages and must be preserved when redistributing them.
The status below is historical; anything marked *pending* is not yet verified
against a final manifest. See
[`deploy/notices/THIRD_PARTY_NOTICES.md`](deploy/notices/THIRD_PARTY_NOTICES.md)
for the final companion bundle and its stated gaps.

## Audit status at a glance

| Area | Evidence used | Status |
|---|---|---|
| Frontend runtime + build/test deps | `frontend/package.json` + `frontend/package-lock.json` (lockfile v3, 367 packages), license fields in lockfile | **Verified from lockfile metadata** |
| Browser acceptance tests | `tests/e2e/package.json` + `tests/e2e/package-lock.json` (6 packages) | **Verified from lockfile metadata** |
| Python SDK | `sdks/python/pyproject.toml` (runtime `httpx`; dev `pytest`, `pytest-cov`) | **Direct deps verified from manifest + PyPI metadata; no Python lockfile — transitive set not pinned** |
| TypeScript SDK | `sdks/typescript/package.json` + `sdks/typescript/package-lock.json` (187 packages) | **Verified: zero runtime deps; all 187 packages dev-only, permissive** |
| Backend (Python) | `backend/requirements.txt` (runtime, 25 pinned), `backend/requirements-dev.txt` (test-only), `backend/Dockerfile` | **Runtime pins verified from manifest + PyPI/installed metadata; closure checked; 6 unpinned test-only transitives noted** |
| Container base images | `backend/Dockerfile` (`python:3.12-slim`), `frontend/Dockerfile` (`node:22-alpine` build, `nginx:1.27-alpine` runtime), `docker-compose.yml` (`postgres:16-alpine`) | **Verified from Dockerfiles; tags only, no digests; image contents not audited** |
| Project assets | repository scan (`frontend/src`, `frontend/public`, `index.html`) | **Verified: original / OFL fonts / ISC icons only** |

This pass did **not** perform a per-file license-text scan of every npm tarball,
an SBOM generation, or a vulnerability audit. The Python SDK has no lockfile;
the backend pins are verified (see §5) but six test-only transitive packages are
not pinned (they are not installed in the production image).

## 1. Frontend dependencies (verified — `frontend/package-lock.json`)

The application is a React + TypeScript + Vite SPA with Tailwind and Radix UI
primitives. Versions below are the resolved versions in `frontend/package-lock.json`
at audit time; the lockfile license field is the source of each SPDX identifier.

### Runtime dependencies (`dependencies`)

| Package | Resolved | License | Used for |
|---|---|---|---|
| `react` | 19.3.1 | MIT | UI runtime |
| `react-dom` | 19.3.1 | MIT | DOM renderer |
| `react-router-dom` | 6.30.6 | MIT | Client-side routing |
| `recharts` | 2.15.4 | MIT | Dashboard charts |
| `lucide-react` | 0.468.0 | ISC | Icon components |
| `@radix-ui/react-alert-dialog` | 1.2.6 | MIT | Accessible UI primitive |
| `@radix-ui/react-dialog` | 1.3.6 | MIT | Accessible UI primitive |
| `@radix-ui/react-dropdown-menu` | 2.3.1 | MIT | Accessible UI primitive |
| `@radix-ui/react-label` | 2.1.21 | MIT | Accessible UI primitive |
| `@radix-ui/react-select` | 2.5.1 | MIT | Accessible UI primitive |
| `@radix-ui/react-separator` | 1.2.4 | MIT | Accessible UI primitive |
| `@radix-ui/react-slot` | 1.5.4 | MIT | Accessible UI primitive |
| `@radix-ui/react-switch` | 1.4.6 | MIT | Accessible UI primitive |
| `@radix-ui/react-tabs` | 1.2.6 | MIT | Accessible UI primitive |
| `@radix-ui/react-tooltip` | 1.5.1 | MIT | Accessible UI primitive |
| `clsx` | 2.1.1 | MIT | Conditional class names |
| `tailwind-merge` | 2.6.2 | MIT | Tailwind class merging |
| `@fontsource-variable/inter` | 5.3.2 | **OFL-1.1** | Bundled Inter variable font (see Appendix A) |
| `@fontsource-variable/jetbrains-mono` | 5.3.1 | **OFL-1.1** | Bundled JetBrains Mono variable font (see Appendix A) |

### Build / test dependencies (`devDependencies`, not part of the runtime bundle)

| Package | Resolved | License | Used for |
|---|---|---|---|
| `typescript` | 5.7.3 | Apache-2.0 | Type checking / compilation |
| `vite` | 6.4.6 | MIT | Dev server / production build |
| `@vitejs/plugin-react` | 4.7.0 | MIT | Vite React plugin |
| `vitest` | 3.2.7 | MIT | Unit tests |
| `@testing-library/react` | 16.3.3 | MIT | Component tests |
| `@testing-library/jest-dom` | 6.10.0 | MIT | DOM matchers |
| `@testing-library/user-event` | 14.6.15 | MIT | Simulated user events |
| `jsdom` | 26.1.0 | MIT | Test DOM environment |
| `tailwindcss` | 3.4.19 | MIT | CSS utility framework |
| `postcss` | 8.5.35 | MIT | CSS transform pipeline |
| `autoprefixer` | 10.7.1 | MIT | CSS vendor prefixes |
| `@types/node` | 22.20.8 | MIT | Type declarations |
| `@types/react` | 19.3.4 | MIT | Type declarations |
| `@types/react-dom` | 19.3.0 | MIT | Type declarations |

### Transitive dependency license summary (all 367 lockfile packages)

`frontend/package-lock.json` contains **367 packages** total; every package has a
`license` field. Distribution of those fields:

| License (lockfile SPDX string) | Count |
|---|---:|
| MIT | 323 |
| ISC | 25 |
| Apache-2.0 | 7 |
| BSD-3-Clause | 4 |
| BSD-2-Clause | 2 |
| OFL-1.1 | 2 |
| 0BSD | 1 |
| CC-BY-4.0 | 1 |
| MIT AND ISC | 1 |
| MIT-0 | 1 |

Notable non-MIT/ISC transitive components:

| Package | Version | License | Notes |
|---|---|---|---|
| `@fontsource-variable/inter`, `@fontsource-variable/jetbrains-mono` | 5.3.2 / 5.3.1 | OFL-1.1 | Direct runtime; font files are bundled by the build. See Appendix A. |
| `victory-vendor` | 36.9.2 | MIT AND ISC | Runtime (via `recharts`); permissive. |
| `d3-ease`, `react-transition-group` | 3.0.2 / 4.4.5 | BSD-3-Clause | Runtime (chart/animation transitive deps). |
| `tslib` | 2.9.1 | 0BSD | Runtime transitive. |
| `caniuse-lite` | 1.0.30001835 | CC-BY-4.0 | Build-time (`browserslist`); attribution required if redistributed; not shipped in the SPA bundle. |
| `@csstools/color-helpers` | 5.1.0 | MIT-0 | Dev transitive. |
| `aria-query`, `baseline-browser-mapping`, `didyoumean`, `expect-type`, `ts-interface-checker`, `xml-name-validator` | — | Apache-2.0 | Dev transitive. |
| `entities`, `webidl-conversions` | — | BSD-2-Clause | Dev transitive. |
| `source-map-js`, `tough-cookie` | — | BSD-3-Clause | Dev transitive. |
| `caniuse-lite` data, `typescript` | — | CC-BY-4.0 / Apache-2.0 | See rows above. |

No GPL/AGPL/LGPL-licensed package was found in the frontend lockfile. The
lockfile records version/license metadata only; individual upstream LICENSE
files were not re-read for all 367 packages during this pass.

## 2. Browser acceptance tests (verified — `tests/e2e/package-lock.json`)

Dev-only; not part of the distributed application. Playwright browsers are
downloaded separately by the tooling and are not vendored in this repository.

| Package | Resolved | License |
|---|---|---|
| `@playwright/test` | 1.66.1 | Apache-2.0 |
| `playwright` | 1.66.1 | Apache-2.0 |
| `playwright-core` | 1.66.1 | Apache-2.0 |
| `typescript` | 5.9.3 | Apache-2.0 |
| `@types/node` | 22.20.8 | MIT |
| `undici-types` | 6.21.0 | MIT |

## 3. Python SDK (`sdks/python`)

`sdks/python/pyproject.toml` (re-verified 12:52:27 +08:00): distribution
`opensmith-sdk`, import `opensmith`, license `Apache-2.0` (SPDX expression,
`license-files = ["LICENSE"]`, no legacy license classifier), requires
Python >= 3.10. The SDK README states it is not published to PyPI in v0.1.0.

| Package | Constraint | License (PyPI metadata) | Scope |
|---|---|---|---|
| `httpx` | `>=0.24,<1` | BSD-3-Clause | **Runtime dependency** (only direct runtime dep) |
| `pytest` | `>=7.4` | MIT | Dev/test extra |
| `pytest-cov` | `>=4.1` | MIT | Dev/test extra |
| `setuptools` | `>=77` (build-system) | MIT | Build only |

Transitive packages of `httpx` observed from PyPI metadata at audit time (latest
releases; **not pinned** because the SDK has no lockfile): `anyio` (MIT),
`certifi` (MPL-2.0), `httpcore` (BSD-3-Clause), `h11` (MIT), `idna` (BSD-3-Clause),
`typing-extensions` (PSF-2.0, conditional). Dev extras bring `coverage`
(Apache-2.0), `pluggy` (MIT), `iniconfig` (MIT), and `packaging`
(Apache-2.0 OR BSD-2-Clause) among others. A pinned environment/lockfile audit
is pending; no incompatible license was identified in the metadata.

## 4. TypeScript SDK (`sdks/typescript`)

**Verified** from `sdks/typescript/package.json` and
`sdks/typescript/package-lock.json` (lockfile v3, 187 packages):
name `opensmith-sdk`, version 0.1.0, license `Apache-2.0`, **zero runtime
dependencies** (no `dependencies` field), `files` includes `LICENSE` and
`README.md`, `engines.node >=18`. All 187 lockfile packages are dev/test-only.
Its README states the package is not published to npm in v0.1.0.

Direct devDependencies:

| Package | Resolved | License |
|---|---|---|
| `@types/node` | 22.20.8 | MIT |
| `tsup` | 8.5.1 | MIT |
| `tsx` | 4.23.16 | MIT |
| `typescript` | 5.9.3 | Apache-2.0 |
| `vitest` | 2.1.9 | MIT |

Lockfile license distribution: 180 MIT, 3 Apache-2.0, 2 BSD-3-Clause, 2 ISC.
Non-MIT/ISC packages: `typescript`, `expect-type`, `ts-interface-checker`
(Apache-2.0); `source-map`, `source-map-js` (BSD-3-Clause). No GPL/AGPL/LGPL
package. Dev-only; not shipped in the SDK's runtime bundle.

## 5. Backend (Python) — verified pinned manifests

`backend/requirements.txt` (runtime, installed into the production image),
`backend/requirements-dev.txt` (`-r requirements.txt` plus test-only packages;
not installed in the image), and `backend/Dockerfile` were present and final at
the refresh pass (12:32–12:33 +08:00). **There is no `pyproject.toml` or lockfile
for the backend**; reproducibility rests on the pinned requirement files.
Versions and license names below were verified from PyPI JSON for the exact
pinned versions and cross-checked against installed `*.dist-info/METADATA`
(`License-Expression` / `License` / `License-File` fields) in `backend/.venv`.

### 5.1 Runtime (`backend/requirements.txt`, 25 pinned packages, Python 3.12 Linux)

| Package | Pin | License | Role |
|---|---|---|---|
| `fastapi` | 0.168.4 | MIT | Web API framework |
| `starlette` | 1.11.2 | BSD-3-Clause | ASGI framework (FastAPI dep) |
| `pydantic` | 2.14.4 | MIT | Validation/models |
| `pydantic-core` | 2.50.5 | MIT | Pydantic core |
| `pydantic-settings` | 2.16.4 | MIT | Settings |
| `sqlalchemy` | 2.1.10 | MIT | ORM/SQL |
| `psycopg` | 3.3.11 | **LGPL-3.0-only** | PostgreSQL driver (`psycopg[binary]`) |
| `psycopg-binary` | 3.3.11 | **LGPL-3.0-only** | Binary wheel for psycopg (bundled libpq) |
| `alembic` | 1.20.1 | MIT | Migrations |
| `uvicorn` | 0.58.0 | BSD-3-Clause | ASGI server |
| `opentelemetry-proto` | 1.46.2 | Apache-2.0 | OTLP protobuf definitions |
| `protobuf` | 7.37.1 | BSD-3-Clause | Protobuf runtime |
| `googleapis-common-protos` | 1.76.0 | Apache-2.0 | Google API protos (transitive) |
| `opentelemetry-api` | 1.46.2 | Apache-2.0 | OTel API (transitive) |
| `annotated-doc` | 0.0.7 | MIT | Transitive |
| `annotated-types` | 0.8.0 | MIT | Transitive |
| `anyio` | 4.16.0 | MIT | Transitive |
| `click` | 8.5.1 | BSD-3-Clause | Transitive (uvicorn) |
| `h11` | 0.16.0 | MIT | Transitive |
| `idna` | 3.22 | BSD-3-Clause | Transitive |
| `Mako` | 1.4.3 | MIT | Transitive (alembic) |
| `MarkupSafe` | 3.0.4 | BSD-3-Clause | Transitive |
| `python-dotenv` | 1.2.4 | BSD-3-Clause | Transitive |
| `typing-inspection` | 0.4.5 | MIT | Transitive |
| `typing_extensions` | 4.16.0 | PSF-2.0 | Transitive |

Runtime license totals: MIT 12, BSD-3-Clause 7, Apache-2.0 3,
LGPL-3.0-only 2, PSF-2.0 1. `psycopg` and `psycopg-binary` are the only
copyleft-licensed runtime components (weak copyleft, separate library — see
the final companion notice bundle). `PyJWT`, `psycopg-pool`, OTel exporters, and
`pytest` are **not** in the runtime requirements. The pinned list was checked
against the non-extra `requires_dist` closure of the top-level pins for
Python 3.12/Linux (computed closure: 24 packages); all 24 are pinned, and the
list additionally pins `googleapis-common-protos` 1.76.0, which is not in the
runtime closure (it is required by the test-only OTLP exporter) — harmless and
Apache-2.0. Platform-only extras such as `tzdata` on Windows and `tomli` on
Python < 3.11 are excluded by markers.

### 5.2 Test/development only (`backend/requirements-dev.txt`; not in the image)

| Package | Pin | License |
|---|---|---|
| `pytest` | 9.2.0 | MIT |
| `httpx` | 0.29.0 | BSD-3-Clause |
| `opentelemetry-sdk` | 1.46.2 | Apache-2.0 |
| `opentelemetry-exporter-otlp-proto-http` | 1.46.2 | Apache-2.0 |
| `certifi` | 2026.11.20 | **MPL-2.0** |
| `httpcore` | 1.0.9 | BSD-3-Clause |
| `opentelemetry-exporter-http-transport` | 0.67b2 | Apache-2.0 |
| `opentelemetry-exporter-otlp-common` | 0.67b2 | Apache-2.0 |
| `opentelemetry-exporter-otlp-proto-common` | 1.46.2 | Apache-2.0 |
| `opentelemetry-semantic-conventions` | 0.67b2 | Apache-2.0 |
| `requests` | 2.34.2 | Apache-2.0 |

**Unpinned test/development transitives:** `requirements-dev.txt` does not pin
six packages that pip installs transitively for the test environment —
`iniconfig` 2.3.1 (MIT), `packaging` 26.4 (Apache-2.0 OR BSD-2-Clause), `pluggy`
1.7.0 (MIT), `Pygments` 2.21.1 (BSD-2-Clause), `charset-normalizer` 3.5.3 (MIT),
and `urllib3` 2.8.1 (MIT) (versions observed in the local Windows test venv at
audit time; Linux resolution may differ). Windows-only `colorama` 0.4.6
(BSD-3-Clause) and `tzdata` 2026.6 (Apache-2.0) also appeared in that venv.
None of these are installed into the production image, which installs only
`requirements.txt`. A fully pinned test lockfile would be needed for exact
reproducibility; it does not affect what ships.

No GPL/AGPL runtime dependency is present; MPL-2.0 (`certifi`) and
LGPL-3.0-only (`psycopg`, `psycopg-binary`) are the only non-permissive
identifiers, both in the "separate, unmodified dependency" category discussed
in the final companion notice bundle.

## 6. Container base images (verified from Dockerfiles)

All Dockerfiles/compose files were verified at 12:32–12:49 +08:00:

- `backend/Dockerfile`: `FROM python:3.12-slim` (API and Worker share the image;
  production image installs only `requirements.txt`; no build stage).
- `frontend/Dockerfile`: two stages — `FROM node:22-alpine AS build` (runs
  `npm ci` + `npm run build`; Node.js and all frontend devDependencies stay in
  the build stage, not in the runtime image) and `FROM nginx:1.27-alpine AS
  runtime` (copies the static `dist/`, `nginx.conf`, and security-header
  snippet; serves the SPA and proxies `/api/` to `http://opensmith_api`).
- `docker-compose.yml`: `postgres:16-alpine`.

All images are referenced by tag only; **no digest pinning**. Tag-only is
acceptable for local Compose use; digest pinning is optional hardening for
reproducible deployments.

| Image | Used by | Upstream license notes |
|---|---|---|
| `postgres:16-alpine` | PostgreSQL database | PostgreSQL License (permissive) for PostgreSQL; Alpine base components under their own licenses (e.g. musl MIT, BusyBox GPL-2.0). |
| `python:3.12-slim` | API and Worker (**verified in `backend/Dockerfile`**) | Python Software Foundation License / PSF-2.0; Debian base components under their own licenses (e.g. GPL/LGPL for system libraries). |
| `node:22-alpine` | Frontend build stage (**verified in `frontend/Dockerfile`**, not in runtime image) | Node.js MIT; Alpine components under their own licenses. |
| `nginx:1.27-alpine` | Frontend runtime (**verified in `frontend/Dockerfile`**) | nginx BSD-2-Clause; Alpine components under their own licenses. |

These images are not vendored in this repository. **A package-level audit of
image contents (Alpine packages, Python/Node system libraries) was not
performed.** Before publishing images, consider pinning digests, retain upstream
notices, and review obligations from Alpine packages and compiled wheels
(including psycopg's LGPL-3.0-only terms). The web runtime image serves the
built SPA, which includes the bundled OFL font files — ship the font notices
(Appendix A) with it.

## 7. Standard tooling (not redistributed)

Git, Python, Node.js, npm, Docker/Compose, PostgreSQL client tools used by
backup/restore scripts, GitHub CLI (research only), and Playwright are standard
tooling. Their licenses govern the tools themselves; they are not bundled as
project code. The Apache License 2.0 text is fetched from
<https://www.apache.org/licenses/LICENSE-2.0.txt>; see [LICENSE](LICENSE).

## 8. Project assets and generated content

- **Logo / wordmark / favicon**: original inline SVG "forge" hex logomark in
  `frontend/src/components/brand/logo.tsx`, original wordmark, and
  `frontend/public/favicon.svg` (hexagon mark with a teal gradient), created
  for this project. Not copied from another product.
- **UI and design**: original React/Tailwind implementation in `frontend/src`.
  No third-party UI kit assets, images, illustrations, or marketing copy from
  other products are bundled.
- **Icons**: rendered from `lucide-react` 0.468.0 under the **ISC** license
  (Lucide Contributors). No icon files were copied from another product.
- **Fonts**: **Inter** (Copyright 2016 The Inter Project Authors,
  <https://github.com/rsms/inter>) and **JetBrains Mono** (Copyright 2020 The
  JetBrains Mono Project Authors, <https://github.com/JetBrains/JetBrainsMono>),
  bundled via the `@fontsource-variable/*` npm packages under **SIL Open Font
  License 1.1**. They are open-source font packages, not fonts copied from
  another product. The OFL-1.1 text is reproduced in Appendix A; retain the
  copyright notices and license with any distribution containing the font files.
- **Screenshots** (`docs/screenshots/*.png`, if present): captures of this
  project's own console running with synthetic demo data; no customer data or
  third-party product UI.
- **Demo data / mock provider**: synthetic, generated by the project's own demo
  scripts and mock model; not copied from a third party. Price reference table
  entries are project-authored estimates with public source links, not vendor
  proprietary data.
- **Documentation**: written for this project. External names are cited
  factually (e.g. in the brand-risk note); no paragraphs were copied from other
  projects.
- **External images / CDN assets**: none referenced. A scan of `frontend/src`,
  `frontend/public`, and `frontend/index.html` found no external asset URLs; no
  Google Fonts, CDN scripts, or remote images are loaded.

## 9. Trademarks and non-affiliation

No third-party trademarks are claimed. OpenSmith claims no trademark rights and
makes no claim of exclusivity; see [README.md](README.md).
Names such as LangSmith, LangGraph, OpenTelemetry, PostgreSQL, React, Docker,
and others are the property of their respective owners and are used only for
factual identification or compatibility description. This project is not
affiliated with, endorsed by, or sponsored by any other project or product named
OpenSmith / Open Smith, or by the owners of the third-party dependencies listed
here.

## 10. Redistribution checklist (recommended before publishing binaries/images)

1. Ship [LICENSE](LICENSE), this notice, and the notices of all runtime
   dependencies. This file is a summary — it is not a substitute for the full
   license texts. Generate a consolidated license bundle from the final
   lockfiles (npm, Python) before publishing images or packages.
2. Include the OFL-1.1 text and Inter/JetBrains Mono copyright lines with any
   bundled font files (Appendix A).
3. Preserve BSD/Apache/ISC/MIT copyright and permission notices for runtime
   dependencies (e.g. React, Recharts and its D3/victory-vendor transitive
   deps, Lucide, OpenTelemetry, FastAPI, Starlette, SQLAlchemy, Uvicorn,
   Pydantic, Alembic, protobuf, requests).
4. For psycopg (LGPL-3.0-only) in distributed container images: include the
   LGPL text and notices, make the corresponding source available (or a written
   offer), and do not prevent replacement of the library. For certifi
   (MPL-2.0), retain notices and make its source available if files are
   modified. For `caniuse-lite` (CC-BY-4.0), retain attribution if its data is
   redistributed (it is dev-only in the normal build).
5. Do not use dependency authors' names or logos to endorse OpenSmith; observe
   BSD/Apache non-endorsement clauses.

## 11. Limitations of this notice

- Frontend/e2e/TypeScript SDK licenses are read from lockfile metadata; upstream
  LICENSE files were spot-checked for the fonts only.
- Backend licenses are read from PyPI metadata for the exact pins and
  cross-checked against installed `dist-info/METADATA`; backend upstream LICENSE
  files were not re-read individually. The Python SDK has no lockfile.
- Docker base image references are verified, but no exhaustive audit of image
  contents (Alpine packages, system libraries, wheel contents), no SBOM, no
  CVE/vulnerability scan, and no legal opinion was produced.
- "License" fields in package metadata are self-reported by package authors;
  they were not independently verified against every upstream LICENSE file.

## Appendix A — SIL Open Font License 1.1 (Inter and JetBrains Mono)

Copyright notices for the bundled font packages:

- Inter: **Copyright 2016 The Inter Project Authors** (<https://github.com/rsms/inter>)
- JetBrains Mono: **Copyright 2020 The JetBrains Mono Project Authors** (<https://github.com/JetBrains/JetBrainsMono>)

The following license text is reproduced from the `@fontsource-variable/inter`
and `@fontsource-variable/jetbrains-mono` packages (identical OFL-1.1 text) and
applies to those font files. It does not apply to OpenSmith's own source code or
original assets, which are licensed under Apache-2.0.

```text
-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```
