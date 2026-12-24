# OpenSmith v0.1.1 — Third-Party Licenses and Notices

**Prepared:** 2026-12-24 (Asia/Shanghai). **Applies to:** OpenSmith v0.1.1 source
repository, the locally built images `opensmith-api:0.1.1` / `opensmith-web:0.1.1`
(final frozen builds, see `deploy/images.lock`), and the `opensmith-sdk` Python/
TypeScript packages as built from this tree.

OpenSmith's own code is licensed under the **Apache License, Version 2.0**
(`LICENSE`; Copyright 2026 OpenSmith Contributors). This document is a practical
third-party notice bundle generated from the validated CycloneDX SBOMs in
`reports/v0.1.1/SBOM/`. It is **not legal advice** and does not claim that legal
review is complete or approved. License identifiers come from package metadata;
verbatim upstream texts were collected where available (`SBOM/licenses/`).
See `LICENSE_AUDIT.md` for compatibility analysis, obligations, and known gaps.

## Required key texts (read these first)

| Component(s) | License | Verbatim text in this bundle |
|---|---|---|
| `psycopg` 3.3.11, `psycopg-binary` 3.3.11 (backend runtime) | **LGPL-3.0-only** | Full text: **Appendix A**; copies at `SBOM/licenses/KEY-LICENSE-TEXTS/LGPL-3.0-only-psycopg-3.3.11.txt` and `...-psycopg-binary-3.3.11.txt` |
| `certifi` 2026.11.20 (Python SDK runtime; backend dev/test only) | **MPL-2.0** | Full MPL-2.0 text: **Appendix B** (`.../MPL-2.0.txt`); certifi's own notice: `.../certifi-2026.11.20-LICENSE.txt` |
| `@fontsource-variable/inter` 5.3.2, `@fontsource-variable/jetbrains-mono` 5.3.1 (frontend runtime; fonts bundled in the SPA) | **OFL-1.1** | Full texts: **Appendix C** (`.../OFL-1.1-Inter.txt`, `.../OFL-1.1-JetBrainsMono.txt`) |
| All other source components | MIT / ISC / BSD-2/3 / Apache-2.0 / 0BSD / MIT-0 / PSF-2.0 / `MIT AND ISC` | Per-package texts in `SBOM/licenses/npm/` and `SBOM/licenses/python/` (484/493 source-component entries have a copied license file across 403 unique files; see §8 for the 9 gaps) |

**Note on `certifi`:** in the v0.1.0 review `certifi` was described as test-only. In
v0.1.1 it is a **runtime transitive dependency of the Python SDK** (`httpx` →
`httpcore`/`certifi`); it remains test-only for the backend (not in the api image).
The MPL-2.0 obligations therefore apply to the Python SDK runtime as well.

---

## 1. Backend runtime — `backend/requirements.txt` (26 resolved components)

Installed into `opensmith-api:0.1.1` (API + worker), Python 3.12 / Debian 13.7.
SBOM: `SBOM/backend.cdx.json` (26 components, 26 with license field). The container
also contains base-OS packages and `pip` — see §7.

| Component | Version | License | Source |
|---|---|---|---|
| `Mako` | 1.4.3 | MIT | <https://pypi.org/project/Mako/1.4.3/> |
| `MarkupSafe` | 3.0.4 | BSD-3-Clause | <https://pypi.org/project/MarkupSafe/3.0.4/> |
| `SQLAlchemy` — ORM | 2.1.10 | MIT | <https://pypi.org/project/SQLAlchemy/2.1.10/> |
| `alembic` — migrations | 1.20.1 | MIT | <https://pypi.org/project/alembic/1.20.1/> |
| `annotated-doc` | 0.0.7 | MIT | <https://pypi.org/project/annotated-doc/0.0.7/> |
| `annotated-types` | 0.8.0 | MIT | <https://pypi.org/project/annotated-types/0.8.0/> |
| `anyio` | 4.16.0 | MIT | <https://pypi.org/project/anyio/4.16.0/> |
| `click` | 8.5.1 | BSD-3-Clause | <https://pypi.org/project/click/8.5.1/> |
| `fastapi` — web framework | 0.168.4 | MIT | <https://pypi.org/project/fastapi/0.168.4/> |
| `googleapis-common-protos` | 1.76.0 | Apache-2.0 | <https://pypi.org/project/googleapis-common-protos/1.76.0/> |
| `h11` | 0.16.0 | MIT | <https://pypi.org/project/h11/0.16.0/> |
| `idna` | 3.22 | BSD-3-Clause | <https://pypi.org/project/idna/3.22/> |
| `opentelemetry-api` | 1.46.2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-api/1.46.2/> |
| `opentelemetry-proto` — OTLP protobuf defs | 1.46.2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-proto/1.46.2/> |
| `protobuf` — protobuf runtime | 7.37.1 | BSD-3-Clause | <https://pypi.org/project/protobuf/7.37.1/> |
| `psycopg-binary` — binary wheel for psycopg (**LGPL-3.0-only**) | 3.3.11 | LGPL-3.0-only | <https://pypi.org/project/psycopg-binary/3.3.11/> |
| `psycopg` — PostgreSQL driver (**LGPL-3.0-only**) | 3.3.11 | LGPL-3.0-only | <https://pypi.org/project/psycopg/3.3.11/> |
| `pydantic-settings` — settings | 2.16.4 | MIT | <https://pypi.org/project/pydantic-settings/2.16.4/> |
| `pydantic` — validation | 2.14.4 | MIT | <https://pypi.org/project/pydantic/2.14.4/> |
| `pydantic_core` | 2.50.5 | MIT | <https://pypi.org/project/pydantic_core/2.50.5/> |
| `python-dotenv` | 1.2.4 | BSD-3-Clause | <https://pypi.org/project/python-dotenv/1.2.4/> |
| `starlette` | 1.11.2 | BSD-3-Clause | <https://pypi.org/project/starlette/1.11.2/> |
| `typing-inspection` | 0.4.5 | MIT | <https://pypi.org/project/typing-inspection/0.4.5/> |
| `typing_extensions` | 4.16.0 | PSF-2.0 | <https://pypi.org/project/typing_extensions/4.16.0/> |
| `tzdata` — resolved transitively (unpinned; Windows audit env) | 2026.6 | Apache-2.0 | <https://pypi.org/project/tzdata/2026.6/> |
| `uvicorn` — ASGI server | 0.58.0 | BSD-3-Clause | <https://pypi.org/project/uvicorn/0.58.0/> |

License totals: MIT 12 · BSD-3-Clause 7 · Apache-2.0 4 · **LGPL-3.0-only 2** ·
PSF-2.0 1. The two LGPL components are the only copyleft runtime components in
the application dependency set.

## 2. Backend dev/test — `backend/requirements-dev.txt` (44 resolved; 18 not in runtime)

**Not installed in the production image.** Installed on the Windows audit host;
transitive versions may differ on Linux. SBOM: `SBOM/backend-dev.cdx.json`.
Includes `certifi` (**MPL-2.0**) — test-only for the backend.

| Component | Version | License | Source |
|---|---|---|---|
| `Pygments` | 2.21.1 | BSD-2-Clause | <https://pypi.org/project/Pygments/2.21.1/> |
| `certifi` | 2026.11.20 | MPL-2.0 OR License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0) | <https://pypi.org/project/certifi/2026.11.20/> |
| `charset-normalizer` | 3.5.3 | MIT | <https://pypi.org/project/charset-normalizer/3.5.3/> |
| `colorama` | 0.4.6 | License :: OSI Approved :: BSD License | <https://pypi.org/project/colorama/0.4.6/> |
| `httpcore` | 1.0.9 | BSD-3-Clause | <https://pypi.org/project/httpcore/1.0.9/> |
| `httpx` | 0.29.0 | BSD-3-Clause | <https://pypi.org/project/httpx/0.29.0/> |
| `iniconfig` | 2.3.1 | MIT | <https://pypi.org/project/iniconfig/2.3.1/> |
| `opentelemetry-exporter-http-transport` | 0.67b2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-exporter-http-transport/0.67b2/> |
| `opentelemetry-exporter-otlp-common` | 0.67b2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-exporter-otlp-common/0.67b2/> |
| `opentelemetry-exporter-otlp-proto-common` | 1.46.2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-exporter-otlp-proto-common/1.46.2/> |
| `opentelemetry-exporter-otlp-proto-http` | 1.46.2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-exporter-otlp-proto-http/1.46.2/> |
| `opentelemetry-sdk` | 1.46.2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-sdk/1.46.2/> |
| `opentelemetry-semantic-conventions` | 0.67b2 | Apache-2.0 | <https://pypi.org/project/opentelemetry-semantic-conventions/0.67b2/> |
| `packaging` | 26.4 | Apache-2.0 OR BSD-2-Clause | <https://pypi.org/project/packaging/26.4/> |
| `pluggy` | 1.7.0 | MIT | <https://pypi.org/project/pluggy/1.7.0/> |
| `pytest` | 9.2.0 | MIT | <https://pypi.org/project/pytest/9.2.0/> |
| `requests` | 2.34.2 | Apache-2.0 OR License :: OSI Approved :: Apache Software License | <https://pypi.org/project/requests/2.34.2/> |
| `urllib3` | 2.8.1 | MIT | <https://pypi.org/project/urllib3/2.8.1/> |

## 3. Python SDK — `sdks/python`

### 3.1 Runtime (7 dependencies of `httpx>=0.24,<1`; no lockfile)

| Component | Version | License | Source |
|---|---|---|---|
| `anyio` | 4.16.0 | MIT | <https://pypi.org/project/anyio/4.16.0/> |
| `certifi` | 2026.11.20 | MPL-2.0 OR License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0) | <https://pypi.org/project/certifi/2026.11.20/> |
| `h11` | 0.16.0 | MIT | <https://pypi.org/project/h11/0.16.0/> |
| `httpcore` | 1.0.9 | BSD-3-Clause | <https://pypi.org/project/httpcore/1.0.9/> |
| `httpx` | 0.29.0 | BSD-3-Clause | <https://pypi.org/project/httpx/0.29.0/> |
| `idna` | 3.22 | BSD-3-Clause | <https://pypi.org/project/idna/3.22/> |
| `typing_extensions` | 4.16.0 | PSF-2.0 | <https://pypi.org/project/typing_extensions/4.16.0/> |

License totals: BSD-3-Clause 3 (`httpx`, `httpcore`, `idna`) · MIT 2 (`anyio`, `h11`) ·
**MPL-2.0 1** (`certifi`) · PSF-2.0 1 (`typing_extensions`).

### 3.2 Dev/test extra `[dev]` (8 additional; not shipped in the SDK wheel)

| Component | Version | License | Source |
|---|---|---|---|
| `Pygments` | 2.21.1 | BSD-2-Clause | <https://pypi.org/project/Pygments/2.21.1/> |
| `colorama` | 0.4.6 | License :: OSI Approved :: BSD License | <https://pypi.org/project/colorama/0.4.6/> |
| `coverage` | 7.18.0 | Apache-2.0 | <https://pypi.org/project/coverage/7.18.0/> |
| `iniconfig` | 2.3.1 | MIT | <https://pypi.org/project/iniconfig/2.3.1/> |
| `packaging` | 26.4 | Apache-2.0 OR BSD-2-Clause | <https://pypi.org/project/packaging/26.4/> |
| `pluggy` | 1.7.0 | MIT | <https://pypi.org/project/pluggy/1.7.0/> |
| `pytest-cov` | 7.1.0 | MIT | <https://pypi.org/project/pytest-cov/7.1.0/> |
| `pytest` | 9.2.0 | MIT | <https://pypi.org/project/pytest/9.2.0/> |

## 4. Frontend runtime — components in the shipped SPA bundle (99 of 314)

`frontend-runtime.cdx.json` is the production closure derived from
`npm ls --omit=dev --all` (see SBOM README). Direct runtime dependencies:

| Component | Version | License | Source |
|---|---|---|---|
| `@fontsource-variable/inter` | 5.3.2 | OFL-1.1 | <https://www.npmjs.com/package/@fontsource-variable/inter/v/5.3.2> |
| `@fontsource-variable/jetbrains-mono` | 5.3.1 | OFL-1.1 | <https://www.npmjs.com/package/@fontsource-variable/jetbrains-mono/v/5.3.1> |
| `@radix-ui/react-alert-dialog` | 1.2.6 | MIT | <https://www.npmjs.com/package/@radix-ui/react-alert-dialog/v/1.2.6> |
| `@radix-ui/react-dialog` | 1.3.6 | MIT | <https://www.npmjs.com/package/@radix-ui/react-dialog/v/1.3.6> |
| `@radix-ui/react-dropdown-menu` | 2.3.1 | MIT | <https://www.npmjs.com/package/@radix-ui/react-dropdown-menu/v/2.3.1> |
| `@radix-ui/react-label` | 2.1.21 | MIT | <https://www.npmjs.com/package/@radix-ui/react-label/v/2.1.21> |
| `@radix-ui/react-select` | 2.5.1 | MIT | <https://www.npmjs.com/package/@radix-ui/react-select/v/2.5.1> |
| `@radix-ui/react-separator` | 1.2.4 | MIT | <https://www.npmjs.com/package/@radix-ui/react-separator/v/1.2.4> |
| `@radix-ui/react-slot` | 1.5.4 | MIT | <https://www.npmjs.com/package/@radix-ui/react-slot/v/1.5.4> |
| `@radix-ui/react-switch` | 1.4.6 | MIT | <https://www.npmjs.com/package/@radix-ui/react-switch/v/1.4.6> |
| `@radix-ui/react-tabs` | 1.2.6 | MIT | <https://www.npmjs.com/package/@radix-ui/react-tabs/v/1.2.6> |
| `@radix-ui/react-tooltip` | 1.5.1 | MIT | <https://www.npmjs.com/package/@radix-ui/react-tooltip/v/1.5.1> |
| `clsx` | 2.1.1 | MIT | <https://www.npmjs.com/package/clsx/v/2.1.1> |
| `lucide-react` | 0.468.0 | ISC | <https://www.npmjs.com/package/lucide-react/v/0.468.0> |
| `react` | 19.3.1 | MIT | <https://www.npmjs.com/package/react/v/19.3.1> |
| `react-dom` | 19.3.1 | MIT | <https://www.npmjs.com/package/react-dom/v/19.3.1> |
| `react-router-dom` | 7.18.8 | MIT | <https://www.npmjs.com/package/react-router-dom/v/7.18.8> |
| `recharts` | 2.15.4 | MIT | <https://www.npmjs.com/package/recharts/v/2.15.4> |
| `tailwind-merge` | 2.6.2 | MIT | <https://www.npmjs.com/package/tailwind-merge/v/2.6.2> |

Key transitive runtime components (full 99 in the SBOM + `SBOM/licenses/npm/`):

| Component | Version | License | Source |
|---|---|---|---|
| `cookie` | 1.1.1 | MIT | <https://www.npmjs.com/package/cookie/v/1.1.1> |
| `d3-array` | 3.2.5 | ISC | <https://www.npmjs.com/package/d3-array/v/3.2.5> |
| `d3-color` | 3.1.1 | ISC | <https://www.npmjs.com/package/d3-color/v/3.1.1> |
| `d3-ease` | 3.0.2 | BSD-3-Clause | <https://www.npmjs.com/package/d3-ease/v/3.0.2> |
| `d3-format` | 3.1.3 | ISC | <https://www.npmjs.com/package/d3-format/v/3.1.3> |
| `d3-interpolate` | 3.0.2 | ISC | <https://www.npmjs.com/package/d3-interpolate/v/3.0.2> |
| `d3-path` | 3.1.1 | ISC | <https://www.npmjs.com/package/d3-path/v/3.1.1> |
| `d3-scale` | 4.0.3 | ISC | <https://www.npmjs.com/package/d3-scale/v/4.0.3> |
| `d3-shape` | 3.2.1 | ISC | <https://www.npmjs.com/package/d3-shape/v/3.2.1> |
| `d3-time-format` | 4.1.1 | ISC | <https://www.npmjs.com/package/d3-time-format/v/4.1.1> |
| `d3-time` | 3.1.1 | ISC | <https://www.npmjs.com/package/d3-time/v/3.1.1> |
| `d3-timer` | 3.0.2 | ISC | <https://www.npmjs.com/package/d3-timer/v/3.0.2> |
| `decimal.js-light` | 2.5.1 | MIT | <https://www.npmjs.com/package/decimal.js-light/v/2.5.1> |
| `detect-node-es` | 1.1.0 | MIT | <https://www.npmjs.com/package/detect-node-es/v/1.1.0> |
| `dom-helpers` | 5.2.1 | MIT | <https://www.npmjs.com/package/dom-helpers/v/5.2.1> |
| `eventemitter3` | 4.0.7 | MIT | <https://www.npmjs.com/package/eventemitter3/v/4.0.7> |
| `fast-equals` | 5.4.8 | MIT | <https://www.npmjs.com/package/fast-equals/v/5.4.8> |
| `get-nonce` | 1.0.1 | MIT | <https://www.npmjs.com/package/get-nonce/v/1.0.1> |
| `js-tokens` | 4.0.0 | MIT | <https://www.npmjs.com/package/js-tokens/v/4.0.0> |
| `lodash` | 4.18.1 | MIT | <https://www.npmjs.com/package/lodash/v/4.18.1> |
| `loose-envify` | 1.4.0 | MIT | <https://www.npmjs.com/package/loose-envify/v/1.4.0> |
| `object-assign` | 4.1.1 | MIT | <https://www.npmjs.com/package/object-assign/v/4.1.1> |
| `prop-types` | 15.8.1 | MIT | <https://www.npmjs.com/package/prop-types/v/15.8.1> |
| `react-is` | 16.13.1 | MIT | <https://www.npmjs.com/package/react-is/v/16.13.1> |
| `react-is` | 18.3.1 | MIT | <https://www.npmjs.com/package/react-is/v/18.3.1> |
| `react-remove-scroll-bar` | 2.3.9 | MIT | <https://www.npmjs.com/package/react-remove-scroll-bar/v/2.3.9> |
| `react-remove-scroll` | 2.7.2 | MIT | <https://www.npmjs.com/package/react-remove-scroll/v/2.7.2> |
| `react-router` | 7.18.8 | MIT | <https://www.npmjs.com/package/react-router/v/7.18.8> |
| `react-smooth` | 4.0.4 | MIT | <https://www.npmjs.com/package/react-smooth/v/4.0.4> |
| `react-style-singleton` | 2.2.3 | MIT | <https://www.npmjs.com/package/react-style-singleton/v/2.2.3> |
| `react-transition-group` | 4.4.5 | BSD-3-Clause | <https://www.npmjs.com/package/react-transition-group/v/4.4.5> |
| `recharts-scale` | 0.4.5 | MIT | <https://www.npmjs.com/package/recharts-scale/v/0.4.5> |
| `scheduler` | 0.28.0 | MIT | <https://www.npmjs.com/package/scheduler/v/0.28.0> |
| `set-cookie-parser` | 2.7.3 | MIT | <https://www.npmjs.com/package/set-cookie-parser/v/2.7.3> |
| `tiny-invariant` | 1.3.3 | MIT | <https://www.npmjs.com/package/tiny-invariant/v/1.3.3> |
| `tslib` | 2.9.1 | 0BSD | <https://www.npmjs.com/package/tslib/v/2.9.1> |
| `use-callback-ref` | 1.3.3 | MIT | <https://www.npmjs.com/package/use-callback-ref/v/1.3.3> |
| `use-sidecar` | 1.1.3 | MIT | <https://www.npmjs.com/package/use-sidecar/v/1.1.3> |
| `victory-vendor` | 36.9.2 | MIT AND ISC | <https://www.npmjs.com/package/victory-vendor/v/36.9.2> |

License totals (runtime 99): MIT 81 · ISC 12 · BSD-3-Clause 2 · **OFL-1.1 2** ·
0BSD 1 · `MIT AND ISC` 1 (`victory-vendor`) · MIT 81 includes `react`/`react-dom`.
No GPL/AGPL/LGPL package is present in the frontend tree.

## 5. Frontend dev/build — 215 components not shipped in the web runtime

Direct `devDependencies` (all 215 incl. transitive in `frontend.cdx.json` +
`SBOM/licenses/npm/`):

| Component | Version | License | Source |
|---|---|---|---|
| `@testing-library/jest-dom` | 6.10.0 | MIT | <https://www.npmjs.com/package/@testing-library/jest-dom/v/6.10.0> |
| `@testing-library/react` | 16.3.3 | MIT | <https://www.npmjs.com/package/@testing-library/react/v/16.3.3> |
| `@testing-library/user-event` | 14.6.15 | MIT | <https://www.npmjs.com/package/@testing-library/user-event/v/14.6.15> |
| `@types/node` | 22.20.8 | MIT | <https://www.npmjs.com/package/@types/node/v/22.20.8> |
| `@vitejs/plugin-react` | 4.7.0 | MIT | <https://www.npmjs.com/package/@vitejs/plugin-react/v/4.7.0> |
| `autoprefixer` | 10.7.1 | MIT | <https://www.npmjs.com/package/autoprefixer/v/10.7.1> |
| `jsdom` | 26.1.0 | MIT | <https://www.npmjs.com/package/jsdom/v/26.1.0> |
| `postcss` | 8.5.35 | MIT | <https://www.npmjs.com/package/postcss/v/8.5.35> |
| `tailwindcss` | 3.4.19 | MIT | <https://www.npmjs.com/package/tailwindcss/v/3.4.19> |
| `typescript` | 5.7.3 | Apache-2.0 | <https://www.npmjs.com/package/typescript/v/5.7.3> |
| `vite` | 6.4.6 | MIT | <https://www.npmjs.com/package/vite/v/6.4.6> |
| `vitest` | 3.2.7 | MIT | <https://www.npmjs.com/package/vitest/v/3.2.7> |

Notable dev-only licenses: `typescript` Apache-2.0; `caniuse-lite` **CC-BY-4.0**
(attribution required if redistributed; build-time only, not in the SPA bundle);
`@csstools/color-helpers` MIT-0; `tslib` 0BSD; Apache/BSD/ISC/MIT otherwise.
No GPL/AGPL/LGPL in the frontend tree. These packages are **not present** in
`opensmith-web:0.1.1`; the dev-only vulnerabilities in this set are documented in
`DEPENDENCY_AUDIT.md` §4.3.

## 6. TypeScript SDK — `sdks/typescript`

**Zero runtime dependencies.** Published tarball contains only `dist/`, `LICENSE`,
`README.md`. All 87 components in `typescript-sdk.cdx.json` are dev/build-only
(and `typescript-sdk-runtime.cdx.json` has an empty components array by design):

| Component | Version | License | Source |
|---|---|---|---|
| `@types/node` | 22.20.8 | MIT | <https://www.npmjs.com/package/@types/node/v/22.20.8> |
| `tsup` | 8.5.1 | MIT | <https://www.npmjs.com/package/tsup/v/8.5.1> |
| `tsx` | 4.23.16 | MIT | <https://www.npmjs.com/package/tsx/v/4.23.16> |
| `typescript` | 5.9.3 | Apache-2.0 | <https://www.npmjs.com/package/typescript/v/5.9.3> |
| `vitest` | 2.1.9 | MIT | <https://www.npmjs.com/package/vitest/v/2.1.9> |

Remaining dev/build transitives: 82 in `SBOM/typescript-sdk.cdx.json` and
`SBOM/licenses/npm/`; MIT 80 · Apache-2.0 3 · BSD-3-Clause 2 · ISC 2. No
GPL/AGPL/LGPL. Dev-only vulnerabilities documented in `DEPENDENCY_AUDIT.md` §4.4.

## 7. Container base images and OS packages

The images embed their upstream base OS and tools; those components are under
their own licenses (not relicensed by Apache-2.0). Trivy image SBOMs:

| Image | Components (with/without license field) | Copyleft / notable OS licenses (Trivy metadata) |
|---|---:|---|
| `opensmith-api:0.1.1` | 114 (109 / 5) | Debian 13.7: GPL-2.0-only/or-later, GPL-3.0-only/or-later, LGPL-2.x/3.0, MPL-2.0, BSD, MIT, public-domain; `psycopg`/`psycopg-binary` LGPL-3.0-only; `pip` MIT |
| `opensmith-web:0.1.1` | 69 (68 / 1) | Alpine 3.21.3: GPL-2.0-only/or-later (busybox, apk-tools, alpine-baselayout), LGPL-2.1/3.0, MPL-2.0 (ca-certificates), MIT, BSD, X-11, Zlib, FTL; nginx BSD-2-Clause |
| `postgres:16-alpine` | 51 (44 / 7) | Alpine 3.25.1 + PostgreSQL 16 + Go tooling: PostgreSQL License; GPL-2.0/3.0, LGPL-2.x, MPL-2.0, ICU, MIT, BSD |
| `nginx:1.27-alpine` | 69 (68 / 1) | same base as web (Alpine 3.21.3) |
| `python:3.12-slim` | 89 (84 / 5) | Debian 13.7 packages; Python PSF-2.0; GPL/LGPL/MPL OS libraries |
| `node:22-alpine` (build stage only; not in final web image) | 218 (216 / 2) | Alpine 3.24.3 + Node.js MIT + bundled npm deps (ISC/MIT/Apache/BlueOak, GPL-2.0 base tools) |

Sources: `SBOM/container-*.cdx.json`; license counts are in each file and the
manifest. **Trivy license metadata for OS packages is approximate** (OR-expressions,
non-SPDX labels such as `2-clause`, `license`, `curl`, `X-11`); 14 container
components have no license field. **No per-package OS license texts were copied
into this bundle**; the images' own `/usr/share/licenses` / `/usr/share/doc` and
upstream image sources/distro package archives remain the authoritative sources.
Distributing the images triggers the base OS licenses' notice/source obligations;
see `LICENSE_AUDIT.md` §5. A high-level OS-level LICENSE file is not a substitute
for per-package notices — treat the container OS notice bundle as a remaining gap.

## 8. License-text collection coverage and gaps

`SBOM/licenses/` contains verbatim license files for **484 of 493 source-component
entries** (pypi 92/92; npm 392/401) across **403 unique files** — the same
package@version can appear in several SBOM sets (e.g. `certifi`, `psycopg`).
Key texts are in `KEY-LICENSE-TEXTS/`. **9 npm components have no license file**
in `node_modules` and are identified from lockfile metadata only:
`@esbuild/win32-x64` (0.21.5, 0.25.12, 0.27.7, 0.28.2), `dlv@1.1.3`,
`saxes@6.0.0`, `stackback@0.0.2` (2 paths), `victory-vendor@36.9.2` (`MIT AND ISC`;
its license text is available upstream at <https://www.npmjs.com/package/victory-vendor/v/36.9.2>).
`caniuse-lite` (CC-BY-4.0) is dev-only; its data attribution must be preserved if
redistributed. Per-component index: `artifacts/.../licenses/license-texts-index.json`.

## 9. Attribution / redistribution checklist (summary)

- Keep `LICENSE` (Apache-2.0) with source and distributions; keep this notice bundle
  and the `SBOM/licenses/` texts with binary/image distributions.
- **LGPL-3.0-only (`psycopg`, `psycopg-binary`):** distribute the LGPL text and
  copyright notices; do not prevent replacement/relinking of the library; if you
  modify psycopg, make the modified library source available under LGPL-3.0;
  provide/offer corresponding source for the LGPL library as required.
- **MPL-2.0 (`certifi`, Python SDK runtime; backend dev-only):** keep notices/text;
  if you modify certifi's files, source of the modified files must be made available.
- **OFL-1.1 (Inter, JetBrains Mono fonts):** keep copyright + OFL text; do not sell
  the fonts by themselves; do not use reserved font names for modified versions.
- **Apache-2.0 components:** keep copyright/license notices; include NOTICE if present.
- **MIT/ISC/BSD/0BSD/MIT-0/PSF-2.0:** keep copyright + permission notices.
- **Container base OS (GPL/LGPL/MPL etc.):** distribute/offer upstream source as required;
  preserve OS package notices; include the upstream image notices.
- **Not legal advice; obtain counsel for distribution/compliance decisions.**

---

## Appendix A — GNU Lesser General Public License v3.0 (psycopg / psycopg-binary)

Applies to `psycopg` 3.3.11 and `psycopg-binary` 3.3.11, licensed `LGPL-3.0-only`.
Verbatim from the installed `psycopg-3.3.11.dist-info/licenses/LICENSE.txt`;
`psycopg-binary`'s copy has identical terms (line-wrapped differently).

```text
                   GNU LESSER GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007

 Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>
 Everyone is permitted to copy and distribute verbatim copies
 of this license document, but changing it is not allowed.


  This version of the GNU Lesser General Public License incorporates
the terms and conditions of version 3 of the GNU General Public
License, supplemented by the additional permissions listed below.

  0. Additional Definitions.

  As used herein, "this License" refers to version 3 of the GNU Lesser
General Public License, and the "GNU GPL" refers to version 3 of the GNU
General Public License.

  "The Library" refers to a covered work governed by this License,
other than an Application or a Combined Work as defined below.

  An "Application" is any work that makes use of an interface provided
by the Library, but which is not otherwise based on the Library.
Defining a subclass of a class defined by the Library is deemed a mode
of using an interface provided by the Library.

  A "Combined Work" is a work produced by combining or linking an
Application with the Library.  The particular version of the Library
with which the Combined Work was made is also called the "Linked
Version".

  The "Minimal Corresponding Source" for a Combined Work means the
Corresponding Source for the Combined Work, excluding any source code
for portions of the Combined Work that, considered in isolation, are
based on the Application, and not on the Linked Version.

  The "Corresponding Application Code" for a Combined Work means the
object code and/or source code for the Application, including any data
and utility programs needed for reproducing the Combined Work from the
Application, but excluding the System Libraries of the Combined Work.

  1. Exception to Section 3 of the GNU GPL.

  You may convey a covered work under sections 3 and 4 of this License
without being bound by section 3 of the GNU GPL.

  2. Conveying Modified Versions.

  If you modify a copy of the Library, and, in your modifications, a
facility refers to a function or data to be supplied by an Application
that uses the facility (other than as an argument passed when the
facility is invoked), then you may convey a copy of the modified
version:

   a) under this License, provided that you make a good faith effort to
   ensure that, in the event an Application does not supply the
   function or data, the facility still operates, and performs
   whatever part of its purpose remains meaningful, or

   b) under the GNU GPL, with none of the additional permissions of
   this License applicable to that copy.

  3. Object Code Incorporating Material from Library Header Files.

  The object code form of an Application may incorporate material from
a header file that is part of the Library.  You may convey such object
code under terms of your choice, provided that, if the incorporated
material is not limited to numerical parameters, data structure
layouts and accessors, or small macros, inline functions and templates
(ten or fewer lines in length), you do both of the following:

   a) Give prominent notice with each copy of the object code that the
   Library is used in it and that the Library and its use are
   covered by this License.

   b) Accompany the object code with a copy of the GNU GPL and this license
   document.

  4. Combined Works.

  You may convey a Combined Work under terms of your choice that,
taken together, effectively do not restrict modification of the
portions of the Library contained in the Combined Work and reverse
engineering for debugging such modifications, if you also do each of
the following:

   a) Give prominent notice with each copy of the Combined Work that
   the Library is used in it and that the Library and its use are
   covered by this License.

   b) Accompany the Combined Work with a copy of the GNU GPL and this license
   document.

   c) For a Combined Work that displays copyright notices during
   execution, include the copyright notice for the Library among
   these notices, as well as a reference directing the user to the
   copies of the GNU GPL and this license document.

   d) Do one of the following:

       0) Convey the Minimal Corresponding Source under the terms of this
       License, and the Corresponding Application Code in a form
       suitable for, and under terms that permit, the user to
       recombine or relink the Application with a modified version of
       the Linked Version to produce a modified Combined Work, in the
       manner specified by section 6 of the GNU GPL for conveying
       Corresponding Source.

       1) Use a suitable shared library mechanism for linking with the
       Library.  A suitable mechanism is one that (a) uses at run time
       a copy of the Library already present on the user's computer
       system, and (b) will operate properly with a modified version
       of the Library that is interface-compatible with the Linked
       Version.

   e) Provide Installation Information, but only if you would otherwise
   be required to provide such information under section 6 of the
   GNU GPL, and only to the extent that such information is
   necessary to install and execute a modified version of the
   Combined Work produced by recombining or relinking the
   Application with a modified version of the Linked Version. (If
   you use option 4d0, the Installation Information must accompany
   the Minimal Corresponding Source and Corresponding Application
   Code. If you use option 4d1, you must provide the Installation
   Information in the manner specified by section 6 of the GNU GPL
   for conveying Corresponding Source.)

  5. Combined Libraries.

  You may place library facilities that are a work based on the
Library side by side in a single library together with other library
facilities that are not Applications and are not covered by this
License, and convey such a combined library under terms of your
choice, if you do both of the following:

   a) Accompany the combined library with a copy of the same work based
   on the Library, uncombined with any other library facilities,
   conveyed under the terms of this License.

   b) Give prominent notice with the combined library that part of it
   is a work based on the Library, and explaining where to find the
   accompanying uncombined form of the same work.

  6. Revised Versions of the GNU Lesser General Public License.

  The Free Software Foundation may publish revised and/or new versions
of the GNU Lesser General Public License from time to time. Such new
versions will be similar in spirit to the present version, but may
differ in detail to address new problems or concerns.

  Each version is given a distinguishing version number. If the
Library as you received it specifies that a certain numbered version
of the GNU Lesser General Public License "or any later version"
applies to it, you have the option of following the terms and
conditions either of that published version or of any later version
published by the Free Software Foundation. If the Library as you
received it does not specify a version number of the GNU Lesser
General Public License, you may choose any version of the GNU Lesser
General Public License ever published by the Free Software Foundation.

  If the Library as you received it specifies that a proxy can decide
whether future versions of the GNU Lesser General Public License shall
apply, that proxy's public statement of acceptance of any version is
permanent authorization for you to choose that version for the
Library.
```

## Appendix B — Mozilla Public License 2.0 (certifi)

Applies to `certifi` 2026.11.20 (`MPL-2.0`), a runtime transitive of the Python SDK
and a backend dev/test dependency. Verbatim canonical text
(<https://www.mozilla.org/media/MPL/2.0/index.txt>, fetched 2026-12-24); certifi's
own MPL notice is in `SBOM/licenses/KEY-LICENSE-TEXTS/certifi-2026.11.20-LICENSE.txt`.

```text
Mozilla Public License Version 2.0
==================================

1. Definitions
--------------

1.1. "Contributor"
    means each individual or legal entity that creates, contributes to
    the creation of, or owns Covered Software.

1.2. "Contributor Version"
    means the combination of the Contributions of others (if any) used
    by a Contributor and that particular Contributor's Contribution.

1.3. "Contribution"
    means Covered Software of a particular Contributor.

1.4. "Covered Software"
    means Source Code Form to which the initial Contributor has attached
    the notice in Exhibit A, the Executable Form of such Source Code
    Form, and Modifications of such Source Code Form, in each case
    including portions thereof.

1.5. "Incompatible With Secondary Licenses"
    means

    (a) that the initial Contributor has attached the notice described
        in Exhibit B to the Covered Software; or

    (b) that the Covered Software was made available under the terms of
        version 1.1 or earlier of the License, but not also under the
        terms of a Secondary License.

1.6. "Executable Form"
    means any form of the work other than Source Code Form.

1.7. "Larger Work"
    means a work that combines Covered Software with other material, in
    a separate file or files, that is not Covered Software.

1.8. "License"
    means this document.

1.9. "Licensable"
    means having the right to grant, to the maximum extent possible,
    whether at the time of the initial grant or subsequently, any and
    all of the rights conveyed by this License.

1.10. "Modifications"
    means any of the following:

    (a) any file in Source Code Form that results from an addition to,
        deletion from, or modification of the contents of Covered
        Software; or

    (b) any new file in Source Code Form that contains any Covered
        Software.

1.11. "Patent Claims" of a Contributor
    means any patent claim(s), including without limitation, method,
    process, and apparatus claims, in any patent Licensable by such
    Contributor that would be infringed, but for the grant of the
    License, by the making, using, selling, offering for sale, having
    made, import, or transfer of either its Contributions or its
    Contributor Version.

1.12. "Secondary License"
    means either the GNU General Public License, Version 2.0, the GNU
    Lesser General Public License, Version 2.1, the GNU Affero General
    Public License, Version 3.0, or any later versions of those
    licenses.

1.13. "Source Code Form"
    means the form of the work preferred for making modifications.

1.14. "You" (or "Your")
    means an individual or a legal entity exercising rights under this
    License. For legal entities, "You" includes any entity that
    controls, is controlled by, or is under common control with You. For
    purposes of this definition, "control" means (a) the power, direct
    or indirect, to cause the direction or management of such entity,
    whether by contract or otherwise, or (b) ownership of more than
    fifty percent (50%) of the outstanding shares or beneficial
    ownership of such entity.

2. License Grants and Conditions
--------------------------------

2.1. Grants

Each Contributor hereby grants You a world-wide, royalty-free,
non-exclusive license:

(a) under intellectual property rights (other than patent or trademark)
    Licensable by such Contributor to use, reproduce, make available,
    modify, display, perform, distribute, and otherwise exploit its
    Contributions, either on an unmodified basis, with Modifications, or
    as part of a Larger Work; and

(b) under Patent Claims of such Contributor to make, use, sell, offer
    for sale, have made, import, and otherwise transfer either its
    Contributions or its Contributor Version.

2.2. Effective Date

The licenses granted in Section 2.1 with respect to any Contribution
become effective for each Contribution on the date the Contributor first
distributes such Contribution.

2.3. Limitations on Grant Scope

The licenses granted in this Section 2 are the only rights granted under
this License. No additional rights or licenses will be implied from the
distribution or licensing of Covered Software under this License.
Notwithstanding Section 2.1(b) above, no patent license is granted by a
Contributor:

(a) for any code that a Contributor has removed from Covered Software;
    or

(b) for infringements caused by: (i) Your and any other third party's
    modifications of Covered Software, or (ii) the combination of its
    Contributions with other software (except as part of its Contributor
    Version); or

(c) under Patent Claims infringed by Covered Software in the absence of
    its Contributions.

This License does not grant any rights in the trademarks, service marks,
or logos of any Contributor (except as may be necessary to comply with
the notice requirements in Section 3.4).

2.4. Subsequent Licenses

No Contributor makes additional grants as a result of Your choice to
distribute the Covered Software under a subsequent version of this
License (see Section 10.2) or under the terms of a Secondary License (if
permitted under the terms of Section 3.3).

2.5. Representation

Each Contributor represents that the Contributor believes its
Contributions are its original creation(s) or it has sufficient rights
to grant the rights to its Contributions conveyed by this License.

2.6. Fair Use

This License is not intended to limit any rights You have under
applicable copyright doctrines of fair use, fair dealing, or other
equivalents.

2.7. Conditions

Sections 3.1, 3.2, 3.3, and 3.4 are conditions of the licenses granted
in Section 2.1.

3. Responsibilities
-------------------

3.1. Distribution of Source Form

All distribution of Covered Software in Source Code Form, including any
Modifications that You create or to which You contribute, must be under
the terms of this License. You must inform recipients that the Source
Code Form of the Covered Software is governed by the terms of this
License, and how they can obtain a copy of this License. You may not
attempt to alter or restrict the recipients' rights in the Source Code
Form.

3.2. Distribution of Executable Form

If You distribute Covered Software in Executable Form then:

(a) such Covered Software must also be made available in Source Code
    Form, as described in Section 3.1, and You must inform recipients of
    the Executable Form how they can obtain a copy of such Source Code
    Form by reasonable means in a timely manner, at a charge no more
    than the cost of distribution to the recipient; and

(b) You may distribute such Executable Form under the terms of this
    License, or sublicense it under different terms, provided that the
    license for the Executable Form does not attempt to limit or alter
    the recipients' rights in the Source Code Form under this License.

3.3. Distribution of a Larger Work

You may create and distribute a Larger Work under terms of Your choice,
provided that You also comply with the requirements of this License for
the Covered Software. If the Larger Work is a combination of Covered
Software with a work governed by one or more Secondary Licenses, and the
Covered Software is not Incompatible With Secondary Licenses, this
License permits You to additionally distribute such Covered Software
under the terms of such Secondary License(s), so that the recipient of
the Larger Work may, at their option, further distribute the Covered
Software under the terms of either this License or such Secondary
License(s).

3.4. Notices

You may not remove or alter the substance of any license notices
(including copyright notices, patent notices, disclaimers of warranty,
or limitations of liability) contained within the Source Code Form of
the Covered Software, except that You may alter any license notices to
the extent required to remedy known factual inaccuracies.

3.5. Application of Additional Terms

You may choose to offer, and to charge a fee for, warranty, support,
indemnity or liability obligations to one or more recipients of Covered
Software. However, You may do so only on Your own behalf, and not on
behalf of any Contributor. You must make it absolutely clear that any
such warranty, support, indemnity, or liability obligation is offered by
You alone, and You hereby agree to indemnify every Contributor for any
liability incurred by such Contributor as a result of warranty, support,
indemnity or liability terms You offer. You may include additional
disclaimers of warranty and limitations of liability specific to any
jurisdiction.

4. Inability to Comply Due to Statute or Regulation
---------------------------------------------------

If it is impossible for You to comply with any of the terms of this
License with respect to some or all of the Covered Software due to
statute, judicial order, or regulation then You must: (a) comply with
the terms of this License to the maximum extent possible; and (b)
describe the limitations and the code they affect. Such description must
be placed in a text file included with all distributions of the Covered
Software under this License. Except to the extent prohibited by statute
or regulation, such description must be sufficiently detailed for a
recipient of ordinary skill to be able to understand it.

5. Termination
--------------

5.1. The rights granted under this License will terminate automatically
if You fail to comply with any of its terms. However, if You become
compliant, then the rights granted under this License from a particular
Contributor are reinstated (a) provisionally, unless and until such
Contributor explicitly and finally terminates Your grants, and (b) on an
ongoing basis, if such Contributor fails to notify You of the
non-compliance by some reasonable means prior to 60 days after You have
come back into compliance. Moreover, Your grants from a particular
Contributor are reinstated on an ongoing basis if such Contributor
notifies You of the non-compliance by some reasonable means, this is the
first time You have received notice of non-compliance with this License
from such Contributor, and You become compliant prior to 30 days after
Your receipt of the notice.

5.2. If You initiate litigation against any entity by asserting a patent
infringement claim (excluding declaratory judgment actions,
counter-claims, and cross-claims) alleging that a Contributor Version
directly or indirectly infringes any patent, then the rights granted to
You by any and all Contributors for the Covered Software under Section
2.1 of this License shall terminate.

5.3. In the event of termination under Sections 5.1 or 5.2 above, all
end user license agreements (excluding distributors and resellers) which
have been validly granted by You or Your distributors under this License
prior to termination shall survive termination.

************************************************************************
*                                                                      *
*  6. Disclaimer of Warranty                                           *
*  -------------------------                                           *
*                                                                      *
*  Covered Software is provided under this License on an "as is"       *
*  basis, without warranty of any kind, either expressed, implied, or  *
*  statutory, including, without limitation, warranties that the       *
*  Covered Software is free of defects, merchantable, fit for a        *
*  particular purpose or non-infringing. The entire risk as to the     *
*  quality and performance of the Covered Software is with You.        *
*  Should any Covered Software prove defective in any respect, You     *
*  (not any Contributor) assume the cost of any necessary servicing,   *
*  repair, or correction. This disclaimer of warranty constitutes an   *
*  essential part of this License. No use of any Covered Software is   *
*  authorized under this License except under this disclaimer.         *
*                                                                      *
************************************************************************

************************************************************************
*                                                                      *
*  7. Limitation of Liability                                          *
*  --------------------------                                          *
*                                                                      *
*  Under no circumstances and under no legal theory, whether tort      *
*  (including negligence), contract, or otherwise, shall any           *
*  Contributor, or anyone who distributes Covered Software as          *
*  permitted above, be liable to You for any direct, indirect,         *
*  special, incidental, or consequential damages of any character      *
*  including, without limitation, damages for lost profits, loss of    *
*  goodwill, work stoppage, computer failure or malfunction, or any    *
*  and all other commercial damages or losses, even if such party      *
*  shall have been informed of the possibility of such damages. This   *
*  limitation of liability shall not apply to liability for death or   *
*  personal injury resulting from such party's negligence to the       *
*  extent applicable law prohibits such limitation. Some               *
*  jurisdictions do not allow the exclusion or limitation of           *
*  incidental or consequential damages, so this exclusion and          *
*  limitation may not apply to You.                                    *
*                                                                      *
************************************************************************

8. Litigation
-------------

Any litigation relating to this License may be brought only in the
courts of a jurisdiction where the defendant maintains its principal
place of business and such litigation shall be governed by laws of that
jurisdiction, without reference to its conflict-of-law provisions.
Nothing in this Section shall prevent a party's ability to bring
cross-claims or counter-claims.

9. Miscellaneous
----------------

This License represents the complete agreement concerning the subject
matter hereof. If any provision of this License is held to be
unenforceable, such provision shall be reformed only to the extent
necessary to make it enforceable. Any law or regulation which provides
that the language of a contract shall be construed against the drafter
shall not be used to construe this License against a Contributor.

10. Versions of the License
---------------------------

10.1. New Versions

Mozilla Foundation is the license steward. Except as provided in Section
10.3, no one other than the license steward has the right to modify or
publish new versions of this License. Each version will be given a
distinguishing version number.

10.2. Effect of New Versions

You may distribute the Covered Software under the terms of the version
of the License under which You originally received the Covered Software,
or under the terms of any subsequent version published by the license
steward.

10.3. Modified Versions

If you create software not governed by this License, and you want to
create a new license for such software, you may create and use a
modified version of this License if you rename the license and remove
any references to the name of the license steward (except to note that
such modified license differs from this License).

10.4. Distributing Source Code Form that is Incompatible With Secondary
Licenses

If You choose to distribute Source Code Form that is Incompatible With
Secondary Licenses under the terms of this version of the License, the
notice described in Exhibit B of this License must be attached.

Exhibit A - Source Code Form License Notice
-------------------------------------------

  This Source Code Form is subject to the terms of the Mozilla Public
  License, v. 2.0. If a copy of the MPL was not distributed with this
  file, You can obtain one at https://mozilla.org/MPL/2.0/.

If it is not possible or desirable to put the notice in a particular
file, then You may include the notice in a location (such as a LICENSE
file in a relevant directory) where a recipient would be likely to look
for such a notice.

You may add additional accurate notices of copyright ownership.

Exhibit B - "Incompatible With Secondary Licenses" Notice
---------------------------------------------------------

  This Source Code Form is "Incompatible With Secondary Licenses", as
  defined by the Mozilla Public License, v. 2.0.
```

## Appendix C — SIL Open Font License 1.1 (bundled fonts)

### C.1 Inter (`@fontsource-variable/inter` 5.3.2)

```text
Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter) Inter-Italic[opsz,wght].ttf: Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL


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

### C.2 JetBrains Mono (`@fontsource-variable/jetbrains-mono` 5.3.1)

```text
Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono) JetBrainsMono-Italic[wght].ttf: Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL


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

---

_Generated 2026-12-24T11:51:48+00:00 from validated SBOMs by `scripts/supply-chain/render_notices.py`. Not legal advice; legal review is not complete or approved._
