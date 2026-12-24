#!/usr/bin/env python3
"""Render reports/v0.1.1/THIRD_PARTY_LICENSES.md from the validated SBOMs.

Tables are generated from reports/v0.1.1/SBOM/*.cdx.json so versions/licenses
cannot drift from the audited set; full required license texts are appended from
reports/v0.1.1/SBOM/licenses/KEY-LICENSE-TEXTS/ (collected verbatim from the
installed packages / canonical MPL-2.0).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SBOM = ROOT / "reports" / "v0.1.1" / "SBOM"
OUT = ROOT / "reports" / "v0.1.1" / "THIRD_PARTY_LICENSES.md"


def load(name: str) -> dict:
    return json.loads((SBOM / name).read_text(encoding="utf-8"))


def keys(bom: dict) -> dict[str, dict]:
    return {f"{c['name']}@{c['version']}": c for c in bom.get("components", [])}


def lic(c: dict) -> str:
    out = []
    for l in c.get("licenses") or []:
        x = l.get("license")
        if isinstance(x, dict):
            out.append(x.get("id") or x.get("name") or "?")
        elif l.get("expression"):
            out.append(l["expression"])
    return " OR ".join(out) if out else "_(none declared)_"


def src(eco: str, name: str, version: str) -> str:
    if eco == "pypi":
        return f"https://pypi.org/project/{name}/{version}/"
    return f"https://www.npmjs.com/package/{name}/v/{version}"


def table(eco: str, comps: dict[str, dict], order: list[str] | None = None, role: dict[str, str] | None = None) -> str:
    rows = ["| Component | Version | License | Source |", "|---|---|---|---|"]
    items = order or sorted(comps)
    for key in items:
        c = comps.get(key)
        if not c:
            continue
        nm = c["name"]
        ver = c["version"]
        note = f" — {role[nm]}" if role and nm in role else ""
        rows.append(f"| `{nm}`{note} | {ver} | {lic(c)} | <{src(eco, nm, ver)}> |")
    return "\n".join(rows)


def main() -> int:
    be_rt = keys(load("backend.cdx.json"))
    be_dev_all = keys(load("backend-dev.cdx.json"))
    be_dev_extra = {k: v for k, v in be_dev_all.items() if k not in be_rt}
    py_rt = keys(load("python-sdk.cdx.json"))
    py_dev_all = keys(load("python-sdk-dev.cdx.json"))
    py_dev_extra = {k: v for k, v in py_dev_all.items() if k not in py_rt}
    fe_all = keys(load("frontend.cdx.json"))
    fe_rt = keys(load("frontend-runtime.cdx.json"))
    fe_dev = {k: v for k, v in fe_all.items() if k not in fe_rt}
    ts_all = keys(load("typescript-sdk.cdx.json"))

    fe_pkg = load("frontend.cdx.json")  # only for names
    frontend_manifest = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    ts_manifest = json.loads((ROOT / "sdks/typescript/package.json").read_text(encoding="utf-8"))

    def direct_keys(deps: dict[str, str], comps: dict[str, dict]) -> list[str]:
        out = []
        for name in deps:
            hit = next((k for k, c in comps.items() if c["name"] == name), None)
            if hit:
                out.append(hit)
        return out

    fe_rt_direct = direct_keys(frontend_manifest.get("dependencies", {}), fe_rt)
    fe_dev_direct = direct_keys(frontend_manifest.get("devDependencies", {}), fe_dev)
    ts_dev_direct = direct_keys(ts_manifest.get("devDependencies", {}), ts_all)

    be_roles = {
        "fastapi": "web framework", "uvicorn": "ASGI server", "SQLAlchemy": "ORM", "psycopg": "PostgreSQL driver (**LGPL-3.0-only**)",
        "psycopg-binary": "binary wheel for psycopg (**LGPL-3.0-only**)", "alembic": "migrations", "pydantic": "validation", "pydantic-settings": "settings",
        "opentelemetry-proto": "OTLP protobuf defs", "protobuf": "protobuf runtime", "tzdata": "resolved transitively (unpinned; Windows audit env)",
    }

    key_dir = SBOM / "licenses" / "KEY-LICENSE-TEXTS"
    lgpl = (key_dir / "LGPL-3.0-only-psycopg-3.3.11.txt").read_text(encoding="utf-8")
    mpl = (key_dir / "MPL-2.0.txt").read_text(encoding="utf-8")
    ofl_inter = (key_dir / "OFL-1.1-Inter.txt").read_text(encoding="utf-8")
    ofl_jb = (key_dir / "OFL-1.1-JetBrainsMono.txt").read_text(encoding="utf-8")

    parts: list[str] = []
    A = parts.append

    A("# OpenSmith v0.1.1 — Third-Party Licenses and Notices")
    A("")
    A("**Prepared:** 2026-12-24 (Asia/Shanghai). **Applies to:** OpenSmith v0.1.1 source")
    A("repository, the locally built images `opensmith-api:0.1.1` / `opensmith-web:0.1.1`")
    A("(final frozen builds, see `deploy/images.lock`), and the `opensmith-sdk` Python/")
    A("TypeScript packages as built from this tree.")
    A("")
    A("OpenSmith's own code is licensed under the **Apache License, Version 2.0**")
    A("(`LICENSE`; Copyright 2026 OpenSmith Contributors). This document is a practical")
    A("third-party notice bundle generated from the validated CycloneDX SBOMs in")
    A("`reports/v0.1.1/SBOM/`. It is **not legal advice** and does not claim that legal")
    A("review is complete or approved. License identifiers come from package metadata;")
    A("verbatim upstream texts were collected where available (`SBOM/licenses/`).")
    A("See `LICENSE_AUDIT.md` for compatibility analysis, obligations, and known gaps.")
    A("")
    A("## Required key texts (read these first)")
    A("")
    A("| Component(s) | License | Verbatim text in this bundle |")
    A("|---|---|---|")
    A("| `psycopg` 3.3.11, `psycopg-binary` 3.3.11 (backend runtime) | **LGPL-3.0-only** | Full text: **Appendix A**; copies at `SBOM/licenses/KEY-LICENSE-TEXTS/LGPL-3.0-only-psycopg-3.3.11.txt` and `...-psycopg-binary-3.3.11.txt` |")
    A("| `certifi` 2026.11.20 (Python SDK runtime; backend dev/test only) | **MPL-2.0** | Full MPL-2.0 text: **Appendix B** (`.../MPL-2.0.txt`); certifi's own notice: `.../certifi-2026.11.20-LICENSE.txt` |")
    A("| `@fontsource-variable/inter` 5.3.2, `@fontsource-variable/jetbrains-mono` 5.3.1 (frontend runtime; fonts bundled in the SPA) | **OFL-1.1** | Full texts: **Appendix C** (`.../OFL-1.1-Inter.txt`, `.../OFL-1.1-JetBrainsMono.txt`) |")
    A("| All other source components | MIT / ISC / BSD-2/3 / Apache-2.0 / 0BSD / MIT-0 / PSF-2.0 / `MIT AND ISC` | Per-package texts in `SBOM/licenses/npm/` and `SBOM/licenses/python/` (484/493 source-component entries have a copied license file across 403 unique files; see §8 for the 9 gaps) |")
    A("")
    A("**Note on `certifi`:** in the v0.1.0 review `certifi` was described as test-only. In")
    A("v0.1.1 it is a **runtime transitive dependency of the Python SDK** (`httpx` →")
    A("`httpcore`/`certifi`); it remains test-only for the backend (not in the api image).")
    A("The MPL-2.0 obligations therefore apply to the Python SDK runtime as well.")
    A("")
    A("---")
    A("")
    A("## 1. Backend runtime — `backend/requirements.txt` (26 resolved components)")
    A("")
    A("Installed into `opensmith-api:0.1.1` (API + worker), Python 3.12 / Debian 13.7.")
    A("SBOM: `SBOM/backend.cdx.json` (26 components, 26 with license field). The container")
    A("also contains base-OS packages and `pip` — see §7.")
    A("")
    A(table("pypi", be_rt, role=be_roles))
    A("")
    A("License totals: MIT 12 · BSD-3-Clause 7 · Apache-2.0 4 · **LGPL-3.0-only 2** ·")
    A("PSF-2.0 1. The two LGPL components are the only copyleft runtime components in")
    A("the application dependency set.")
    A("")
    A("## 2. Backend dev/test — `backend/requirements-dev.txt` (44 resolved; 18 not in runtime)")
    A("")
    A("**Not installed in the production image.** Installed on the Windows audit host;")
    A("transitive versions may differ on Linux. SBOM: `SBOM/backend-dev.cdx.json`.")
    A("Includes `certifi` (**MPL-2.0**) — test-only for the backend.")
    A("")
    A(table("pypi", be_dev_extra))
    A("")
    A("## 3. Python SDK — `sdks/python`")
    A("")
    A("### 3.1 Runtime (7 dependencies of `httpx>=0.24,<1`; no lockfile)")
    A("")
    A(table("pypi", py_rt))
    A("")
    A("License totals: BSD-3-Clause 3 (`httpx`, `httpcore`, `idna`) · MIT 2 (`anyio`, `h11`) ·")
    A("**MPL-2.0 1** (`certifi`) · PSF-2.0 1 (`typing_extensions`).")
    A("")
    A("### 3.2 Dev/test extra `[dev]` (8 additional; not shipped in the SDK wheel)")
    A("")
    A(table("pypi", py_dev_extra))
    A("")
    A("## 4. Frontend runtime — components in the shipped SPA bundle (99 of 314)")
    A("")
    A("`frontend-runtime.cdx.json` is the production closure derived from")
    A("`npm ls --omit=dev --all` (see SBOM README). Direct runtime dependencies:")
    A("")
    A(table("npm", fe_rt, order=fe_rt_direct))
    A("")
    A("Key transitive runtime components (full 99 in the SBOM + `SBOM/licenses/npm/`):")
    A("")
    key_trans = [k for k in sorted(fe_rt) if k not in fe_rt_direct and k.split("@")[0] in {
        "react-router", "react-router-dom", "cookie", "set-cookie-parser", "tslib", "victory-vendor",
        "d3-array", "d3-color", "d3-ease", "d3-format", "d3-interpolate", "d3-path", "d3-scale",
        "d3-shape", "d3-time", "d3-time-format", "d3-timer", "lodash", "react-is", "react-smooth",
        "react-transition-group", "dom-helpers", "prop-types", "recharts-scale", "decimal.js-light",
        "fast-equals", "eventemitter3", "tiny-invariant", "loose-envify", "js-tokens", "object-assign",
        "scheduler", "react-dom", "react", "use-callback-ref", "use-sidecar", "react-remove-scroll",
        "react-remove-scroll-bar", "react-style-singleton", "detect-node-es", "get-nonce",
    }]
    A(table("npm", fe_rt, order=key_trans))
    A("")
    A("License totals (runtime 99): MIT 81 · ISC 12 · BSD-3-Clause 2 · **OFL-1.1 2** ·")
    A("0BSD 1 · `MIT AND ISC` 1 (`victory-vendor`) · MIT 81 includes `react`/`react-dom`.")
    A("No GPL/AGPL/LGPL package is present in the frontend tree.")
    A("")
    A("## 5. Frontend dev/build — 215 components not shipped in the web runtime")
    A("")
    A("Direct `devDependencies` (all 215 incl. transitive in `frontend.cdx.json` +")
    A("`SBOM/licenses/npm/`):")
    A("")
    A(table("npm", fe_dev, order=fe_dev_direct))
    A("")
    A("Notable dev-only licenses: `typescript` Apache-2.0; `caniuse-lite` **CC-BY-4.0**")
    A("(attribution required if redistributed; build-time only, not in the SPA bundle);")
    A("`@csstools/color-helpers` MIT-0; `tslib` 0BSD; Apache/BSD/ISC/MIT otherwise.")
    A("No GPL/AGPL/LGPL in the frontend tree. These packages are **not present** in")
    A("`opensmith-web:0.1.1`; the dev-only vulnerabilities in this set are documented in")
    A("`DEPENDENCY_AUDIT.md` §4.3.")
    A("")
    A("## 6. TypeScript SDK — `sdks/typescript`")
    A("")
    A("**Zero runtime dependencies.** Published tarball contains only `dist/`, `LICENSE`,")
    A("`README.md`. All 87 components in `typescript-sdk.cdx.json` are dev/build-only")
    A("(and `typescript-sdk-runtime.cdx.json` has an empty components array by design):")
    A("")
    A(table("npm", ts_all, order=ts_dev_direct))
    A("")
    A("Remaining dev/build transitives: 82 in `SBOM/typescript-sdk.cdx.json` and")
    A("`SBOM/licenses/npm/`; MIT 80 · Apache-2.0 3 · BSD-3-Clause 2 · ISC 2. No")
    A("GPL/AGPL/LGPL. Dev-only vulnerabilities documented in `DEPENDENCY_AUDIT.md` §4.4.")
    A("")
    A("## 7. Container base images and OS packages")
    A("")
    A("The images embed their upstream base OS and tools; those components are under")
    A("their own licenses (not relicensed by Apache-2.0). Trivy image SBOMs:",)
    A("")
    A("| Image | Components (with/without license field) | Copyleft / notable OS licenses (Trivy metadata) |")
    A("|---|---:|---|")
    A("| `opensmith-api:0.1.1` | 114 (109 / 5) | Debian 13.7: GPL-2.0-only/or-later, GPL-3.0-only/or-later, LGPL-2.x/3.0, MPL-2.0, BSD, MIT, public-domain; `psycopg`/`psycopg-binary` LGPL-3.0-only; `pip` MIT |")
    A("| `opensmith-web:0.1.1` | 69 (68 / 1) | Alpine 3.21.3: GPL-2.0-only/or-later (busybox, apk-tools, alpine-baselayout), LGPL-2.1/3.0, MPL-2.0 (ca-certificates), MIT, BSD, X-11, Zlib, FTL; nginx BSD-2-Clause |")
    A("| `postgres:16-alpine` | 51 (44 / 7) | Alpine 3.25.1 + PostgreSQL 16 + Go tooling: PostgreSQL License; GPL-2.0/3.0, LGPL-2.x, MPL-2.0, ICU, MIT, BSD |")
    A("| `nginx:1.27-alpine` | 69 (68 / 1) | same base as web (Alpine 3.21.3) |")
    A("| `python:3.12-slim` | 89 (84 / 5) | Debian 13.7 packages; Python PSF-2.0; GPL/LGPL/MPL OS libraries |")
    A("| `node:22-alpine` (build stage only; not in final web image) | 218 (216 / 2) | Alpine 3.24.3 + Node.js MIT + bundled npm deps (ISC/MIT/Apache/BlueOak, GPL-2.0 base tools) |")
    A("")
    A("Sources: `SBOM/container-*.cdx.json`; license counts are in each file and the")
    A("manifest. **Trivy license metadata for OS packages is approximate** (OR-expressions,")
    A("non-SPDX labels such as `2-clause`, `license`, `curl`, `X-11`); 14 container")
    A("components have no license field. **No per-package OS license texts were copied")
    A("into this bundle**; the images' own `/usr/share/licenses` / `/usr/share/doc` and")
    A("upstream image sources/distro package archives remain the authoritative sources.")
    A("Distributing the images triggers the base OS licenses' notice/source obligations;")
    A("see `LICENSE_AUDIT.md` §5. A high-level OS-level LICENSE file is not a substitute")
    A("for per-package notices — treat the container OS notice bundle as a remaining gap.")
    A("")
    A("## 8. License-text collection coverage and gaps")
    A("")
    A("`SBOM/licenses/` contains verbatim license files for **484 of 493 source-component")
    A("entries** (pypi 92/92; npm 392/401) across **403 unique files** — the same")
    A("package@version can appear in several SBOM sets (e.g. `certifi`, `psycopg`).")
    A("Key texts are in `KEY-LICENSE-TEXTS/`. **9 npm components have no license file**")
    A("in `node_modules` and are identified from lockfile metadata only:")
    A("`@esbuild/win32-x64` (0.21.5, 0.25.12, 0.27.7, 0.28.2), `dlv@1.1.3`,")
    A("`saxes@6.0.0`, `stackback@0.0.2` (2 paths), `victory-vendor@36.9.2` (`MIT AND ISC`;")
    A("its license text is available upstream at <https://www.npmjs.com/package/victory-vendor/v/36.9.2>).")
    A("`caniuse-lite` (CC-BY-4.0) is dev-only; its data attribution must be preserved if")
    A("redistributed. Per-component index: `artifacts/.../licenses/license-texts-index.json`.")
    A("")
    A("## 9. Attribution / redistribution checklist (summary)")
    A("")
    A("- Keep `LICENSE` (Apache-2.0) with source and distributions; keep this notice bundle")
    A("  and the `SBOM/licenses/` texts with binary/image distributions.")
    A("- **LGPL-3.0-only (`psycopg`, `psycopg-binary`):** distribute the LGPL text and")
    A("  copyright notices; do not prevent replacement/relinking of the library; if you")
    A("  modify psycopg, make the modified library source available under LGPL-3.0;")
    A("  provide/offer corresponding source for the LGPL library as required.")
    A("- **MPL-2.0 (`certifi`, Python SDK runtime; backend dev-only):** keep notices/text;")
    A("  if you modify certifi's files, source of the modified files must be made available.")
    A("- **OFL-1.1 (Inter, JetBrains Mono fonts):** keep copyright + OFL text; do not sell")
    A("  the fonts by themselves; do not use reserved font names for modified versions.")
    A("- **Apache-2.0 components:** keep copyright/license notices; include NOTICE if present.")
    A("- **MIT/ISC/BSD/0BSD/MIT-0/PSF-2.0:** keep copyright + permission notices.")
    A("- **Container base OS (GPL/LGPL/MPL etc.):** distribute/offer upstream source as required;")
    A("  preserve OS package notices; include the upstream image notices.")
    A("- **Not legal advice; obtain counsel for distribution/compliance decisions.**")
    A("")
    A("---")
    A("")
    A("## Appendix A — GNU Lesser General Public License v3.0 (psycopg / psycopg-binary)")
    A("")
    A("Applies to `psycopg` 3.3.11 and `psycopg-binary` 3.3.11, licensed `LGPL-3.0-only`.")
    A("Verbatim from the installed `psycopg-3.3.11.dist-info/licenses/LICENSE.txt`;")
    A("`psycopg-binary`'s copy has identical terms (line-wrapped differently).")
    A("")
    A("```text")
    A(lgpl.rstrip())
    A("```")
    A("")
    A("## Appendix B — Mozilla Public License 2.0 (certifi)")
    A("")
    A("Applies to `certifi` 2026.11.20 (`MPL-2.0`), a runtime transitive of the Python SDK")
    A("and a backend dev/test dependency. Verbatim canonical text")
    A("(<https://www.mozilla.org/media/MPL/2.0/index.txt>, fetched 2026-12-24); certifi's")
    A("own MPL notice is in `SBOM/licenses/KEY-LICENSE-TEXTS/certifi-2026.11.20-LICENSE.txt`.")
    A("")
    A("```text")
    A(mpl.rstrip())
    A("```")
    A("")
    A("## Appendix C — SIL Open Font License 1.1 (bundled fonts)")
    A("")
    A("### C.1 Inter (`@fontsource-variable/inter` 5.3.2)")
    A("")
    A("```text")
    A(ofl_inter.rstrip())
    A("```")
    A("")
    A("### C.2 JetBrains Mono (`@fontsource-variable/jetbrains-mono` 5.3.1)")
    A("")
    A("```text")
    A(ofl_jb.rstrip())
    A("```")
    A("")
    A("---")
    A("")
    A(f"_Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')} from validated SBOMs by `scripts/supply-chain/render_notices.py`. Not legal advice; legal review is not complete or approved._")
    A("")

    OUT.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
