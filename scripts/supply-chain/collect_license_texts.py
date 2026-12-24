#!/usr/bin/env python3
"""Collect verbatim third-party license texts for the OpenSmith v0.1.1 SBOM set.

Sources (local, already-downloaded/installed tree; no network needed except the
pre-fetched .tmp/mpl2.0.txt):
  * backend/.tmp/sc-backend-{runtime,dev}/Lib/site-packages/*.dist-info/licenses/*
  * .tmp/sc-sdk-{runtime,dev}/Lib/site-packages/*.dist-info/licenses/*
  * frontend/node_modules/<package>/LICENSE* (mapped via package-lock.json)
  * sdks/typescript/node_modules/<package>/LICENSE* (mapped via package-lock.json)
  * dist-info license files for psycopg / psycopg-binary / certifi / fonts + MPL-2.0

Writes:
  reports/v0.1.1/SBOM/licenses/<ecosystem>/<name>@<version>/<license file>
  reports/v0.1.1/SBOM/licenses/KEY-LICENSE-TEXTS/... (LGPL-3.0-only, MPL-2.0, OFL-1.1, certifi notice)
  artifacts/v0.1.1/supply-chain/licenses/license-texts-index.json  (full machine index)

Not legal advice; coverage gaps (packages with no license file found) are
reported explicitly rather than papered over.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SBOM = ROOT / "reports" / "v0.1.1" / "SBOM"
LIC = SBOM / "licenses"
ART = ROOT / "artifacts" / "v0.1.1" / "supply-chain" / "licenses"


def safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._@+-]+", "_", s)


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def lic_ids(c: dict) -> list[str]:
    out = []
    for l in c.get("licenses") or []:
        if isinstance(l.get("license"), dict):
            x = l["license"]
            out.append(x.get("id") or x.get("name") or "?")
        elif l.get("expression"):
            out.append(l["expression"])
    return out


def copy_first(src: Path, destdir: Path, destname: str | None = None) -> str | None:
    if not src.exists():
        return None
    destdir.mkdir(parents=True, exist_ok=True)
    dst = destdir / (destname or safe(src.name))
    shutil.copyfile(src, dst)
    return str(dst.relative_to(SBOM)).replace("\\", "/")


def main() -> int:
    ART.mkdir(parents=True, exist_ok=True)
    LIC.mkdir(parents=True, exist_ok=True)
    key = LIC / "KEY-LICENSE-TEXTS"
    key.mkdir(parents=True, exist_ok=True)
    index: list[dict] = []

    # --- key required texts -------------------------------------------------
    # Canonical MPL-2.0 (certifi ships only the short MPL notice, not the full text).
    mpl = ROOT / ".tmp/mpl2.0.txt"
    if not mpl.exists():
        try:
            import urllib.request

            with urllib.request.urlopen("https://www.mozilla.org/media/MPL/2.0/index.txt", timeout=30) as resp:
                data = resp.read()
            if b"Mozilla Public License Version 2.0" in data:
                mpl.parent.mkdir(parents=True, exist_ok=True)
                mpl.write_bytes(data)
        except Exception as exc:  # noqa: BLE001
            print(f"WARN: could not fetch MPL-2.0 text: {exc}", file=sys.stderr)
    key_copies = [
        (ROOT / ".tmp/sc-backend-runtime/Lib/site-packages/psycopg-3.3.11.dist-info/licenses/LICENSE.txt", "LGPL-3.0-only-psycopg-3.3.11.txt"),
        (ROOT / ".tmp/sc-backend-runtime/Lib/site-packages/psycopg_binary-3.3.11.dist-info/licenses/LICENSE.txt", "LGPL-3.0-only-psycopg-binary-3.3.11.txt"),
        (ROOT / ".tmp/mpl2.0.txt", "MPL-2.0.txt"),
        (ROOT / ".tmp/sc-backend-dev/Lib/site-packages/certifi-2026.11.20.dist-info/licenses/LICENSE", "certifi-2026.11.20-LICENSE.txt"),
        (ROOT / "frontend/node_modules/@fontsource-variable/inter/LICENSE", "OFL-1.1-Inter.txt"),
        (ROOT / "frontend/node_modules/@fontsource-variable/jetbrains-mono/LICENSE", "OFL-1.1-JetBrainsMono.txt"),
    ]
    key_index = []
    for src, name in key_copies:
        if src.exists():
            dst = key / name
            shutil.copyfile(src, dst)
            key_index.append({"file": str(dst.relative_to(SBOM)).replace("\\", "/"), "bytes": dst.stat().st_size, "sha256": sha256(dst), "source": str(src.relative_to(ROOT)).replace("\\", "/")})
        else:
            key_index.append({"file": name, "status": "MISSING_SOURCE", "source": str(src)})
    (key / "README.md").write_text(
        "# Key third-party license texts\n\n"
        "Verbatim copies collected for the OpenSmith v0.1.1 license/notice bundle.\n"
        "See `../../THIRD_PARTY_LICENSES.md` and `../../LICENSE_AUDIT.md`.\n\n"
        + "\n".join(f"- `{e['file']}` — {e.get('bytes', 'MISSING')} bytes — source `{e['source']}`" for e in key_index)
        + "\n", encoding="utf-8")

    # --- python packages ----------------------------------------------------
    py_venvs = {
        "backend.cdx.json": ROOT / ".tmp/sc-backend-runtime/Lib/site-packages",
        "backend-dev.cdx.json": ROOT / ".tmp/sc-backend-dev/Lib/site-packages",
        "python-sdk.cdx.json": ROOT / ".tmp/sc-sdk-runtime/Lib/site-packages",
        "python-sdk-dev.cdx.json": ROOT / ".tmp/sc-sdk-dev/Lib/site-packages",
    }
    for sbom_file, site in py_venvs.items():
        bom = json.loads((SBOM / sbom_file).read_text(encoding="utf-8"))
        for c in bom.get("components", []):
            name, version = c["name"], c["version"]
            norm = re.sub(r"[-_.]+", "_", name).lower()
            cands = sorted(site.glob(f"{norm}-{version}.dist-info")) + sorted(site.glob(f"{norm}-*.dist-info"))
            d = cands[0] if cands else None
            destdir = LIC / "python" / safe(f"{name}@{version}")
            copied: list[str] = []
            if d and d.exists():
                for f in sorted((d / "licenses").glob("*")) if (d / "licenses").exists() else []:
                    if f.is_file():
                        r = copy_first(f, destdir, safe(f.name))
                        if r:
                            copied.append(r)
                for pat in ("LICENSE*", "COPYING*", "NOTICE*"):
                    for f in sorted(d.glob(pat)):
                        if f.is_file() and not (d / "licenses").exists():
                            r = copy_first(f, destdir, safe(f.name))
                            if r:
                                copied.append(r)
            index.append({"ecosystem": "pypi", "sbom": sbom_file, "name": name, "version": version, "license": lic_ids(c), "license_files": copied, "status": "text-copied" if copied else "no-license-file-found", "dist_info": d.name if d else None})

    # --- npm packages (via lockfile path -> node_modules) -------------------
    for sbom_file, project, lockfile in [
        ("frontend.cdx.json", ROOT / "frontend", ROOT / "frontend/package-lock.json"),
        ("typescript-sdk.cdx.json", ROOT / "sdks/typescript", ROOT / "sdks/typescript/package-lock.json"),
    ]:
        bom = json.loads((SBOM / sbom_file).read_text(encoding="utf-8"))
        lock = json.loads(lockfile.read_text(encoding="utf-8"))
        by_key: dict[str, str] = {}
        for path, meta in (lock.get("packages") or {}).items():
            if not path or not meta.get("version"):
                continue
            nm = path.split("node_modules/")[-1]
            by_key.setdefault(f"{nm}@{meta['version']}", path)
        for c in bom.get("components", []):
            name, version = c["name"], c["version"]
            relpath = by_key.get(f"{name}@{version}")
            destdir = LIC / "npm" / safe(f"{name}@{version}")
            copied = []
            if relpath:
                pkgdir = project / relpath
                if pkgdir.is_dir():
                    for pat in ("LICENSE*", "LICENCE*", "COPYING*", "NOTICE*"):
                        for f in sorted(pkgdir.glob(pat)):
                            if f.is_file() and f.stat().st_size < 400_000:
                                r = copy_first(f, destdir, safe(f.name))
                                if r:
                                    copied.append(r)
            index.append({"ecosystem": "npm", "sbom": sbom_file, "name": name, "version": version, "license": lic_ids(c), "license_files": copied, "status": "text-copied" if copied else "no-license-file-found", "lock_path": relpath})

    by_status: dict[str, int] = {}
    by_eco: dict[str, dict[str, int]] = {}
    for e in index:
        by_status[e["status"]] = by_status.get(e["status"], 0) + 1
        d = by_eco.setdefault(e["ecosystem"], {"total": 0, "with_text": 0, "without_text": 0})
        d["total"] += 1
        d["with_text" if e["status"] == "text-copied" else "without_text"] += 1
    manifest = {
        "schema": "opensmith-license-texts-index/1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "sbom_dir": "reports/v0.1.1/SBOM",
        "note": "Verbatim license files copied from installed package trees (Python dist-info licenses/, npm package root LICENSE*/COPYING*/NOTICE*). Packages with no license file found are listed with status=no-license-file-found; their license identifiers come from SBOM/registry metadata only. Container OS packages are not covered by this per-package bundle (see LICENSE_AUDIT.md).",
        "key_texts": key_index,
        "summary": {"total_components": len(index), "with_license_text": by_status.get("text-copied", 0), "without_license_text": by_status.get("no-license-file-found", 0), "by_ecosystem": by_eco},
        "components": index,
    }
    (ART / "license-texts-index.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(manifest["summary"], indent=2))
    missing = [f"{e['ecosystem']}:{e['name']}@{e['version']}" for e in index if e["status"] != "text-copied"]
    print("missing text:", len(missing))
    print(", ".join(missing[:40]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
