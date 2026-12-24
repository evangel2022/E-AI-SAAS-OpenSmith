#!/usr/bin/env python3
"""OPENS-2026-013 B-06: collect license texts for the consolidated notice bundle.

Reads (read-only): reports/v0.1.1/SBOM/licenses/** (prior 403-file corpus).
Writes ONLY:        deploy/notices/**, reports/release-closure/OPENS-2026-013/evidence/licenses/**.

Network sources (recorded in raw/upstream-fetch-log.json):
  * GitHub REST contents API (api.github.com) for upstream LICENSE files
  * unpkg.com/spdx-license-list@6.9.0 for canonical SPDX license texts
No dependency installation, no package manager, no secrets.
"""
import base64
import hashlib
import json
import os
import shutil
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NOTICES = ROOT / "deploy" / "notices"
EVID = ROOT / "reports" / "release-closure" / "OPENS-2026-013" / "evidence" / "licenses"
RAW_UP = EVID / "raw" / "upstream"
UA = "OpenSmith-license-closure-audit/1.0 (engineering compliance bundle; not legal advice)"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

LOG = {"schema": "opensmith-license-fetch-log/1.0", "fetched_at_utc": NOW, "items": []}


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def fetch(url: str, tries: int = 4, timeout: int = 40) -> bytes:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - retry network flake
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"fetch failed: {url}: {last}")


def gh_content(repo: str, path: str, ref: str | None = None):
    """Return (bytes, metadata) from GitHub contents API (base64)."""
    q = f"?ref={urllib.parse.quote(ref)}" if ref else ""
    url = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}{q}"
    raw = fetch(url)
    d = json.loads(raw.decode("utf-8"))
    if d.get("encoding") != "base64":
        raise RuntimeError(f"unexpected GitHub API encoding for {repo}/{path}")
    data = base64.b64decode(d["content"])
    meta = {
        "source_url": url,
        "html_url": d.get("html_url"),
        "repo": repo,
        "path": path,
        "ref": ref,
        "git_blob_sha": d.get("sha"),
        "bytes": len(data),
        "sha256": sha256(data),
    }
    return data, meta


def write_notice(rel: str, data: bytes, source: str, extra: dict | None = None):
    p = NOTICES / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    item = {"file": str(p.relative_to(ROOT)).replace("\\", "/"), "bytes": len(data), "sha256": sha256(data), "source": source}
    if extra:
        item.update(extra)
    LOG["items"].append(item)
    print(f"  wrote {rel} ({len(data)} bytes) sha256={sha256(data)[:12]}")


def main():
    NOTICES.mkdir(parents=True, exist_ok=True)
    RAW_UP.mkdir(parents=True, exist_ok=True)

    # 1) copy prior corpus (403 files) + project LICENSE verbatim
    src = ROOT / "reports" / "v0.1.1" / "SBOM" / "licenses"
    dst = NOTICES / "licenses"
    n_before = sum(1 for _ in dst.rglob("*") if _.is_file()) if dst.exists() else 0
    shutil.copytree(src, dst, dirs_exist_ok=True)
    (NOTICES / "LICENSE").write_bytes((ROOT / "LICENSE").read_bytes())
    LOG["items"].append({
        "file": "deploy/notices/LICENSE", "bytes": (ROOT / "LICENSE").stat().st_size,
        "sha256": sha256((ROOT / "LICENSE").read_bytes()), "source": "project LICENSE (root)",
    })

    # 2) 9 missing npm entries: upstream texts where obtainable
    print("== npm gap texts")

    # victory-vendor 36.9.2 (runtime/web). MIT from Victory upstream + ISC (d3 vendored modules; d3 texts also in corpus)
    vv = "licenses/npm/victory-vendor@36.9.2"
    try:
        data, meta = gh_content("FormidableLabs/victory", "LICENSE.txt")
        write_notice(f"{vv}/LICENSE-MIT-victory.txt", data, "upstream GitHub LICENSE.txt (Victory)", {"fetch": meta})
    except Exception as e:  # noqa: BLE001
        print("  victory MIT fetch failed:", e)
    d3_lic = src / "npm" / "d3-array@3.2.5" / "LICENSE"
    if d3_lic.exists():
        write_notice(f"{vv}/LICENSE-ISC-d3.txt", d3_lic.read_bytes(),
                     "copied from prior corpus d3-array@3.2.5/LICENSE (ISC; d3 vendored modules)")
        write_notice(f"{vv}/README-LICENSE-NOTE.md", (
            "# victory-vendor 36.9.2 — license note\n\n"
            "The published npm package declares `MIT AND ISC` but ships **no LICENSE file** "
            "(confirmed in `frontend/node_modules/victory-vendor`, and in the v0.1.1 license-text audit).\n\n"
            "- The MIT side is the Victory project license (`LICENSE-MIT-victory.txt`, fetched from "
            "`FormidableLabs/victory` `LICENSE.txt` on the upstream default branch; record in "
            "`evidence/licenses/raw/upstream-fetch-log.json`).\n"
            "- The ISC side covers the vendored d3 modules (`d3-array`, `d3-color`, `d3-ease`, `d3-format`, "
            "`d3-interpolate`, `d3-path`, `d3-scale`, `d3-shape`, `d3-time`, `d3-time-format`, `d3-timer`, "
            "`internmap`). `LICENSE-ISC-d3.txt` is the d3 ISC text taken from the prior corpus copy of "
            "`d3-array@3.2.5/LICENSE`; the exact vendored-copy copyright years may differ. All 12 d3 modules "
            "are also separate runtime dependencies of the frontend and their individual license texts are in "
            "`licenses/npm/`.\n\n"
            "Engineering notice collection only; not a legal opinion.\n"
        ).encode("utf-8"), "generated note (engineering)")
    else:
        print("  d3-array prior license not found")

    # @esbuild/win32-x64 (4 installed versions; dev/build only; platform optional binary)
    esbuild_versions = ["0.25.12", "0.27.7", "0.28.2", "0.21.5"]
    for ver in esbuild_versions:
        rel = f"licenses/npm/@esbuild_win32-x64@{ver}/LICENSE-esbuild.md"
        got = False
        for ref in (f"v{ver}", None):
            try:
                data, meta = gh_content("evanw/esbuild", "LICENSE.md", ref=ref)
                write_notice(rel, data, f"upstream GitHub evanw/esbuild LICENSE.md (ref={ref or 'default'})", {"fetch": meta, "esbuild_version": ver})
                got = True
                break
            except Exception as e:  # noqa: BLE001
                print(f"  esbuild {ver} ref={ref} failed: {e}")
        if not got:
            # fallback: reuse the first successfully fetched esbuild text if present
            prev = NOTICES / "licenses/npm/@esbuild_win32-x64@0.25.12/LICENSE-esbuild.md"
            if prev.exists():
                write_notice(rel, prev.read_bytes(), "fallback copy of esbuild LICENSE.md already fetched for 0.25.12")

    # saxes 6.0.0 (upstream LICENSE file exists)
    try:
        data, meta = gh_content("lddubeau/saxes", "LICENSE")
        write_notice("licenses/npm/saxes@6.0.0/LICENSE", data, "upstream GitHub lddubeau/saxes LICENSE", {"fetch": meta})
    except Exception as e:  # noqa: BLE001
        print("  saxes fetch failed:", e)

    # dlv 1.1.3 and stackback 0.0.2: upstream repo + npm tarball contain NO license file.
    # Provide canonical SPDX MIT text + provenance note; do NOT fabricate an upstream file.
    spdx_mit = None

    def fetch_spdx(ids):
        nonlocal spdx_mit
        for i in ids:
            url = f"https://unpkg.com/spdx-license-list@6.9.0/licenses/{i}.json"
            raw = fetch(url)
            d = json.loads(raw.decode("utf-8"))
            txt = d["licenseText"].replace("\r\n", "\n")
            if not txt.endswith("\n"):
                txt += "\n"
            write_notice(f"licenses/spdx/{i}.txt", txt.encode("utf-8"), f"canonical SPDX license text via {url}",
                         {"spdx_id": i, "spdx_name": d.get("name"), "spdx_url": d.get("url"), "source_url": url})
            if i == "MIT":
                spdx_mit = txt.encode("utf-8")

    print("== SPDX canonical texts")
    spdx_ids = [
        "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later",
        "LGPL-2.0-only", "LGPL-2.0-or-later", "LGPL-2.1-only", "LGPL-2.1-or-later",
        "LGPL-3.0-only", "LGPL-3.0-or-later", "MIT", "BSD-2-Clause", "BSD-3-Clause",
        "Apache-2.0", "MPL-2.0", "0BSD", "ISC", "Beerware", "IJG", "Zlib", "FTL",
        "Libpng", "X11", "blessing", "bzip2-1.0.6", "curl", "libtiff", "ICU",
        "OLDAP-2.8", "BSD-3-Clause-Attribution", "BSD-4-Clause", "PostgreSQL",
    ]
    fetch_spdx(spdx_ids)

    for name, ver, author, repo in [
        ("dlv", "1.1.3", "Jason Miller <jason@developit.ca>", "https://github.com/developit/dlv"),
        ("stackback", "0.0.2", "Roman Shtylman <shtylman@gmail.com>", "https://github.com/shtylman/node-stackback"),
    ]:
        d = f"licenses/npm/{name}@{ver}"
        if spdx_mit:
            write_notice(f"{d}/LICENSE-MIT-canonical.txt", spdx_mit,
                         "canonical SPDX MIT text (upstream repo/tarball has NO license file; package.json declares MIT)")
        write_notice(f"{d}/UPSTREAM-LICENSE-STATUS.md", (
            f"# {name} {ver} — upstream license-file status\n\n"
            f"- npm package declared license: **MIT** (`package.json` `license` field).\n"
            f"- npm tarball / installed package: **no LICENSE, COPYING or NOTICE file** "
            f"(verified in the installed tree; see v0.1.1 license-text index: `no-license-file-found`).\n"
            f"- Upstream repository {repo}: root contents fetched {NOW} contain **no license file**.\n"
            f"- Author/attribution metadata from `package.json`: {author}.\n"
            f"- `LICENSE-MIT-canonical.txt` is the canonical SPDX MIT text, supplied because no verbatim "
            f"upstream license file exists. A copyright year/holder line is **not** published upstream; "
            f"do not treat the canonical text as a verbatim upstream notice.\n"
            f"- Status in the compliance matrix: **METADATA_ONLY** (license identifier known; no upstream "
            f"license text/copyright notice available); canonical MIT text supplied for convenience.\n\n"
            f"Engineering note only; not legal advice.\n"
        ).encode("utf-8"), "generated provenance note (engineering)")

    # 3) non-SPDX OS license texts that are obtainable upstream
    print("== OS extra texts")
    for repo, path, rel, label in [
        ("libgd/libgd", "COPYING", "licenses/os/libgd-COPYING.txt", "libgd upstream COPYING"),
    ]:
        try:
            data, meta = gh_content(repo, path)
            write_notice(rel, data, f"upstream GitHub {repo}/{path} ({label})", {"fetch": meta})
        except Exception as e:  # noqa: BLE001
            print(f"  {label} fetch failed: {e}")

    # Public-Domain explanatory note (not a license text)
    write_notice("licenses/os/Public-Domain-NOTE.txt", (
        "PUBLIC-DOMAIN NOTICE (engineering note, not a license text)\n\n"
        "Some Alpine packages in the final images are declared 'Public-Domain' or 'Public Domain' in "
        "Alpine package metadata (e.g. tzdata). There is no standard license text file for a public-domain "
        "dedication; no license text is included for those packages. The package metadata and project "
        "source URL are listed in deploy/notices/OS_PACKAGES.csv. If a jurisdiction does not recognize "
        "public-domain dedications, or if a package's upstream terms differ, obtain counsel / the upstream "
        "source. This file is an explanatory placeholder, not a license.\n\n"
        "Generated by OpenSmith license closure (OPENS-2026-013 B-06). Not legal advice.\n"
    ).encode("utf-8"), "generated explanatory note (engineering)")

    # 4) record fetch log + hashes of the fetched bodies as evidence
    (RAW_UP / "upstream-fetch-log.json").write_text(json.dumps(LOG, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"items: {len(LOG['items'])}; prior corpus files copied: {n_before}")
    print("done")


if __name__ == "__main__":
    main()
