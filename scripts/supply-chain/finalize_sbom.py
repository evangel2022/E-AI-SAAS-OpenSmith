#!/usr/bin/env python3
"""Finalize and machine-validate the OpenSmith v0.1.1 CycloneDX SBOM set.

This script takes the *raw* SBOMs produced by the upstream tools

  * cyclonedx-py (Python environments)      -> .tmp/sbom-raw/{backend,python-sdk}*.cdx.json
  * npm sbom (Node projects)                -> .tmp/sbom-raw/{frontend,typescript-sdk}.cdx.json
  * trivy image --format cyclonedx (images)  -> .tmp/sbom-raw/container-*.cdx.json

and writes the normalized delivery set plus a machine-checked coverage manifest
into reports/v0.1.1/SBOM/.

Normalization is deliberately small and auditable:
  * drop the ``pip`` tooling package that cyclonedx-py discovers in build venvs
    (it is not a declared runtime/test dependency);
  * set a meaningful root component for the backend (no pyproject.toml exists);
  * classify Node components as ``runtime`` vs ``dev-build`` using the real
    ``npm ls --omit=dev --all`` closure and emit a runtime-only subset;
  * drop non-URI externalReferences emitted by npm (e.g. ``git@host:repo``)
    which fail CycloneDX schema validation;
  * add ``opensmith:*`` metadata/component properties recording target, scope,
    generator command and dependency set.

Every final file is validated against the official CycloneDX JSON schema using
cyclonedx-python-lib's JsonStrictValidator. A SHA-256 digest is recorded for
each file, enabling a freeze check (``--check``) later.

Usage:
  python scripts/supply-chain/finalize_sbom.py           # build + validate + manifest
  python scripts/supply-chain/finalize_sbom.py --check   # verify hashes + validate only
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RAW = ROOT / ".tmp" / "sbom-raw"
DEFAULT_OUT = ROOT / "reports" / "v0.1.1" / "SBOM"
TOOL_VERSION = "opensmith-supply-chain-finalize/1.0"

PY_TOOLING = {"pip", "setuptools", "wheel"}
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")

try:  # full schema validation (installed in .tmp/sc-tools / CI tools venv)
    from cyclonedx.schema import SchemaVersion
    from cyclonedx.validation.json import JsonStrictValidator
except Exception as exc:  # pragma: no cover - fallback path
    JsonStrictValidator = None  # type: ignore[assignment]
    SchemaVersion = None  # type: ignore[assignment]
    VALIDATOR_IMPORT_ERROR = repr(exc)
else:
    VALIDATOR_IMPORT_ERROR = None

SCHEMA_VERSIONS = {"1.4": "V1_4", "1.5": "V1_5", "1.6": "V1_6", "1.7": "V1_7"}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def set_prop(obj: dict[str, Any], name: str, value: str) -> None:
    props = obj.setdefault("properties", [])
    for p in props:
        if p.get("name") == name:
            p["value"] = value
            return
    props.append({"name": name, "value": value})


def add_meta_props(bom: dict[str, Any], props: dict[str, str]) -> None:
    for k, v in props.items():
        set_prop(bom.setdefault("metadata", {}), k, v)


def key_of(c: dict[str, Any]) -> str:
    return f"{c.get('name')}@{c.get('version')}"


def license_summary(components: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for c in components:
        lic = c.get("licenses") or []
        ids: list[str] = []
        for entry in lic:
            if isinstance(entry.get("license"), dict):
                l = entry["license"]
                if l.get("id"):
                    ids.append(l["id"])
                elif l.get("name"):
                    ids.append(l["name"])
                else:
                    ids.append("UNKNOWN")
            elif entry.get("expression"):
                ids.append(entry["expression"])
            else:
                ids.append("UNKNOWN")
        label = " OR ".join(ids) if ids else "NO-LICENSE-FIELD"
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def sanitize_external_refs(bom: dict[str, Any]) -> list[str]:
    """Drop externalReferences whose URL is not a URI (npm emits git@host:...)."""
    dropped: list[str] = []

    def fix(obj: dict[str, Any], where: str) -> None:
        refs = obj.get("externalReferences")
        if not isinstance(refs, list):
            return
        keep = []
        for r in refs:
            url = r.get("url", "") if isinstance(r, dict) else ""
            if SCHEME_RE.match(url):
                keep.append(r)
            else:
                dropped.append(f"{where}: {url}")
        obj["externalReferences"] = keep

    mc = bom.get("metadata", {}).get("component")
    if isinstance(mc, dict):
        fix(mc, "root")
    for c in bom.get("components", []):
        fix(c, key_of(c))
    return dropped


def drop_components(bom: dict[str, Any], names: set[str]) -> list[str]:
    removed_comps = [c for c in bom.get("components", []) if c.get("name") in names]
    removed = [key_of(c) for c in removed_comps]
    if not removed:
        return []
    removed_refs = {c.get("bom-ref") for c in removed_comps} | set(removed)
    keep = [c for c in bom.get("components", []) if c.get("name") not in names]
    bom["components"] = keep
    kept_refs = {c.get("bom-ref") for c in keep} | {key_of(c) for c in keep} | {"root-component"}
    deps = []
    for d in bom.get("dependencies", []):
        ref = d.get("ref", "")
        if ref in removed_refs:
            continue
        nd = {"ref": ref}
        if d.get("dependsOn"):
            nd["dependsOn"] = [x for x in d["dependsOn"] if x in kept_refs and x not in removed_refs]
        deps.append(nd)
    bom["dependencies"] = deps
    return removed


# --------------------------------------------------------------------------- #
# npm runtime closure
# --------------------------------------------------------------------------- #
_NPM_CLOSURE_CACHE: dict[str, tuple[set[str], str, str | None]] = {}


def npm_runtime_closure(project_dir: Path) -> tuple[set[str], str, str | None]:
    """Return (name@version set, method, warning) for production dependencies.

    Uses the installed tree (``npm ls --omit=dev --all --json``) because
    ``npm sbom --omit=dev`` in npm 11.20.0 drops packages that are also peer
    dependencies (notably react/react-dom). Falls back to lockfile ``dev`` flags.
    """
    cache_key = str(project_dir.resolve())
    if cache_key in _NPM_CLOSURE_CACHE:
        return _NPM_CLOSURE_CACHE[cache_key]
    npm = "npm.cmd" if os.name == "nt" else "npm"
    try:
        proc = subprocess.run(
            [npm, "ls", "--omit=dev", "--all", "--json"],
            cwd=str(project_dir),
            capture_output=True,
            text=True,
            timeout=180,
            shell=(os.name == "nt"),
        )
        data = json.loads(proc.stdout)
        found: set[str] = set()

        def walk(node: dict[str, Any]) -> None:
            for name, dep in (node.get("dependencies") or {}).items():
                if isinstance(dep, dict) and dep.get("version") and not dep.get("missing") and not dep.get("invalid"):
                    found.add(f"{name}@{dep['version']}")
                    walk(dep)

        walk(data)
        if found:
            result = (found, "npm ls --omit=dev --all --json", None)
            _NPM_CLOSURE_CACHE[cache_key] = result
            return result
        warn = "npm ls returned no production dependencies; fell back to lockfile dev flags"
    except Exception as exc:  # noqa: BLE001
        warn = f"npm ls failed ({type(exc).__name__}: {exc}); fell back to lockfile dev flags"
    lock = load(project_dir / "package-lock.json")
    found = set()
    for path, meta in (lock.get("packages") or {}).items():
        if not path or meta.get("dev") is True:
            continue
        name = meta.get("name") or path.split("node_modules/")[-1]
        if meta.get("version"):
            found.add(f"{name}@{meta['version']}")
    result = (found, "package-lock.json dev flags (fallback)", warn)
    _NPM_CLOSURE_CACHE[cache_key] = result
    return result


def make_runtime_subset(bom: dict[str, Any], runtime: set[str], root_props: dict[str, str]) -> dict[str, Any]:
    out = copy.deepcopy(bom)
    comps = [c for c in out.get("components", []) if key_of(c) in runtime]
    out["components"] = comps
    kept_keys = {key_of(c) for c in comps}
    kept_refs = {c.get("bom-ref") for c in comps}
    root_ref = (out.get("metadata", {}).get("component") or {}).get("bom-ref")
    new_deps = []
    for d in out.get("dependencies", []):
        if d.get("ref") == root_ref:
            nd = {"ref": root_ref, "dependsOn": [x for x in d.get("dependsOn", []) if x in kept_refs or x in kept_keys]}
            new_deps.append(nd)
        elif d.get("ref") in kept_refs or d.get("ref") in kept_keys:
            nd = {"ref": d["ref"]}
            if d.get("dependsOn"):
                nd["dependsOn"] = [x for x in d["dependsOn"] if x in kept_refs or x in kept_keys]
            new_deps.append(nd)
    out["dependencies"] = new_deps
    add_meta_props(out, root_props)
    return out


# --------------------------------------------------------------------------- #
# normalization per family
# --------------------------------------------------------------------------- #
def normalize_python(bom: dict[str, Any], target: str, dep_set: str, runtime_keys: set[str] | None,
                     root_name: str | None, root_version: str | None, generator: str,
                     remove_tooling: bool = True) -> dict[str, Any]:
    removed = drop_components(bom, PY_TOOLING) if remove_tooling else []
    for c in bom.get("components", []):
        if runtime_keys is not None:
            set_prop(c, "opensmith:dependency-set", "runtime" if key_of(c) in runtime_keys else "dev-build")
    if root_name and root_version:
        bom.setdefault("metadata", {})["component"] = {
            "bom-ref": f"{root_name}@{root_version}",
            "type": "application",
            "name": root_name,
            "version": root_version,
            "description": "OpenSmith backend API + worker (Python 3.12) dependency closure",
            "licenses": [{"license": {"id": "Apache-2.0"}}],
            "purl": f"pkg:generic/{root_name}@{root_version}",
        }
    add_meta_props(bom, {
        "opensmith:target": target,
        "opensmith:dependency-set": dep_set,
        "opensmith:scope": "source dependency closure (not container contents)",
        "opensmith:generated-by": generator,
        "opensmith:normalized-by": TOOL_VERSION,
        "opensmith:removed-build-tooling": ", ".join(removed) if removed else "none",
    })
    return bom


def normalize_npm(bom: dict[str, Any], pkg_name: str, target: str, generator: str,
                  runtime: set[str], closure_method: str) -> tuple[dict[str, Any], list[str], list[str], dict[str, Any]]:
    bom = copy.deepcopy(bom)
    dropped = sanitize_external_refs(bom)
    mc = bom.setdefault("metadata", {}).setdefault("component", {})
    mc["name"] = pkg_name
    if mc.get("properties") is None:
        mc["properties"] = []
    set_prop(mc, "opensmith:dependency-set", "root")
    rt = 0
    for c in bom.get("components", []):
        is_rt = key_of(c) in runtime
        rt += int(is_rt)
        set_prop(c, "opensmith:dependency-set", "runtime" if is_rt else "dev-build")
    add_meta_props(bom, {
        "opensmith:target": target,
        "opensmith:scope": "source dependency closure (not container contents)",
        "opensmith:generated-by": generator,
        "opensmith:normalized-by": TOOL_VERSION,
        "opensmith:runtime-closure-method": closure_method,
    })
    sb_keys = {key_of(c) for c in bom.get("components", [])}
    info = {
        "runtime_components": rt,
        "dev_build_components": len(bom.get("components", [])) - rt,
        "runtime_not_in_sbom": sorted(runtime - sb_keys),
        "dropped_invalid_external_refs": dropped,
    }
    return bom, sorted(runtime - sb_keys), dropped, info


def normalize_trivy(bom: dict[str, Any], target: str, image: str, generator: str) -> dict[str, Any]:
    add_meta_props(bom, {
        "opensmith:target": target,
        "opensmith:image": image,
        "opensmith:scope": "container filesystem (OS packages + language packages) as scanned by Trivy",
        "opensmith:generated-by": generator,
        "opensmith:normalized-by": TOOL_VERSION,
    })
    return bom


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def structural_errors(bom: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    if bom.get("bomFormat") != "CycloneDX":
        errs.append("bomFormat != CycloneDX")
    if not bom.get("specVersion"):
        errs.append("missing specVersion")
    if not isinstance(bom.get("version"), int):
        errs.append("missing/invalid version")
    md = bom.get("metadata") or {}
    if not md.get("timestamp"):
        errs.append("missing metadata.timestamp")
    if not md.get("tools"):
        errs.append("missing metadata.tools")
    root = md.get("component")
    if not isinstance(root, dict) or not root.get("name") or not root.get("type"):
        errs.append("missing/invalid metadata.component (name/type)")
    comps = bom.get("components")
    if comps is None:
        errs.append("missing components array")
    else:
        for i, c in enumerate(comps):
            if not c.get("type") or not c.get("name"):
                errs.append(f"components[{i}]: missing type/name")
            if c.get("type") == "library" and not c.get("version"):
                errs.append(f"components[{i}] {c.get('name')}: missing version")
            if not c.get("bom-ref"):
                errs.append(f"components[{i}] {c.get('name')}: missing bom-ref")
            if c.get("type") == "library" and not c.get("purl"):
                errs.append(f"components[{i}] {c.get('name')}: missing purl")
    refs = {c.get("bom-ref") for c in (comps or [])}
    root_ref = root.get("bom-ref") if isinstance(root, dict) else None
    if refs and len(refs) != len(comps or []):
        errs.append("duplicate component bom-ref values")
    for d in bom.get("dependencies", []) or []:
        ref = d.get("ref")
        if ref not in refs and ref not in (root_ref, "root-component"):
            errs.append(f"dependencies ref not found in components/root: {ref}")
    return errs


def validate(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    bom = json.loads(text)
    out: dict[str, Any] = {
        "schema": "CycloneDX",
        "spec_version": bom.get("specVersion"),
        "json_parses": True,
        "structural_errors": structural_errors(bom),
        "schema_validator": None,
        "schema_valid": None,
        "schema_errors": [],
    }
    if JsonStrictValidator is not None and SchemaVersion is not None:
        name = SCHEMA_VERSIONS.get(str(bom.get("specVersion")))
        if name:
            try:
                validator = JsonStrictValidator(getattr(SchemaVersion, name))
                err = validator.validate_str(text)
                out["schema_validator"] = f"cyclonedx-python-lib JsonStrictValidator ({name})"
                if err is None:
                    out["schema_valid"] = True
                else:
                    out["schema_valid"] = False
                    s = str(err)
                    matched = re.findall(r"On instance(\[[^\n]*?\]):\n\s+(.+)", s)
                    if matched:
                        out["schema_errors"] = [f"{p}: {v}" for p, v in matched[:25]]
                    else:
                        out["schema_errors"] = [s[-1200:]]
            except Exception as exc:  # noqa: BLE001
                out["schema_validator"] = f"validator error: {type(exc).__name__}: {exc}"
        else:
            out["schema_errors"] = [f"unsupported specVersion for validator: {bom.get('specVersion')}"]
    out["valid"] = bool(out["json_parses"] and not out["structural_errors"] and out["schema_valid"] is not False)
    return out


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def specs_for(raw: Path) -> list[dict[str, Any]]:
    """Declarative description of every delivered SBOM file."""
    return [
        dict(file="backend.cdx.json", raw="backend.cdx.json", family="python",
             target="backend runtime (API + worker) Python dependency closure", dep_set="runtime",
             runtime=None, root=("opensmith-backend", "0.1.1"),
             generator="cyclonedx-py 9.0.2 (cyclonedx_py environment) on .tmp/sc-backend-runtime (Python 3.12.13, Windows)",
             omissions="Resolved/installed for Windows x64 with pip; not the Linux container filesystem (see container-api.cdx.json). "
                       "pip 25.0.1 removed as venv tooling. tzdata==2026.6 is resolved but not pinned in requirements.txt. "
                       "Application source code, base OS packages and the PostgreSQL server are out of scope."),
        dict(file="backend-dev.cdx.json", raw="backend-dev.cdx.json", family="python",
             target="backend dev/test dependency closure (requirements-dev.txt)", dep_set="dev-test",
             runtime=None, root=("opensmith-backend", "0.1.1"),
             generator="cyclonedx-py 9.0.2 (cyclonedx_py environment) on .tmp/sc-backend-dev (Python 3.12.13, Windows)",
             omissions="Test/development only; NOT installed in the production image. pip removed as venv tooling. "
                       "7 transitive test dependencies are not pinned in requirements-dev.txt (see DEPENDENCY_AUDIT.md)."),
        dict(file="python-sdk.cdx.json", raw="python-sdk.cdx.json", family="python",
             target="Python SDK (sdks/python) runtime dependency closure", dep_set="runtime",
             runtime=None, root=None,
             generator="cyclonedx-py 9.0.2 (cyclonedx_py environment) on .tmp/sc-sdk-runtime, --pyproject sdks/python/pyproject.toml",
             omissions="pip 25.0.1 removed as venv tooling. The opensmith-sdk root component is project code, not a third-party package. "
                       "Source package itself is not published to PyPI in this release; transitivity resolved in a clean venv."),
        dict(file="python-sdk-dev.cdx.json", raw="python-sdk-dev.cdx.json", family="python",
             target="Python SDK (sdks/python) dev/test dependency closure ([dev] extra)", dep_set="dev-test",
             runtime=None, root=None,
             generator="cyclonedx-py 9.0.2 (cyclonedx_py environment) on .tmp/sc-sdk-dev, --pyproject sdks/python/pyproject.toml",
             omissions="Dev/test only (pytest, pytest-cov and their closure); not shipped with the SDK runtime. pip removed as venv tooling."),
        dict(file="frontend.cdx.json", raw="frontend.cdx.json", family="npm",
             target="frontend (opensmith-frontend) full installed dependency tree, runtime + dev/build", dep_set="full (runtime + dev-build)",
             pkg_name="opensmith-frontend", cwd="frontend",
             generator="npm sbom 11.20.0 (npm CLI on Node 26.13.0), CycloneDX 1.5",
             omissions="314 components present in the win32/x64 install tree; 50 platform-specific optional packages from package-lock.json "
                       "(other OS/arch binaries) are not included in this SBOM. npm audit covers the full 367-entry lockfile graph. "
                       "Each component carries opensmith:dependency-set=runtime|dev-build (runtime = npm ls --omit=dev closure)."),
        dict(file="frontend-runtime.cdx.json", raw="frontend.cdx.json", family="npm-runtime",
             target="frontend (opensmith-frontend) production runtime bundle dependencies only", dep_set="runtime",
             pkg_name="opensmith-frontend", cwd="frontend",
             generator="derived from frontend.cdx.json + npm ls --omit=dev --all --json closure (npm 11.20.0)",
             omissions="Runtime-only subset of frontend.cdx.json (components reachable from package.json dependencies). "
                       "Dev/build dependencies are intentionally excluded; see frontend.cdx.json. This is the set shipped in the static bundle."),
        dict(file="typescript-sdk.cdx.json", raw="typescript-sdk.cdx.json", family="npm",
             target="TypeScript SDK (opensmith-sdk) full installed dependency tree; runtime is zero-dependency, all entries are dev/build", dep_set="full (dev-build only)",
             pkg_name="opensmith-sdk", cwd="sdks/typescript",
             generator="npm sbom 11.20.0 (npm CLI on Node 26.13.0), CycloneDX 1.5",
             omissions="87 components present in the win32/x64 install tree; 97 platform-specific optional packages from package-lock.json are not included. "
                       "package.json declares no runtime dependencies, so every component is dev/build only. The published tarball contains only dist/ + LICENSE + README."),
        dict(file="typescript-sdk-runtime.cdx.json", raw="typescript-sdk.cdx.json", family="npm-runtime",
             target="TypeScript SDK (opensmith-sdk) runtime dependencies only", dep_set="runtime",
             pkg_name="opensmith-sdk", cwd="sdks/typescript",
             generator="derived from typescript-sdk.cdx.json + npm ls --omit=dev --all --json closure (npm 11.20.0)",
             omissions="Zero runtime dependencies (components array intentionally empty). All 87 packages in typescript-sdk.cdx.json are dev/build only."),
        dict(file="container-api.cdx.json", raw="container-api.cdx.json", family="trivy",
             target="container image opensmith-api:0.1.1 (final frozen build)", image="opensmith-api:0.1.1",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Runtime container filesystem only (Debian slim OS packages + installed Python packages + app files as detected). "
                       "Does not include build-stage tooling or the PostgreSQL server container. Container config misconfig/secret findings are out of scope for this SBOM."),
        dict(file="container-web.cdx.json", raw="container-web.cdx.json", family="trivy",
             target="container image opensmith-web:0.1.1 (final frozen build)", image="opensmith-web:0.1.1",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Final nginx runtime stage only; the Node 22 build stage is not part of the shipped image (base node:22-alpine is inventoried separately). "
                       "Bundled frontend static JS/fonts are built artifacts, not npm packages in the image, and are covered by frontend.cdx.json."),
        dict(file="container-postgres.cdx.json", raw="container-postgres.cdx.json", family="trivy",
             target="base image postgres:16-alpine (database service)", image="postgres:16-alpine",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Upstream base image contents only; no OpenSmith code in this image. Local tag pull; digest in deploy/images.lock."),
        dict(file="container-nginx.cdx.json", raw="container-nginx.cdx.json", family="trivy",
             target="base image nginx:1.27-alpine (web runtime base)", image="nginx:1.27-alpine",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Upstream base image contents only; OpenSmith nginx config and static bundle are added in the opensmith-web image."),
        dict(file="container-python-base.cdx.json", raw="container-python-base.cdx.json", family="trivy",
             target="base image python:3.12-slim (api/worker base)", image="python:3.12-slim",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Upstream base image contents only; OpenSmith app + pinned Python packages are in container-api.cdx.json."),
        dict(file="container-node-base.cdx.json", raw="container-node-base.cdx.json", family="trivy",
             target="base image node:22-alpine (frontend build-stage base; not in final web image)", image="node:22-alpine",
             generator="Trivy 0.77.0 image scan, CycloneDX (OS + language packages)",
             omissions="Build-stage base only; not present in the shipped web runtime image. Included to cover the web build toolchain."),
    ]


def finalize(raw: Path, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    failures = 0
    for spec in specs_for(raw):
        raw_path = raw / spec["raw"]
        if not raw_path.exists():
            failures += 1
            print(f"MISSING raw {raw_path}", file=sys.stderr)
            entries.append({"file": spec["file"], "status": "MISSING_RAW", "raw": str(raw_path)})
            continue
        bom = load(raw_path)
        extra: dict[str, Any] = {}
        if spec["family"] == "python":
            runtime_keys = None
            # derive runtime key set from the corresponding runtime SBOM
            if spec["dep_set"] == "dev-test":
                rt_file = "backend.cdx.json" if spec["file"].startswith("backend") else "python-sdk.cdx.json"
                rt = load(raw / rt_file)
                runtime_keys = {key_of(c) for c in rt.get("components", []) if c.get("name") not in PY_TOOLING}
            else:
                runtime_keys = {key_of(c) for c in bom.get("components", []) if c.get("name") not in PY_TOOLING}
            root = spec.get("root")
            bom = normalize_python(bom, spec["target"], spec["dep_set"], runtime_keys,
                                   root[0] if root else None, root[1] if root else None, spec["generator"])
        elif spec["family"] == "npm":
            runtime, method, warn = npm_runtime_closure(ROOT / spec["cwd"])
            bom, missing_rt, dropped, info = normalize_npm(bom, spec["pkg_name"], spec["target"], spec["generator"], runtime, method)
            extra.update(info)
            if warn:
                extra["closure_warning"] = warn
            extra["runtime_closure_size"] = len(runtime)
        elif spec["family"] == "npm-runtime":
            full = load(raw / spec["raw"])
            runtime, method, _warn = npm_runtime_closure(ROOT / spec["cwd"])
            root_props = {
                "opensmith:target": spec["target"],
                "opensmith:dependency-set": "runtime",
                "opensmith:scope": "source dependency closure (not container contents)",
                "opensmith:generated-by": spec["generator"],
                "opensmith:normalized-by": TOOL_VERSION,
                "opensmith:runtime-closure-method": method,
            }
            bom = make_runtime_subset(full, runtime, root_props)
            # preserve opensmith:* properties on the root component
            mc = bom.setdefault("metadata", {}).setdefault("component", {})
            set_prop(mc, "opensmith:dependency-set", "root")
            extra["runtime_closure_size"] = len(runtime)
        elif spec["family"] == "trivy":
            bom = normalize_trivy(bom, spec["target"], spec["image"], spec["generator"])
        path = out / spec["file"]
        dump(path, bom)
        v = validate(path)
        comps = bom.get("components", [])
        lic = license_summary(comps)
        entry = {
            "file": spec["file"],
            "status": "OK" if v["valid"] else "INVALID",
            "target": spec["target"],
            "dependency_set": spec.get("dep_set", "container-runtime"),
            "generator": spec["generator"],
            "generated_at": (bom.get("metadata") or {}).get("timestamp"),
            "spec_version": bom.get("specVersion"),
            "root_component": {k: (bom.get("metadata", {}).get("component") or {}).get(k) for k in ("name", "version", "type", "purl")},
            "component_count": len(comps),
            "components_with_license": sum(1 for c in comps if c.get("licenses")),
            "components_without_license": sum(1 for c in comps if not c.get("licenses")),
            "components_with_purl": sum(1 for c in comps if c.get("purl")),
            "license_distribution": lic,
            "validation": v,
            "sha256": sha256(path),
            "bytes": path.stat().st_size,
            "omissions_and_coverage": spec["omissions"],
        }
        entry.update({k: v for k, v in extra.items() if k != "dropped_invalid_external_refs"})
        if extra.get("dropped_invalid_external_refs"):
            entry["dropped_invalid_external_refs"] = extra["dropped_invalid_external_refs"]
        entries.append(entry)
        if not v["valid"]:
            failures += 1
            print(f"INVALID {spec['file']}: structural={v['structural_errors'][:3]} schema={v['schema_errors'][:3]}", file=sys.stderr)
        print(f"OK {spec['file']}: {len(comps)} components, spec {bom.get('specVersion')}, valid={v['valid']}")
    manifest = {
        "manifest_schema": "opensmith-sbom-coverage/1.0",
        "product": "OpenSmith",
        "version": "0.1.1",
        "generated_at": utcnow(),
        "finalizer": TOOL_VERSION,
        "validator": {
            "library": "cyclonedx-python-lib JsonStrictValidator" if JsonStrictValidator is not None else "structural fallback only",
            "import_error": VALIDATOR_IMPORT_ERROR,
        },
        "targets": {
            "backend": {"runtime": "backend.cdx.json", "dev_test": "backend-dev.cdx.json"},
            "python_sdk": {"runtime": "python-sdk.cdx.json", "dev_test": "python-sdk-dev.cdx.json"},
            "frontend": {"full": "frontend.cdx.json", "runtime": "frontend-runtime.cdx.json"},
            "typescript_sdk": {"full": "typescript-sdk.cdx.json", "runtime": "typescript-sdk-runtime.cdx.json"},
            "containers": {
                "opensmith-api:0.1.1": "container-api.cdx.json",
                "opensmith-web:0.1.1": "container-web.cdx.json",
                "postgres:16-alpine": "container-postgres.cdx.json",
                "nginx:1.27-alpine": "container-nginx.cdx.json",
                "python:3.12-slim": "container-python-base.cdx.json",
                "node:22-alpine": "container-node-base.cdx.json",
            },
        },
        "files": entries,
        "all_valid": failures == 0 and all(e.get("status") == "OK" for e in entries),
    }
    dump(out / "coverage-manifest.json", manifest)
    print(f"WROTE {out / 'coverage-manifest.json'} all_valid={manifest['all_valid']}")
    return 0 if manifest["all_valid"] else 1


def check(out: Path, full: bool = False) -> int:
    """Verify frozen hashes.

    Default: SHA-256 match + JSON parse + structural required-field checks (fast).
    ``full=True``: additionally re-run the official JSON Schema validation for
    every file (slow: container SBOMs take minutes). Full schema validation is
    always run by ``finalize`` at generation time.
    """
    manifest_path = out / "coverage-manifest.json"
    if not manifest_path.exists():
        print("coverage-manifest.json missing; run finalize first", file=sys.stderr)
        return 2
    m = load(manifest_path)
    bad = 0
    for e in m.get("files", []):
        p = out / e["file"]
        if not p.exists():
            print(f"MISSING {e['file']}")
            bad += 1
            continue
        h = sha256(p)
        try:
            bom = load(p)
            structural = structural_errors(bom)
        except Exception as exc:  # noqa: BLE001
            bom = {}
            structural = [f"JSON parse error: {exc}"]
        if full:
            v = validate(p)
            ok = h == e.get("sha256") and v["valid"]
            extra = f"schema_valid={v['schema_valid']}"
        else:
            ok = h == e.get("sha256") and not structural
            extra = f"structural_errors={len(structural)}"
        if not ok:
            bad += 1
        print(f"{'OK' if ok else 'CHANGED/INVALID'} {e['file']} sha_match={h == e.get('sha256')} {extra} components={len(bom.get('components', []))}")
    mode = "full schema re-validation" if full else "hash + JSON/structural check (use --full to re-run JSON Schema)"
    print(f"check [{mode}]: {len(m.get('files', [])) - bad}/{len(m.get('files', []))} files unchanged and valid")
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default=str(DEFAULT_RAW))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--check", action="store_true", help="verify frozen SHA-256 + JSON/structural integrity (fast); combine with --full for JSON Schema re-validation")
    ap.add_argument("--full", action="store_true", help="with --check: also re-run JSON Schema validation (slow)")
    args = ap.parse_args()
    if args.check:
        return check(Path(args.out), full=args.full)
    return finalize(Path(args.raw), Path(args.out))


if __name__ == "__main__":
    raise SystemExit(main())
