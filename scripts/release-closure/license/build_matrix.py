#!/usr/bin/env python3
"""OPENS-2026-013 B-06: build the license compliance matrix, OS notice lists and index.

Reads: final/base CycloneDX SBOMs, v0.1.1 app/SDK SBOMs, v0.1.1 license-text index,
       apk installed DBs extracted read-only from the images, deployed notice texts.
Writes (allowed scope only):
  reports/release-closure/OPENS-2026-013/LICENSE_COMPLIANCE_MATRIX.csv
  reports/release-closure/OPENS-2026-013/evidence/licenses/{inventory.json,license-texts-index.json,
      os-packages.csv,os-packages.json,matrix-summary.json}
  deploy/notices/OS_PACKAGES.csv, deploy/notices/OS_PACKAGES.md
"""
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TASK = ROOT / "reports" / "release-closure" / "OPENS-2026-013"
EVID = TASK / "evidence" / "licenses"
NOTICES = ROOT / "deploy" / "notices"
FINAL = ROOT / "artifacts" / "public-release-hardening" / "signing" / "sbom" / "final"
V011 = ROOT / "reports" / "v0.1.1" / "SBOM"
INDEX_FILE = ROOT / "artifacts" / "v0.1.1" / "supply-chain" / "licenses" / "license-texts-index.json"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

SCOPE_ORDER = ["runtime/api", "runtime/web", "runtime/postgres", "runtime/backend",
               "runtime/sdk-python", "runtime/sdk-typescript", "dev-only", "base"]

NGINX_PKGS = {"nginx", "nginx-module-geoip", "nginx-module-xslt", "nginx-module-njs",
              "nginx-module-acme", "nginx-module-image-filter"}

FINAL_IMAGES = {"api": "container-api.cdx.json", "web": "container-web.cdx.json", "postgres": "container-postgres.cdx.json"}
BASE_IMAGES = {"base-python": "container-base-python-3.12-alpine.cdx.json",
               "base-node": "container-base-node-22-alpine.cdx.json",
               "base-nginx": "container-base-nginx-1.30-alpine.cdx.json",
               "base-postgres": "container-base-postgres-16-alpine.cdx.json"}

# license token -> canonical text (under deploy/notices/licenses/)
CANON = {
    "Apache-2.0": "deploy/notices/licenses/spdx/Apache-2.0.txt",
    "BSD-2-Clause": "deploy/notices/licenses/spdx/BSD-2-Clause.txt",
    "BSD-3-Clause": "deploy/notices/licenses/spdx/BSD-3-Clause.txt",
    "BSD-3-Clause-Attribution": "deploy/notices/licenses/spdx/BSD-3-Clause-Attribution.txt",
    "BSD-4-Clause": "deploy/notices/licenses/spdx/BSD-4-Clause.txt",
    "GPL-2.0-only": "deploy/notices/licenses/spdx/GPL-2.0-only.txt",
    "GPL-2.0-or-later": "deploy/notices/licenses/spdx/GPL-2.0-or-later.txt",
    "GPL-3.0-only": "deploy/notices/licenses/spdx/GPL-3.0-only.txt",
    "GPL-3.0-or-later": "deploy/notices/licenses/spdx/GPL-3.0-or-later.txt",
    "LGPL-2.0-only": "deploy/notices/licenses/spdx/LGPL-2.0-only.txt",
    "LGPL-2.0-or-later": "deploy/notices/licenses/spdx/LGPL-2.0-or-later.txt",
    "LGPL-2.1-only": "deploy/notices/licenses/spdx/LGPL-2.1-only.txt",
    "LGPL-2.1-or-later": "deploy/notices/licenses/spdx/LGPL-2.1-or-later.txt",
    "LGPL-3.0-only": "deploy/notices/licenses/spdx/LGPL-3.0-only.txt",
    "LGPL-3.0-or-later": "deploy/notices/licenses/spdx/LGPL-3.0-or-later.txt",
    "MIT": "deploy/notices/licenses/spdx/MIT.txt",
    "MPL-2.0": "deploy/notices/licenses/spdx/MPL-2.0.txt",
    "0BSD": "deploy/notices/licenses/spdx/0BSD.txt",
    "ISC": "deploy/notices/licenses/spdx/ISC.txt",
    "Beerware": "deploy/notices/licenses/spdx/Beerware.txt",
    "IJG": "deploy/notices/licenses/spdx/IJG.txt",
    "Zlib": "deploy/notices/licenses/spdx/Zlib.txt",
    "FTL": "deploy/notices/licenses/spdx/FTL.txt",
    "Libpng": "deploy/notices/licenses/spdx/Libpng.txt",
    "X11": "deploy/notices/licenses/spdx/X11.txt",
    "blessing": "deploy/notices/licenses/spdx/blessing.txt",
    "bzip2-1.0.6": "deploy/notices/licenses/spdx/bzip2-1.0.6.txt",
    "curl": "deploy/notices/licenses/spdx/curl.txt",
    "libtiff": "deploy/notices/licenses/spdx/libtiff.txt",
    "ICU": "deploy/notices/licenses/spdx/ICU.txt",
    "OLDAP-2.8": "deploy/notices/licenses/spdx/OLDAP-2.8.txt",
    "PostgreSQL": "deploy/notices/licenses/spdx/PostgreSQL.txt",
    "GD": "deploy/notices/licenses/os/libgd-COPYING.txt",
    "Public-Domain": "deploy/notices/licenses/os/Public-Domain-NOTE.txt",
    "Public Domain": "deploy/notices/licenses/os/Public-Domain-NOTE.txt",
}

MATRIX_COLS = ["name", "version", "ecosystem", "source_url", "license", "license_text_path",
               "obligation_summary", "distribution_scope", "status", "notes"]


def read_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def parse_installed(text):
    out = {}
    for block in re.split(r"\n\s*\n", text.strip()):
        d = {}
        for line in block.splitlines():
            if len(line) >= 2 and line[1] == ":":
                d.setdefault(line[0], []).append(line[2:])
        if "P" in d:
            out[d["P"][0]] = {
                "package": d["P"][0], "version": d.get("V", [""])[0], "arch": d.get("A", [""])[0],
                "license": d.get("L", [""])[0], "origin": d.get("o", [""])[0],
                "upstream_url": d.get("U", [""])[0], "commit": d.get("c", [""])[0],
                "maintainer": d.get("m", [""])[0], "description": d.get("T", [""])[0],
            }
    return out


def raw_license_ids(c):
    ids = []
    for l in c.get("licenses", []):
        if "expression" in l:
            ids.append(l["expression"])
        else:
            x = l.get("license", {})
            v = x.get("id") or x.get("name") or ""
            if v and not v.startswith("License ::"):
                ids.append(v)
    seen, out = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def lic_of(c, fallback="NOASSERTION"):
    ids = raw_license_ids(c)
    return " AND ".join(ids) if ids else fallback


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def text_paths_ok(paths):
    for p in paths:
        if not (ROOT / p).is_file():
            raise SystemExit(f"missing referenced license text: {p}")


def obligation(lic, eco, scope_label):
    L = lic or ""
    parts = []
    u = L.upper()
    if "OFL-1.1" in u:
        parts.append("Retain font copyright + OFL-1.1 text; do not sell fonts alone; no Reserved Font Name on modified fonts")
    if "LGPL-3.0" in u and "psycopg" in u:
        parts.append("Include LGPL-3.0 text/notices; provide corresponding source for psycopg*/psycopg-binary; allow replacement/relinking; state modifications (none)")
    elif "LGPL" in u:
        parts.append("LGPL: include license text + copyright notices; provide corresponding source/source offer; allow replacement/relinking")
    if "GPL" in u:
        parts.append("GPL: include license text + copyright notices; provide corresponding source/source offer; no extra restrictions")
    if "MPL" in u:
        parts.append("Include MPL-2.0 text/notices; modified MPL files must stay MPL and their source made available")
    if "APACHE-2.0" in u:
        parts.append("Include Apache-2.0 text; retain NOTICE/copyright; state changes; no trademark grant")
    if any(t in u for t in ["MIT", "ISC", "BSD", "0BSD", "ZLIB", "X11", "FTL", "IJG", "LIBPNG", "LIBTIFF", "CURL", "BEERWARE", "BLESSING", "BZIP", "ICU", "OLDAP", "POSTGRESQL", "PSF", "GD"]):
        parts.append("Preserve copyright + permission/license notices; BSD-style no-endorsement")
    if "PUBLIC" in u and "DOMAIN" in u:
        parts.append("Public domain per metadata; no license text; attribution not required")
    if "CUSTOM" in u or "AOM" in u:
        parts.append("custom AOM patent license NOT obtained (metadata-only)")
    if not parts:
        parts.append("UNRESOLVED: license metadata missing; clarify before distribution")
    if eco == "apk":
        parts.append("Alpine OS package: upstream source availability/source offer not satisfied by this bundle")
    out = " | ".join(parts)
    if scope_label == "dev-only":
        out = "Dev/build only (not in final images): " + out + " (only if dev tree/node_modules redistributed)"
    elif scope_label == "base":
        out = "Base/build image only (not a final release artifact): " + out
    return out


def main():
    EVID.mkdir(parents=True, exist_ok=True)
    NOTICES.mkdir(parents=True, exist_ok=True)

    index = read_json(INDEX_FILE)
    idx_by_set = {}
    idx_by_nv = defaultdict(list)
    for e in index["components"]:
        idx_by_set[(e["sbom"], e["name"], e["version"])] = e
        idx_by_nv[(e["name"], e["version"])].append(e)

    # ---------- records (deduped by ecosystem + name + version, scopes merged) ----------
    records = {}

    def rec(eco, name, version):
        k = (eco, name, version)
        if k not in records:
            records[k] = {
                "name": name, "version": version or "", "ecosystem": eco, "scopes": set(), "sboms": set(),
                "license": "", "text_paths": [], "status": "", "notes": [], "origins": set(),
                "upstream_urls": set(), "commits": set(), "source": "", "text_origin": "",
            }
        return records[k]

    def add_scope(r, scope):
        r["scopes"].add(scope)

    def set_app_text(r, sbom_file, name, version):
        e = idx_by_set.get((sbom_file, name, version))
        if e is None:
            cands = idx_by_nv.get((name, version), [])
            e = cands[0] if cands else None
        if e and e.get("license_files"):
            paths = ["deploy/notices/" + f for f in e["license_files"]]
            if all((ROOT / p).is_file() for p in paths):
                r["text_paths"] = paths
                r["status"] = "EXISTING_TEXT"
                r["text_origin"] = "prior v0.1.1 corpus (reports/v0.1.1/SBOM/licenses; copied verbatim into deploy/notices)"
                return True
        return False

    # app sets
    app_sets = [
        ("backend.cdx.json", "runtime/backend", "runtime"),
        ("python-sdk.cdx.json", "runtime/sdk-python", "runtime"),
        ("python-sdk-dev.cdx.json", "dev-only", "dev"),
        ("frontend-runtime.cdx.json", "runtime/web", "runtime"),
        ("typescript-sdk.cdx.json", "dev-only", "dev"),
    ]
    runtime_keys = {}
    for s in ["backend.cdx.json", "python-sdk.cdx.json", "frontend-runtime.cdx.json", "typescript-sdk-runtime.cdx.json"]:
        runtime_keys[s] = {(c["name"], c.get("version") or "") for c in read_json(V011 / s).get("components", [])}
    # dev/full sets: subtract runtime closure
    dev_sets = [
        ("backend-dev.cdx.json", "backend.cdx.json"),
        ("python-sdk-dev.cdx.json", "python-sdk.cdx.json"),
        ("frontend.cdx.json", "frontend-runtime.cdx.json"),
    ]
    for sb, scope, kind in app_sets:
        comps = read_json(V011 / sb).get("components", [])
        for c in comps:
            name, ver = c["name"], c.get("version") or ""
            if sb == "python-sdk-dev.cdx.json" and (name, ver) in runtime_keys["python-sdk.cdx.json"]:
                continue
            purl = c.get("purl") or ""
            eco = "python" if purl.startswith("pkg:pypi") else "npm" if purl.startswith("pkg:npm") else None
            if not eco:
                continue
            r = rec(eco, name, ver)
            add_scope(r, scope)
            r["sboms"].add(sb)
            r["license"] = lic_of(c)
            set_app_text(r, sb, name, ver)
    for sb, rt in dev_sets:
        comps = read_json(V011 / sb).get("components", [])
        for c in comps:
            name, ver = c["name"], c.get("version") or ""
            if (name, ver) in runtime_keys[rt]:
                continue
            purl = c.get("purl") or ""
            eco = "python" if purl.startswith("pkg:pypi") else "npm" if purl.startswith("pkg:npm") else None
            if not eco:
                continue
            r = rec(eco, name, ver)
            add_scope(r, "dev-only")
            r["sboms"].add(sb)
            r["license"] = lic_of(c)
            set_app_text(r, sb, name, ver)

    # API image pypi components (25) — authoritative final-image Python set
    api_comps = read_json(FINAL / "container-api.cdx.json")["components"]
    for c in api_comps:
        purl = c.get("purl") or ""
        if not purl.startswith("pkg:pypi"):
            continue
        name, ver = c["name"], c.get("version") or ""
        r = rec("python", name, ver)
        add_scope(r, "runtime/api")
        r["sboms"].add("container-api.cdx.json")
        if not r["license"] or r["license"] == "NOASSERTION":
            r["license"] = lic_of(c)
        if not r["text_paths"]:
            set_app_text(r, "backend.cdx.json", name, ver)

    # gap text overrides for the 9 npm entries lacking prior texts
    for name, ver, paths, status, note in [
        ("victory-vendor", "36.9.2",
         ["deploy/notices/licenses/npm/victory-vendor@36.9.2/LICENSE-MIT-victory.txt",
          "deploy/notices/licenses/npm/victory-vendor@36.9.2/LICENSE-ISC-d3.txt"],
         "TEXT_INCLUDED",
         "Prior gap filled: upstream Victory LICENSE.txt (MIT) + d3 ISC text; package ships no LICENSE; all 12 vendored d3 modules are also runtime deps with separate texts"),
        ("saxes", "6.0.0", ["deploy/notices/licenses/npm/saxes@6.0.0/LICENSE"], "TEXT_INCLUDED",
         "Prior gap filled: upstream lddubeau/saxes LICENSE (ISC) fetched"),
        ("@esbuild/win32-x64", "0.25.12", ["deploy/notices/licenses/npm/@esbuild_win32-x64@0.25.12/LICENSE-esbuild.md"], "TEXT_INCLUDED",
         "Prior gap filled: upstream esbuild LICENSE.md; dev/build-only Windows optional binary"),
        ("@esbuild/win32-x64", "0.27.7", ["deploy/notices/licenses/npm/@esbuild_win32-x64@0.27.7/LICENSE-esbuild.md"], "TEXT_INCLUDED",
         "Prior gap filled: upstream esbuild LICENSE.md; dev/build-only Windows optional binary"),
        ("@esbuild/win32-x64", "0.28.2", ["deploy/notices/licenses/npm/@esbuild_win32-x64@0.28.2/LICENSE-esbuild.md"], "TEXT_INCLUDED",
         "Prior gap filled: upstream esbuild LICENSE.md; dev/build-only Windows optional binary"),
        ("@esbuild/win32-x64", "0.21.5", ["deploy/notices/licenses/npm/@esbuild_win32-x64@0.21.5/LICENSE-esbuild.md"], "TEXT_INCLUDED",
         "Prior gap filled: upstream esbuild LICENSE.md; dev/build-only Windows optional binary"),
        ("dlv", "1.1.3", ["deploy/notices/licenses/npm/dlv@1.1.3/LICENSE-MIT-canonical.txt"], "METADATA_ONLY",
         "Upstream repo + npm tarball contain NO license file (verified); package.json declares MIT; canonical SPDX MIT text supplied; copyright year not published"),
        ("stackback", "0.0.2", ["deploy/notices/licenses/npm/stackback@0.0.2/LICENSE-MIT-canonical.txt"], "METADATA_ONLY",
         "Upstream repo + npm tarball contain NO license file (verified); package.json declares MIT; canonical SPDX MIT text supplied; copyright year not published"),
    ]:
        for eco in ("npm",):
            r = records.get((eco, name, ver))
            if r is not None:
                r["text_paths"] = paths
                r["status"] = status
                r["text_origin"] = "new in OPENS-2026-013 B-06 (see raw/upstream/upstream-fetch-log.json)"
                r["notes"].append(note)
    # dlv / stackback only appear under npm; the loop already hit them.

    # OS packages: installed DB from final images + base images (read-only extraction)
    installed = {}
    for img in list(FINAL_IMAGES) + list(BASE_IMAGES):
        p = EVID / "raw" / "os" / img / "installed-db.txt"
        installed[img] = parse_installed(p.read_text(encoding="utf-8"))

    os_rows = []  # per-image OS package records (for OS_PACKAGES.csv / md and matrix)
    os_matrix = {}  # (name, version) -> row

    def os_text_info(name, version, license_str, img):
        if not license_str:
            return [], "UNKNOWN", "Alpine installed DB has no license field"
        if name in NGINX_PKGS:
            p = f"deploy/notices/licenses/os/nginx/{name}-COPYRIGHT.txt"
            if (ROOT / p).is_file():
                return [p], "TEXT_INCLUDED", "nginx/module COPYRIGHT extracted read-only from final web image /usr/share/licenses/<pkg>/COPYRIGHT"
            return [], "METADATA_ONLY", "nginx COPYRIGHT file not extracted"
        if name == "libgd":
            p = "deploy/notices/licenses/os/libgd-COPYING.txt"
            if (ROOT / p).is_file():
                return [p], "TEXT_INCLUDED", "Upstream libgd COPYING fetched (GitHub libgd/libgd); package 2.3.3-r10; image ships no license file"
        if name == "aom-libs":
            return [CANON["BSD-2-Clause"]], "METADATA_ONLY", "License 'BSD-2-Clause AND custom': BSD-2-Clause canonical text included; AOM 'custom' patent license text NOT obtained"
        # generic expression tokenization
        toks = [t.strip() for t in re.split(r"\s+(?:AND|OR)\s+", license_str) if t.strip()]
        paths, missing = [], []
        for t in toks:
            tn = t if t in CANON else ("Public-Domain" if t in ("Public Domain", "Public-Domain") else t)
            if tn in CANON and (ROOT / CANON[tn]).is_file():
                if CANON[tn] not in paths:
                    paths.append(CANON[tn])
            else:
                missing.append(t)
        if missing:
            return paths, "METADATA_ONLY", f"Alpine metadata only; no canonical text mapped for token(s): {', '.join(missing)}; no per-package copyright file in image"
        return paths, "METADATA_ONLY", "Alpine metadata only: declared license from /lib/apk/db/installed; canonical SPDX text(s) included; NO per-package copyright notice/LICENSE file in image; source offer not satisfied"

    # final images first (so nginx/libgd text status is available and authoritative)
    for img in list(FINAL_IMAGES) + list(BASE_IMAGES):
        sbom_file = FINAL_IMAGES.get(img) or BASE_IMAGES[img]
        sb = read_json(FINAL / sbom_file)
        scope = {"api": "runtime/api", "web": "runtime/web", "postgres": "runtime/postgres"}.get(img, "base")
        apk_comps = [c for c in sb["components"] if (c.get("purl") or "").startswith("pkg:apk")]
        db = installed[img]
        # check completeness
        missing_db = [c["name"] for c in apk_comps if c["name"] not in db]
        if missing_db:
            raise SystemExit(f"{img}: apk components missing in installed DB: {missing_db}")
        for c in apk_comps:
            p = db[c["name"]]
            name, ver = p["package"], p["version"]
            lic = p["license"]
            paths, status, tnote = os_text_info(name, ver, lic, img)
            os_rows.append({
                "image": img, "scope": scope, "sbom": sbom_file, "package": name, "version": ver,
                "declared_license": lic or "NOASSERTION", "alpine_origin": p["origin"],
                "upstream_url": p["upstream_url"], "aports_commit": p["commit"],
                "alpine_package_page": "https://pkgs.alpinelinux.org/packages?name=" + name,
                "license_text_path": ";".join(paths), "status": status, "text_note": tnote,
            })
            k = ("apk", name, ver)
            r = rec(*k)
            add_scope(r, scope)
            r["sboms"].add(sbom_file)
            r["license"] = lic or ""
            if paths and not r["text_paths"]:
                r["text_paths"] = paths
            if status == "TEXT_INCLUDED":
                r["status"] = "TEXT_INCLUDED"
                r["text_origin"] = "extracted from image /usr/share/licenses or fetched upstream (TEXT_INCLUDED)"
            elif not r["status"]:
                r["status"] = status
                r["text_origin"] = "OS package metadata + canonical SPDX text(s); no component-specific text"
            r["origins"].add(p["origin"])
            if p["upstream_url"]:
                r["upstream_urls"].add(p["upstream_url"])
            if p["commit"]:
                r["commits"].add(p["commit"])
            if tnote and tnote not in r["notes"]:
                r["notes"].append(tnote)

    # base non-apk components: node npm, python pip, postgres go modules + gosu
    for img, sbom_file in BASE_IMAGES.items():
        sb = read_json(FINAL / sbom_file)
        for c in sb["components"]:
            purl = c.get("purl") or ""
            if c["type"] == "operating-system" or purl.startswith("pkg:apk"):
                continue
            name, ver = c["name"], c.get("version") or ""
            if purl.startswith("pkg:npm"):
                eco = "npm"
            elif purl.startswith("pkg:pypi"):
                eco = "python"
            elif purl.startswith("pkg:golang"):
                eco = "golang"
            else:
                eco = "binary"
            r = rec(eco, name, ver)
            add_scope(r, "base")
            r["sboms"].add(sbom_file)
            r["license"] = lic_of(c, fallback="")
            if eco == "npm":
                r["upstream_urls"].add("https://www.npmjs.com/package/" + name + "/v/" + ver)
                # reuse existing corpus text if same name+version exists
                if not set_app_text(r, sbom_file, name, ver):
                    if r["license"]:
                        r["status"] = "METADATA_ONLY"
                        r["text_origin"] = "no text collected for base-image npm tooling (not shipped in final image)"
                    else:
                        r["status"] = "UNKNOWN"
                r["notes"].append("base node build-stage image only; not present in final web image")
            elif eco == "python":
                r["upstream_urls"].add("https://pypi.org/project/" + name + "/" + ver + "/")
                r["text_paths"] = [CANON["MIT"]]
                r["status"] = "METADATA_ONLY"
                r["text_origin"] = "canonical SPDX MIT text only (base image pip; not in final API image)"
                r["notes"].append("base python image pip; removed from final flattened API image")
            else:
                if eco == "golang":
                    r["upstream_urls"].add("https://pkg.go.dev/" + name + "@" + ver)
                else:
                    r["upstream_urls"].add("https://github.com/tianon/gosu")
                r["status"] = "UNKNOWN"
                r["text_origin"] = "no license field in Trivy SBOM; base image only; not audited"
                r["notes"].append("base postgres image only; not present in final postgres image; license unresolved in SBOM (do not infer)")

    # ---------- build matrix rows ----------
    rows = []
    for k, r in records.items():
        scopes = [s for s in SCOPE_ORDER if s in r["scopes"]]
        scope = ";".join(scopes)
        primary = "base" if scopes == ["base"] else ("dev-only" if scopes == ["dev-only"] else "runtime")
        lic = r["license"] or "NOASSERTION"
        paths = r["text_paths"]
        status = r["status"] or ("UNKNOWN" if lic == "NOASSERTION" else "METADATA_ONLY")
        text_paths_ok(paths)
        # source URL
        if r["ecosystem"] == "python":
            src = "https://pypi.org/project/" + r["name"] + "/" + r["version"] + "/"
        elif r["ecosystem"] == "npm":
            src = "https://www.npmjs.com/package/" + r["name"] + "/v/" + r["version"]
        elif r["ecosystem"] == "apk":
            src = sorted(r["upstream_urls"])[0] if r["upstream_urls"] else "https://pkgs.alpinelinux.org/packages?name=" + r["name"]
        elif r["ecosystem"] == "golang":
            src = "https://pkg.go.dev/" + r["name"] + "@" + r["version"]
        else:
            src = sorted(r["upstream_urls"])[0] if r["upstream_urls"] else ""
        note_parts = []
        if r["sboms"]:
            note_parts.append("sbom=" + ",".join(sorted(r["sboms"])))
        if r["ecosystem"] == "apk":
            if r["origins"]:
                note_parts.append("alpine_origin=" + ",".join(sorted(r["origins"])))
            if r["commits"]:
                note_parts.append("aports_commit=" + ",".join(sorted(r["commits"])))
        note_parts.extend(r["notes"])
        if scope == "dev-only;base" or "base" in scopes and "dev-only" in scopes:
            note_parts.append("base/build-only component")
        rows.append({
            "name": r["name"], "version": r["version"], "ecosystem": r["ecosystem"],
            "source_url": src, "license": lic, "license_text_path": ";".join(paths),
            "obligation_summary": obligation(lic, r["ecosystem"], primary if primary != "runtime" else scope),
            "distribution_scope": scope, "status": status,
            "notes": " | ".join(note_parts),
        })

    rows.sort(key=lambda x: (SCOPE_ORDER.index(x["distribution_scope"].split(";")[0]) if x["distribution_scope"].split(";")[0] in SCOPE_ORDER else 99,
                             x["ecosystem"], x["name"].lower(), x["version"]))

    # write matrix
    mpath = TASK / "LICENSE_COMPLIANCE_MATRIX.csv"
    with open(mpath, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=MATRIX_COLS)
        w.writeheader()
        w.writerows(rows)

    # ---------- OS package outputs ----------
    final_os = [o for o in os_rows if o["image"] in FINAL_IMAGES]
    with open(NOTICES / "OS_PACKAGES.csv", "w", encoding="utf-8", newline="") as f:
        cols = ["image", "package", "version", "declared_license", "alpine_origin", "upstream_url",
                "aports_commit", "alpine_package_page", "license_text_path", "status", "text_note"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for o in final_os:
            w.writerow({k: o[k] for k in cols})
    with open(EVID / "os-packages.csv", "w", encoding="utf-8", newline="") as f:
        cols = ["image", "scope", "sbom", "package", "version", "declared_license", "alpine_origin",
                "upstream_url", "aports_commit", "alpine_package_page", "license_text_path", "status", "text_note"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for o in os_rows:
            w.writerow({k: o[k] for k in cols})
    (EVID / "os-packages.json").write_text(json.dumps({
        "schema": "opensmith-os-packages/1.0", "generated_at": NOW,
        "source": "read-only /lib/apk/db/installed from final/base images + CycloneDX final SBOMs",
        "note": "license = Alpine declared license field L:; text_path = canonical SPDX or extracted COPYRIGHT; metadata-only means no per-package copyright notice/LICENSE file was obtained",
        "rows": os_rows,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # OS_PACKAGES.md
    md = []
    md.append("# OpenSmith v0.1.1 final images — Alpine OS package notice list\n")
    md.append(f"Generated: {NOW} (UTC) by `scripts/release-closure/license/build_matrix.py` (OPENS-2026-013 B-06).\n")
    md.append("**Engineering notice list; not legal advice; legal review NOT APPROVED.**\n")
    md.append("Source: `/lib/apk/db/installed` read read-only from each frozen final image; reconciled 1:1 with "
              "the Trivy CycloneDX SBOMs (`container-api/web/postgres.cdx.json`, final). `declared_license` is "
              "Alpine's `L:` license metadata (the authoritative package declaration); Trivy's normalized "
              "license field is not used here for OS rows because it splits/rewrites expressions (e.g. "
              "`2-clause BSD-like license` → `2-clause`/`BSD-3-Clause`/`license`).\n")
    md.append("**Text requirement / status:**\n")
    md.append("- `TEXT_INCLUDED` — component-specific licence/copyright text obtained (nginx + 5 modules: "
              "`/usr/share/licenses/*/COPYRIGHT` extracted from the final web image; `libgd`: upstream `COPYING` fetched).")
    md.append("- `METADATA_ONLY` — package name/version/declared licence/origin/upstream URL and canonical "
              "SPDX text(s) for the declared licence family are included, but **no per-package copyright "
              "notice or upstream LICENSE file** was obtained; no per-package source offer is made here.")
    md.append("- `UNKNOWN` — no licence field in the installed DB (virtual meta packages); unresolved.")
    md.append("\n`source URL` = upstream project URL from APK installed DB `U:` (plus Alpine origin and aports "
              "commit `c:` in `OS_PACKAGES.csv`; Alpine package page: `https://pkgs.alpinelinux.org/packages?name=<pkg>`). "
              "Alpine source code is available from Alpine aports (`https://gitlab.alpinelinux.org/alpine/aports`) at the "
              "recorded origin/commit; a written source offer for the images has NOT been produced.\n")
    for img, label in [("api", "API"), ("web", "Web (nginx)"), ("postgres", "PostgreSQL")]:
        rr = [o for o in final_os if o["image"] == img]
        md.append(f"\n## {label} image — {len(rr)} APK packages (`opensmith-{img}:0.1.1-public`)\n")
        md.append("| Package | Version | Declared license | Origin (aports) | Upstream URL | Text status | Text file(s) |")
        md.append("|---|---|---|---|---|---|---|")
        for o in rr:
            tp = o["license_text_path"]
            short = ", ".join(Path(x).name for x in tp.split(";") if x) if tp else "—"
            md.append(f"| `{o['package']}` | {o['version']} | {o['declared_license']} | `{o['alpine_origin']}` | "
                      f"{o['upstream_url']} | {o['status']} | {short} |")
    (NOTICES / "OS_PACKAGES.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # ---------- text index + inventory ----------
    text_index = []
    for r in rows:
        paths = [p for p in r["license_text_path"].split(";") if p]
        text_index.append({
            "name": r["name"], "version": r["version"], "ecosystem": r["ecosystem"],
            "license": r["license"], "status": r["status"], "distribution_scope": r["distribution_scope"],
            "license_text_path": paths, "source_url": r["source_url"],
        })
    (EVID / "license-texts-index.json").write_text(json.dumps({
        "schema": "opensmith-release-closure-license-texts-index/1.0", "generated_at": NOW,
        "note": "Every license_text_path is relative to the repository root and must exist. Status definitions are in THIRD_PARTY_NOTICES.md / evidence/licenses/README.md.",
        "entries": text_index,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # reconciliation counts
    sbom_summary = {}
    for fn in ["container-api.cdx.json", "container-web.cdx.json", "container-postgres.cdx.json",
               "container-base-python-3.12-alpine.cdx.json", "container-base-node-22-alpine.cdx.json",
               "container-base-nginx-1.30-alpine.cdx.json", "container-base-postgres-16-alpine.cdx.json"]:
        d = read_json(FINAL / fn)
        cs = d["components"]
        sbom_summary[fn] = {
            "spec_version": d.get("specVersion"),
            "components": len(cs),
            "by_type": dict(Counter(c["type"] for c in cs)),
            "by_purl_prefix": dict(Counter((c.get("purl") or "none").split("/")[0] for c in cs)),
            "without_license_field": sum(1 for c in cs if not c.get("licenses")),
            "sha256": sha256_file(FINAL / fn),
            "bytes": (FINAL / fn).stat().st_size,
        }
    for fn in ["backend.cdx.json", "backend-dev.cdx.json", "frontend.cdx.json", "frontend-runtime.cdx.json",
               "python-sdk.cdx.json", "python-sdk-dev.cdx.json", "typescript-sdk.cdx.json", "typescript-sdk-runtime.cdx.json"]:
        d = read_json(V011 / fn)
        cs = d.get("components", [])
        sbom_summary["v0.1.1/" + fn] = {
            "components": len(cs),
            "by_purl_prefix": dict(Counter((c.get("purl") or "none").split("/")[0] for c in cs)),
            "sha256": sha256_file(V011 / fn), "bytes": (V011 / fn).stat().st_size,
        }

    status_counts = dict(Counter(r["status"] for r in rows))
    scope_counts = dict(Counter(r["distribution_scope"] for r in rows))
    eco_counts = dict(Counter(r["ecosystem"] for r in rows))
    runtime_rows = [r for r in rows if "runtime/" in r["distribution_scope"]]
    runtime_status = dict(Counter(r["status"] for r in runtime_rows))

    inventory = {
        "schema": "opensmith-release-closure-license-inventory/1.0",
        "generated_at": NOW, "task": "OPENS-2026-013 B-06",
        "project": {"license": "Apache-2.0", "license_sha256": sha256_file(ROOT / "LICENSE")},
        "sboms": sbom_summary,
        "matrix": {
            "rows": len(rows), "columns": MATRIX_COLS,
            "by_status": status_counts, "by_scope": scope_counts, "by_ecosystem": eco_counts,
            "runtime_rows": len(runtime_rows), "runtime_by_status": runtime_status,
            "rows_with_license_text": sum(1 for r in rows if r["license_text_path"]),
            "rows_without_license_text": sum(1 for r in rows if not r["license_text_path"]),
        },
        "os_packages": {
            "counts": {k: sum(1 for o in os_rows if o["image"] == k) for k in list(FINAL_IMAGES) + list(BASE_IMAGES)},
            "status_counts_final": dict(Counter(o["status"] for o in os_rows if o["image"] in FINAL_IMAGES)),
            "status_counts_all": dict(Counter(o["status"] for o in os_rows)),
        },
        "image_reconciliation": {
            "api": {"sbom_components": sbom_summary["container-api.cdx.json"]["components"], "matrix_rows_excluding_os_root": 63,
                    "detail": "63 third-party library rows (25 PyPI + 38 APK incl. .python-rundeps meta) + 1 operating-system root (not a licensed component row)"},
            "web": {"sbom_components": sbom_summary["container-web.cdx.json"]["components"], "matrix_rows_excluding_os_root": 71,
                    "detail": "71 APK rows + 1 operating-system root (alpine 3.24.4); SPA npm runtime closure = 99 rows from v0.1.1 frontend-runtime SBOM (not scanned by Trivy web SBOM)"},
            "postgres": {"sbom_components": sbom_summary["container-postgres.cdx.json"]["components"], "matrix_rows_excluding_os_root": 46,
                         "detail": "46 APK rows (incl. .postgresql-rundeps meta) + 1 operating-system root"},
        },
        "notes": [
            "Rows are deduplicated by (ecosystem, name, version); distribution_scope merges all scopes where the same component appears.",
            "operating-system root markers (alpine 3.25.1 / 3.24.4 / 3.24.3) are not license rows; their APK packages are listed individually.",
            "Base-image rows are build/base references, not final release artifacts; they are separated by distribution_scope=base.",
            "v0.1.1 source-set SBOMs are reused for SPA npm, SDK and dev closures; final container SBOMs cover OS packages and API PyPI set only.",
        ],
    }
    (EVID / "inventory.json").write_text(json.dumps(inventory, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (EVID / "matrix-summary.json").write_text(json.dumps({
        "generated_at": NOW, "rows": len(rows), "by_status": status_counts, "by_scope": scope_counts,
        "runtime_rows": len(runtime_rows), "runtime_by_status": runtime_status,
    }, indent=2) + "\n", encoding="utf-8")

    print("rows:", len(rows))
    print("by_status:", status_counts)
    print("by_scope:", scope_counts)
    print("by_eco:", eco_counts)
    print("runtime:", len(runtime_rows), runtime_status)
    print("OS final:", {k: sum(1 for o in os_rows if o["image"] == k) for k in FINAL_IMAGES})
    print("OS status final:", Counter(o["status"] for o in os_rows if o["image"] in FINAL_IMAGES))


if __name__ == "__main__":
    main()
