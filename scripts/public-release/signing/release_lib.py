#!/usr/bin/env python3
"""Shared helpers for the OpenSmith v0.1.1 public-release signing workflow.

This module is pure standard library (no third-party imports) so the release
gate can run on a bare Python 3.10+ install.  It is used by:

  scripts/public-release/signing/build_release_manifest.py
  scripts/public-release/signing/sign_release.py
  scripts/public-release/signing/validate_sboms.py
  scripts/public-release/signing/verify_release.py
  tests/public-release/signing/run_negative_tests.py

Design notes
------------
* The signed object is a *deterministic* JSON release manifest.  It contains no
  wall-clock timestamp, no random id and no absolute path; building it twice
  from the same inputs yields byte-identical output.
* "source" = the image build inputs only (backend/**, frontend/**,
  docker-compose.yml, deploy/postgres/**, deploy/base-patches/**, .env.example).
  Docs / root reports / scripts / tests / .github are deliberately excluded so
  that later documentation edits do not invalidate the signed build-input hash.
* "evidence" = the frozen v0.1.1 evidence directory reports/v0.1.1/** plus an
  explicit digest of reports/v0.1.1/EVIDENCE_MANIFEST.sha256.  That manifest in
  turn lists 1014 SHA-256 entries covering the safe v0.1.1 evidence artifacts.
  reports/public-release-hardening/** and root reports are out of scope.
* Signing is Sigstore cosign `sign-blob` with a local ECDSA P-256 key and an
  *offline* signing config (no Rekor entry, no RFC3161 timestamp, no OIDC).
  Verification uses `cosign verify-blob --key <pub> --bundle <bundle>
  --rekor-threshold=0 <manifest>`.
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

PRODUCT = "OpenSmith"
RELEASE = "0.1.1"
RELEASE_DATE = "2026-12-24"
RELEASE_CHANNEL = "public-release-hardening"
MANIFEST_SCHEMA = "opensmith-release-manifest/1"
IMAGE_DESCRIPTOR_SCHEMA = "opensmith-image-descriptor/1"
SIGNATURE_SCHEMA = "opensmith-signature-record/1"

RELEASE_IMAGES = [
    {
        "role": "api",
        "tag": "opensmith-api:0.1.1-public",
        "tar_name": "opensmith-api-0.1.1-public.tar",
        "sbom_name": "container-api.cdx.json",
        "description": "OpenSmith API + Worker (same image; compose starts api and worker from this tag)",
    },
    {
        "role": "web",
        "tag": "opensmith-web:0.1.1-public",
        "tar_name": "opensmith-web-0.1.1-public.tar",
        "sbom_name": "container-web.cdx.json",
        "description": "OpenSmith Web Console (static SPA + nginx /api reverse proxy)",
    },
    {
        "role": "postgres",
        "tag": "opensmith-postgres:0.1.1-public",
        "tar_name": "opensmith-postgres-0.1.1-public.tar",
        "sbom_name": "container-postgres.cdx.json",
        "description": "OpenSmith PostgreSQL runtime image (postgres:16-alpine base + patched busybox + gosu shim)",
    },
]

DEFAULT_PUBLIC_KEY = "deploy/release-keys/opensmith-release-v0.1.1.pub.pem"
DEFAULT_SIGNING_CONFIG = "deploy/release-keys/signing-config-no-tlog.json"
ARTIFACT_REL = "artifacts/public-release-hardening/signing"

# ---------------------------------------------------------------------------
# Deterministic tree hashing
# ---------------------------------------------------------------------------
SOURCE_SCOPE = {
    "description": (
        "Image build inputs only: backend/**, frontend/** (including apks/, LICENSE, "
        "THIRD_PARTY_LICENSES.md), deploy/api-flat/** (final flattened API image), "
        "deploy/postgres/**, deploy/base-patches/**, docker-compose.yml, .env.example. "
        "Excludes node_modules, dist, .venv/venv, caches, logs and .env; docs, README, "
        "root reports, scripts, tests, .github, .git, artifacts and .tmp are out of "
        "scope so post-signing documentation or hardening-output edits do not "
        "invalidate the signed image build input hash."
    ),
    "include": [
        "backend",
        "frontend",
        "deploy/api-flat",
        "deploy/postgres",
        "deploy/base-patches",
        "docker-compose.yml",
        ".env.example",
    ],
    "exclude": [
        "**/node_modules/**",
        "**/dist/**",
        "**/__pycache__/**",
        "**/*.pyc",
        "**/*.pyo",
        "**/.pytest_cache/**",
        "**/.vite/**",
        "**/coverage/**",
        "**/.venv/**",
        "**/venv/**",
        "**/.ruff_cache/**",
        "**/.mypy_cache/**",
        "**/*.egg-info/**",
        "**/htmlcov/**",
        "**/playwright-report/**",
        "**/test-results/**",
        "**/*.tgz",
        ".env",
        "**/.env",
        "**/.env.*",
        "**/*.log",
        "**/.DS_Store",
        "**/Thumbs.db",
    ],
    "format": (
        "sha256 over UTF-8 lines '<file_sha256>  <repo-relative-posix-path>\\n' "
        "sorted by path; file_count + tree_sha256 recorded"
    ),
}

EVIDENCE_SCOPE = {
    "description": (
        "Frozen v0.1.1 evidence tree reports/v0.1.1/** (all files, no exclusions) "
        "plus an explicit digest of reports/v0.1.1/EVIDENCE_MANIFEST.sha256. That "
        "manifest lists 1014 SHA-256 entries for safe v0.1.1 evidence artifacts; "
        "artifacts/v0.1.1/** is therefore bound transitively through it and is not "
        "hashed directly (some QA runtime directories contain transient credentials). "
        "reports/public-release-hardening/** and root reports are out of scope."
    ),
    "include": ["reports/v0.1.1"],
    "exclude": [],
    "extra_files": ["reports/v0.1.1/EVIDENCE_MANIFEST.sha256"],
    "format": (
        "sha256 over UTF-8 lines '<file_sha256>  <repo-relative-posix-path>\\n' "
        "sorted by path; file_count + tree_sha256 recorded"
    ),
}

IMAGE_DESCRIPTOR_SCOPE = {
    "description": "Per-image detached descriptor; content equals the manifest images[role] entry wrapped with schema/product/release/role.",
    "note": "Detached cosign sign-blob bundle only. NOT an OCI registry-attached signature and NOT transparency-logged.",
}

# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def canonical_json_bytes(obj) -> bytes:
    """Deterministic pretty JSON: sorted keys, 2-space indent, UTF-8, trailing LF."""
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def compact_json_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def repo_rel(path: Path, root: Path) -> str:
    """Return a repo-relative POSIX path; raise if the path is outside the repo."""
    p = Path(path).resolve()
    r = Path(root).resolve()
    try:
        return p.relative_to(r).as_posix()
    except ValueError as exc:  # pragma: no cover - defensive
        raise ValueError(f"path {p} is outside repo root {r}") from exc


# ---------------------------------------------------------------------------
# Tree hashing
# ---------------------------------------------------------------------------

def _is_excluded(rel: str, patterns) -> bool:
    for pat in patterns:
        if fnmatch.fnmatchcase(rel, pat):
            return True
        # fnmatch's '*' crosses '/', so '**/x/**' already matches 'x/...' only
        # if there is a leading segment; make the common '**/name/**' also match
        # a top-level 'name/...' by stripping the leading '**/'.
        if pat.startswith("**/") and fnmatch.fnmatchcase(rel, pat[3:]):
            return True
    return False


def collect_scope_files(root: Path, scope: dict):
    """Return sorted [(repo-relative posix path, Path)] for a scope definition."""
    root = Path(root)
    found = {}
    for entry in scope["include"]:
        p = root / entry
        if p.is_file():
            # Explicitly listed files are always included (e.g. root .env.example,
            # which the broad '**/.env.*' exclusion would otherwise catch).
            rel = repo_rel(p, root)
            found[rel] = p
        elif p.is_dir():
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames.sort()
                filenames.sort()
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    rel = fp.relative_to(root).as_posix()
                    if _is_excluded(rel, scope.get("exclude", [])):
                        continue
                    if fp.is_file():
                        found[rel] = fp
        else:
            raise FileNotFoundError(f"scope include path not found: {entry}")
    for extra in scope.get("extra_files", []):
        p = root / extra
        if not p.is_file():
            raise FileNotFoundError(f"scope extra file not found: {extra}")
        found[extra] = p
    return sorted(found.items())


def tree_hash(root: Path, scope: dict):
    """Compute the deterministic tree hash.  Returns (summary, rows)."""
    root = Path(root)
    items = collect_scope_files(root, scope)
    rows = []
    lines = []
    total = 0
    for rel, fp in items:
        digest = sha256_file(fp)
        size = fp.stat().st_size
        total += size
        rows.append((digest, rel, size))
        lines.append(f"{digest}  {rel}\n")
    blob = "".join(lines).encode("utf-8")
    summary = {
        "file_count": len(items),
        "tree_sha256": sha256_bytes(blob),
        "bytes_hashed": total,
    }
    return summary, rows


def verify_tree_hash(root: Path, scope: dict, expected_count: int, expected_sha: str):
    summary, _ = tree_hash(root, scope)
    problems = []
    if summary["file_count"] != expected_count:
        problems.append(
            f"file_count {summary['file_count']} != signed {expected_count}"
        )
    if summary["tree_sha256"] != expected_sha:
        problems.append(
            f"tree_sha256 {summary['tree_sha256']} != signed {expected_sha}"
        )
    return summary, problems


# ---------------------------------------------------------------------------
# Docker save tar inspection
# ---------------------------------------------------------------------------

def inspect_tar(path: Path, expected_tag: str | None = None) -> dict:
    """Inspect a `docker save` archive and return binding metadata.

    Docker Desktop with the containerd image store writes an OCI layout plus
    `manifest.json` and `index.json`:

      * `manifest.json`      -> [{"Config": "blobs/sha256/<config>", "RepoTags": [...], "Layers": [...]}]
      * `blobs/sha256/<cfg>` -> OCI image config; its sha256 is the OCI config digest
      * `index.json`         -> manifests[0].digest = Docker image ID (containerd store)

    The OCI config digest is what Trivy reports as `aquasecurity:trivy:ImageID`
    in its CycloneDX metadata, so that is the value the SBOM is bound to.
    """
    path = Path(path)
    out = {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }
    with tarfile.open(path, "r:*") as tf:
        names = set(tf.getnames())
        if "manifest.json" not in names:
            raise ValueError(f"{path}: missing manifest.json (not a docker save tar)")
        manifest_bytes = tf.extractfile("manifest.json").read()
        mj = json.loads(manifest_bytes)
        if not isinstance(mj, list) or not mj:
            raise ValueError(f"{path}: manifest.json is not a non-empty list")
        entry = mj[0]
        config_path = entry.get("Config")
        if not config_path or config_path not in names:
            raise ValueError(f"{path}: manifest.json Config {config_path!r} missing from tar")
        config_bytes = tf.extractfile(config_path).read()
        config = json.loads(config_bytes)
        oci_config_digest = "sha256:" + sha256_bytes(config_bytes)
        config_name_matches = config_path.rsplit("/", 1)[-1] == oci_config_digest.split(":", 1)[1]
        index = None
        if "index.json" in names:
            index = json.loads(tf.extractfile("index.json").read())
        image_id = None
        if index and index.get("manifests"):
            image_id = index["manifests"][0].get("digest")
        if image_id is None:
            # fall back to the Docker image ID recorded in manifest.json
            image_id = "sha256:" + sha256_bytes(manifest_bytes) if entry.get("Config") else None
        repo_tags = entry.get("RepoTags") or []
        computed_tag = None
        if expected_tag:
            if expected_tag not in repo_tags:
                raise ValueError(f"{path}: RepoTags {repo_tags} do not include expected tag {expected_tag}")
            computed_tag = expected_tag
        elif repo_tags:
            computed_tag = repo_tags[0]
        out.update(
            {
                "repo_tags": repo_tags,
                "tag": computed_tag,
                "docker_image_id": image_id,
                "oci_config_digest": oci_config_digest,
                "oci_config_path": config_path,
                "oci_config_path_matches_digest": bool(config_name_matches),
                "oci_config_created": config.get("created"),
                "platform": f"{config.get('os')}/{config.get('architecture')}",
                "layer_count": len(entry.get("Layers") or []),
                "docker_save_manifest_sha256": sha256_bytes(manifest_bytes),
                "oci_index_manifest_digest": image_id,
            }
        )
    return out


# ---------------------------------------------------------------------------
# CycloneDX helpers
# ---------------------------------------------------------------------------

_TRIVY_PROPS = (
    "aquasecurity:trivy:ImageID",
    "aquasecurity:trivy:RepoTag",
    "aquasecurity:trivy:Reference",
    "aquasecurity:trivy:SchemaVersion",
)


def inspect_cdx(path: Path) -> dict:
    """Inspect a CycloneDX JSON document (expected: Trivy container SBOM)."""
    path = Path(path)
    raw = path.read_bytes()
    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"{path}: not valid UTF-8 JSON: {exc}") from exc
    if doc.get("bomFormat") != "CycloneDX":
        raise ValueError(f"{path}: bomFormat is {doc.get('bomFormat')!r}, not CycloneDX")
    md = doc.get("metadata") or {}
    comp = md.get("component") or {}
    props = {}
    for pr in comp.get("properties") or []:
        name = pr.get("name")
        if name in _TRIVY_PROPS:
            props[name] = pr.get("value")
    tools = md.get("tools") or {}
    tool_name = tool_version = None
    if isinstance(tools, dict) and tools.get("components"):
        t0 = tools["components"][0]
        tool_name, tool_version = t0.get("name"), t0.get("version")
    elif isinstance(tools, list) and tools:
        t0 = tools[0]
        tool_name, tool_version = t0.get("name"), t0.get("version")
    components = doc.get("components") or []
    return {
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "format": doc.get("bomFormat"),
        "spec_version": doc.get("specVersion"),
        "serial_number": doc.get("serialNumber"),
        "bom_version": doc.get("version"),
        "metadata_timestamp": md.get("timestamp"),
        "component_count": len(components),
        "dependency_count": len(doc.get("dependencies") or []),
        "root_component_name": comp.get("name"),
        "root_component_type": comp.get("type"),
        "trivy_image_id": props.get("aquasecurity:trivy:ImageID"),
        "trivy_repo_tag": props.get("aquasecurity:trivy:RepoTag"),
        "trivy_reference": props.get("aquasecurity:trivy:Reference"),
        "trivy_schema_version": props.get("aquasecurity:trivy:SchemaVersion"),
        "tool": tool_name,
        "tool_version": tool_version,
        "canonical_sha256": cdx_canonical_sha256(doc),
    }


def _cdx_identity(c: dict) -> str:
    return "|".join(
        [
            str(c.get("type") or ""),
            str(c.get("purl") or ""),
            str(c.get("name") or ""),
            str(c.get("version") or ""),
        ]
    )


def _canonicalize_cdx_doc(doc: dict) -> dict:
    """Canonical CycloneDX view for reproducibility comparison.

    Raw CycloneDX documents embed volatile values and generate random IDs on
    every run: `serialNumber` (UUID), `metadata.timestamp`, component
    `bom-ref` UUIDs, and the `dependencies` graph that references those random
    bom-refs.  Trivy also does not guarantee stable component ordering.

    Normalization:
      * drop serialNumber + metadata.timestamp;
      * sort properties / externalReferences; sort components by identity
        (type, purl, name, version);
      * drop each component's random `bom-ref` and the root's random `bom-ref`;
      * rewrite `dependencies` refs/dependsOn from random bom-refs to stable
        component identities (root -> "root:<root component name>") and sort.
    Everything else (PURLs, versions, licenses, hashes, layer DiffIDs, tool
    metadata, root properties) is kept, so the canonical hash proves the
    component set AND metadata are identical between generations.
    """
    d = json.loads(json.dumps(doc))  # deep copy
    d.pop("serialNumber", None)
    md = d.get("metadata") or {}
    md.pop("timestamp", None)
    comp = md.get("component") or {}
    ref_to_identity = {}
    root_ref = comp.get("bom-ref")
    if root_ref:
        ref_to_identity[root_ref] = "root:" + str(comp.get("name") or "")
    comps_in = d.get("components") or []
    for c in comps_in:
        ref = c.get("bom-ref")
        if ref:
            ref_to_identity[ref] = _cdx_identity(c)
    comp.pop("bom-ref", None)
    if isinstance(comp.get("properties"), list):
        comp["properties"] = sorted(
            comp["properties"], key=lambda p: (str(p.get("name")), str(p.get("value")))
        )
    comps = comps_in
    for c in comps:
        c.pop("bom-ref", None)
        if isinstance(c.get("properties"), list):
            c["properties"] = sorted(
                c["properties"], key=lambda p: (str(p.get("name")), str(p.get("value")))
            )
        if isinstance(c.get("externalReferences"), list):
            c["externalReferences"] = sorted(
                c["externalReferences"], key=lambda r: (str(r.get("type")), str(r.get("url")))
            )
    comps.sort(key=_cdx_identity)
    d["components"] = comps
    deps = d.get("dependencies") or []
    deps_norm = []
    for dep in deps:
        if not isinstance(dep, dict):
            continue
        ref = ref_to_identity.get(dep.get("ref"), str(dep.get("ref")))
        depends = dep.get("dependsOn") or []
        deps_norm.append(
            {
                "ref": ref,
                "dependsOn": sorted(ref_to_identity.get(x, str(x)) for x in depends),
            }
        )
    deps_norm.sort(key=lambda x: (str(x.get("ref")), x.get("dependsOn") or []))
    d["dependencies"] = deps_norm
    return d


def cdx_canonical_sha256(doc: dict) -> str:
    return sha256_bytes(compact_json_bytes(_canonicalize_cdx_doc(doc)))


def cdx_component_keys(doc: dict) -> list:
    """Stable identity keys for the component set (for set equality checks)."""
    keys = []
    for c in doc.get("components") or []:
        keys.append(
            "|".join(
                [
                    str(c.get("type") or ""),
                    str(c.get("purl") or ""),
                    str(c.get("name") or ""),
                    str(c.get("version") or ""),
                ]
            )
        )
    return sorted(keys)


# ---------------------------------------------------------------------------
# Public key metadata
# ---------------------------------------------------------------------------

def inspect_public_key(path: Path) -> dict:
    """Return SHA-256 fingerprints for a PEM public key (no private material)."""
    pem_bytes = Path(path).read_bytes()
    text = pem_bytes.decode("ascii")
    if "BEGIN PUBLIC KEY" not in text:
        raise ValueError(f"{path}: not a PEM public key")
    b64 = "".join(
        line.strip() for line in text.splitlines() if line.strip() and not line.startswith("-----")
    )
    der = base64.b64decode(b64)
    spki = sha256_bytes(der)
    fp = ":".join(spki[i : i + 2] for i in range(0, len(spki), 2)).upper()
    return {
        "pem_path": str(path),
        "public_key_pem_sha256": sha256_bytes(pem_bytes),
        "public_key_spki_sha256": spki,
        "public_key_fingerprint": "SHA256:" + fp,
        "public_key_pem": text.strip() + "\n",
    }


# ---------------------------------------------------------------------------
# Cosign invocation
# ---------------------------------------------------------------------------

def default_cosign_cmd(root: Path):
    """Return the cosign argv prefix for this host.

    Order: $OPENSMITH_COSIGN_CMD (shell-like string) -> `cosign` on PATH ->
    Linux ELF `.tmp/public-release-tools/cosign` invoked through WSL on Windows.
    """
    env_cmd = os.environ.get("OPENSMITH_COSIGN_CMD") or os.environ.get("COSIGN_CMD")
    if env_cmd:
        return shlex.split(env_cmd)
    on_path = shutil.which("cosign")
    if on_path:
        return [on_path]
    local = Path(root) / ".tmp/public-release-tools/cosign"
    if local.is_file():
        if os.name == "nt":
            wsl = shutil.which("wsl.exe") or shutil.which("wsl")
            if not wsl:
                raise RuntimeError("cosign is a Linux binary and WSL is not available")
            win = str(local.resolve())
            drive = win[0].lower()
            rest = win[2:].replace("\\", "/")
            distro = os.environ.get("OPENSMITH_WSL_DISTRO", "Ubuntu-20.04")
            return [wsl, "-d", distro, "-e", f"/mnt/{drive}{rest}"]
        return [str(local)]
    raise RuntimeError(
        "cosign not found: install it in .tmp/public-release-tools/cosign or set "
        "OPENSMITH_COSIGN_CMD (e.g. 'cosign' on PATH)"
    )


def _is_wsl_cmd(cmd) -> bool:
    return bool(cmd) and "wsl" in Path(cmd[0]).name.lower()


def cosign_arg_path(path: Path, root: Path, cmd) -> str:
    """Convert a path to something the cosign process can open.

    * Linux/native cosign: absolute path.
    * WSL cosign: a path relative to the repo root (WSL inherits cwd) or a
      /mnt/<drive>/... translation for paths outside the repo.
    """
    path = Path(path).resolve()
    root = Path(root).resolve()
    if _is_wsl_cmd(cmd):
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            s = str(path)
            return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    return str(path)


def run_cosign(args, root: Path, cmd=None, timeout: int = 180, env=None, passphrase_file=None, passphrase_env="COSIGN_PASSWORD"):
    """Run cosign; returns dict(ok, returncode, stdout, stderr, cmd_display).

    For WSL + passphrase_file the passphrase is read *inside* WSL via
    `COSIGN_PASSWORD="$(cat <file>)"`, so it never appears on a command line or
    in logs.  For native cosign it is passed through the child environment only.
    """
    root = Path(root).resolve()
    cmd = list(cmd) if cmd is not None else default_cosign_cmd(root)
    display = " ".join(cmd + [str(a) for a in args])
    if _is_wsl_cmd(cmd):
        # cmd = [wsl, "-d", <distro>, "-e", /mnt/.../cosign]
        sh_cmd = "exec " + " ".join(shlex.quote(str(x)) for x in cmd[4:])
        full_args = " ".join(shlex.quote(str(a)) for a in args)
        if passphrase_file is not None:
            pf = cosign_arg_path(Path(passphrase_file), root, cmd)
            # cwd is the repo root (WSL inherits the translated working directory)
            script = f'COSIGN_PASSWORD="$(cat {shlex.quote(pf)})" {sh_cmd} {full_args}'
        else:
            script = f"{sh_cmd} {full_args}"
        proc = subprocess.run(
            [cmd[0], "-d", cmd[2], "-e", "sh", "-c", script],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    else:
        cenv = dict(os.environ)
        if env:
            cenv.update(env)
        if passphrase_file is not None:
            cenv.setdefault(passphrase_env, Path(passphrase_file).read_text(encoding="utf-8").strip())
        proc = subprocess.run(
            cmd + [str(a) for a in args],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=cenv,
        )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "cmd_display": display,
    }


def parse_cosign_version(stdout: str) -> dict:
    out = {}
    for line in stdout.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            k = k.strip()
            if k in ("GitVersion", "GitCommit", "GitTreeState", "BuildDate", "GoVersion", "Platform"):
                out[k] = v.strip()
    return out


def cosign_version(root: Path, cmd=None) -> dict:
    res = run_cosign(["version"], root, cmd=cmd, timeout=60)
    parsed = parse_cosign_version(res["stdout"] + "\n" + res["stderr"])
    parsed["raw"] = (res["stdout"] or "").strip()
    parsed["ok"] = res["ok"]
    return parsed


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

def load_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_json_bytes(obj))


def write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def docker_cmd(args, timeout: int = 120):
    exe = shutil.which("docker")
    if not exe:
        return None
    proc = subprocess.run(
        [exe] + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )
    return proc


def docker_inspect_image(ref: str):
    """Best-effort `docker image inspect`; returns None when docker/ref unavailable."""
    proc = docker_cmd(["image", "inspect", ref], timeout=60)
    if proc is None or proc.returncode != 0:
        return None
    try:
        arr = json.loads(proc.stdout)
        if not arr:
            return None
        d = arr[0]
        return {
            "id": d.get("Id"),
            "repo_digests": d.get("RepoDigests") or [],
            "repo_tags": d.get("RepoTags") or [],
            "created": d.get("Created"),
            "architecture": d.get("Architecture"),
            "os": d.get("Os"),
        }
    except Exception:
        return None


def discover_base_images(root: Path):
    """Parse FROM lines of the release Dockerfiles into base image records."""
    root = Path(root)
    specs = [
        ("backend/Dockerfile", "api"),
        ("frontend/Dockerfile", "web"),
        ("deploy/postgres/Dockerfile", "postgres"),
    ]
    found = {}
    order = []
    for rel, image_role in specs:
        p = root / rel
        if not p.is_file():
            continue
        stage = None
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
            if not m:
                continue
            ref = m.group(1)
            stage = (m.group(2) or "default").lower()
            if ref.lower() == "scratch":
                continue
            slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", ref.split("@")[0].replace("public.ecr.aws/docker/library/", "")).strip("-")
            if slug not in found:
                found[slug] = {"slug": slug, "ref": ref, "roles": [], "dockerfiles": [], "stages": []}
                order.append(slug)
            found[slug]["roles"].append(image_role)
            if rel not in found[slug]["dockerfiles"]:
                found[slug]["dockerfiles"].append(rel)
            found[slug]["stages"].append(f"{image_role}:{stage}")
    return [found[s] for s in order]
