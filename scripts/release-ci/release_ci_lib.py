#!/usr/bin/env python3
"""Shared helpers for the OpenSmith v0.1.1 public-release CI gates.

Task: OPENS-2026-013 (B-10).  These scripts align GitHub Actions with the
FINAL frozen public-release images (``*-public``) and the signed release
manifest under ``artifacts/public-release-hardening/signing/``.  They never
build, retag, push or publish anything by themselves; see ``build_final_images.py``
for the only script that invokes ``docker build`` (and its frozen-image guard).

All scripts are fail-closed: a missing precondition, unreadable file, missing
Docker daemon or missing tool exits non-zero with a distinct diagnostic instead
of silently skipping a gate.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SIGNING_DIR = ROOT / "scripts" / "public-release" / "signing"
if str(SIGNING_DIR) not in sys.path:
    sys.path.insert(0, str(SIGNING_DIR))
import release_lib as rl  # noqa: E402  (read-only reuse of the signed-release parser)

# --- frozen release identity -------------------------------------------------
EXPECTED_RELEASE = "0.1.1"
EXPECTED_PRODUCT = "OpenSmith"
EXPECTED_LOCK_SCHEMA = "opensmith-public-release-images-lock/1"
EXPECTED_TAGS: dict[str, str] = {
    "api": "opensmith-api:0.1.1-public",
    "web": "opensmith-web:0.1.1-public",
    "postgres": "opensmith-postgres:0.1.1-public",
}
TAG_ROLE: dict[str, str] = {tag: role for role, tag in EXPECTED_TAGS.items()}
EXPECTED_BUILD_INPUTS: tuple[str, ...] = (
    "docker-compose.yml",
    "backend/Dockerfile",
    "deploy/api-flat/Dockerfile",
    "deploy/postgres/Dockerfile",
    "frontend/Dockerfile",
)
# Out-of-band release public-key pin (SHA-256 of the PEM bytes).  This is the
# same value hard-coded in scripts/public-release/signing/verify-release.sh
# (OPENSMITH_EXPECTED_KEY_SHA256 default); keep both in sync on key rotation.
EXPECTED_KEY_PEM_SHA256 = "bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2"
EXPECTED_KEY_FINGERPRINT = (
    "SHA256:86:35:DD:BC:77:88:B6:E1:0B:06:9D:2F:C4:D2:39:2C:84:6D:F5:44:"
    "A5:17:A1:38:B9:D7:AC:CA:E8:09:BA:FA"
)
EXPECTED_EVIDENCE_SUBPATHS = {
    "manifest": "release/release-manifest.json",
    "manifest_sha256": "release/release-manifest.json.sha256",
    "manifest_sig": "release/release-manifest.json.sig",
    "manifest_bundle": "release/release-manifest.json.sigstore.json",
    "release_public_key": "release/release-public-key.pem",
}
TAR_SUBPATH = "images/{tag}.tar"  # ':' in the tag maps to '-' in the frozen tar filename
SBOM_SUBPATH = "sbom/final/container-{role}.cdx.json"

# --- distinct fail-closed exit codes (documented in the audit report) --------
EXIT = {
    "OK": 0,
    "EVIDENCE_MISSING": 3,
    "BUILD_FAILED": 21,
    "FROZEN_IMAGE_GUARD": 22,
    "BUILD_INPUT_DRIFT": 31,
    "BASE_DRIFT": 32,
    "LOCK_CONSISTENCY_FAIL": 41,
    "DIGEST_DRIFT": 42,
    "DOCKER_UNAVAILABLE": 44,
    "DOCKER_BINDING_FAIL": 45,
    "VULN_GATE_FAIL": 51,
    "TRIVY_BINDING_FAIL": 52,
    "TRIVY_EXEC_FAIL": 53,
    "SBOM_BINDING_FAIL": 61,
    "SBOM_GEN_FAIL": 62,
    "EVIDENCE_CONSISTENCY_FAIL": 71,
}

SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def rel(path: Path, root: Path = ROOT) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# Lock
# ---------------------------------------------------------------------------
def load_lock(path: Path) -> dict:
    """Parse deploy/images.public-release.lock (YAML).  Requires PyYAML."""
    import yaml  # pinned in scripts/release-ci/requirements.txt

    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def validate_lock(lock: dict, lock_path: Path | None = None, expected_lock_sha256: str | None = None) -> list[str]:
    """Validate the frozen public-release lock shape and values.  Returns errors."""
    errors: list[str] = []
    if not isinstance(lock, dict):
        return ["lock is not a mapping"]
    if lock.get("lock_schema") != EXPECTED_LOCK_SCHEMA:
        errors.append(f"lock_schema={lock.get('lock_schema')!r} expected {EXPECTED_LOCK_SCHEMA!r}")
    if lock.get("product") != EXPECTED_PRODUCT:
        errors.append(f"product={lock.get('product')!r} expected {EXPECTED_PRODUCT!r}")
    if str(lock.get("release")) != EXPECTED_RELEASE:
        errors.append(f"release={lock.get('release')!r} expected {EXPECTED_RELEASE!r}")
    if lock.get("freeze_status") != "FINAL":
        errors.append(f"freeze_status={lock.get('freeze_status')!r} expected 'FINAL'")
    if lock.get("registry_publication") != "none":
        errors.append(f"registry_publication={lock.get('registry_publication')!r} expected 'none'")
    images = lock.get("release_images")
    if not isinstance(images, dict):
        errors.append("release_images missing/not a mapping")
        images = {}
    if set(images) != set(EXPECTED_TAGS.values()):
        errors.append(
            f"release_images tags {sorted(images)} != frozen final tags {sorted(EXPECTED_TAGS.values())}; "
            "old/non-public tags (opensmith-api:0.1.1, opensmith-web:0.1.1, ...) are not release objects"
        )
    for role, tag in EXPECTED_TAGS.items():
        rec = images.get(tag)
        if not isinstance(rec, dict):
            continue
        if not SHA256_RE.match(str(rec.get("docker_image_id", ""))):
            errors.append(f"{tag}: docker_image_id is not sha256:<64 hex>")
        if not HEX64_RE.match(str(rec.get("tar_sha256", ""))):
            errors.append(f"{tag}: tar_sha256 is not 64 hex")
        if not rec.get("tar"):
            errors.append(f"{tag}: tar path missing")
        if not rec.get("build_recipe"):
            errors.append(f"{tag}: build_recipe missing")
        if not rec.get("base_image"):
            errors.append(f"{tag}: base_image missing")
    if not lock.get("build_input_sha256"):
        errors.append("build_input_sha256 missing")
    else:
        missing = set(EXPECTED_BUILD_INPUTS) - set(lock["build_input_sha256"])
        if missing:
            errors.append(f"build_input_sha256 missing entries: {sorted(missing)}")
    if lock_path is not None:
        p = Path(lock_path)
        if not p.is_file():
            errors.append(f"lock file missing: {p}")
        elif expected_lock_sha256 and sha256_file(p) != expected_lock_sha256.lower():
            errors.append(
                f"LOCK-DIGEST-DRIFT: {rel(p)} sha256={sha256_file(p)} expected={expected_lock_sha256.lower()} "
                "(authorized re-freeze must update the workflow RELEASE_LOCK_SHA256 together with the lock)"
            )
    return errors


def images_by_role(lock: dict) -> dict[str, dict]:
    """Return {role: {'tag': tag, **lock_entry}} for the frozen final tags."""
    out: dict[str, dict] = {}
    for role, tag in EXPECTED_TAGS.items():
        rec = (lock.get("release_images") or {}).get(tag)
        if isinstance(rec, dict):
            out[role] = {"tag": tag, **rec}
    return out


# ---------------------------------------------------------------------------
# Build inputs
# ---------------------------------------------------------------------------
def check_build_inputs(root: Path, lock: dict) -> dict:
    """Deterministic build-input hash check against lock.build_input_sha256."""
    expected = lock.get("build_input_sha256") or {}
    files = []
    errors = []
    for relpath in EXPECTED_BUILD_INPUTS:
        p = Path(root) / relpath
        actual = sha256_file(p) if p.is_file() else None
        want = expected.get(relpath)
        ok = bool(actual) and actual == want
        files.append({"path": relpath, "expected_sha256": want, "actual_sha256": actual, "ok": ok})
        if not ok:
            errors.append(
                f"BUILD-INPUT-DRIFT: {relpath} expected_sha256={want} actual_sha256={actual}; "
                "the frozen lock was signed for a different recipe - authorized re-freeze/re-sign required"
            )
    return {"ok": not errors, "files": files, "errors": errors}


def expected_base_images(lock: dict) -> list[dict]:
    """Expected base-image references/IDs recorded in the frozen lock."""
    out = []
    roles = images_by_role(lock)
    notes = {
        "api": "backend/Dockerfile FROM (runtime base)",
        "web": "frontend/Dockerfile runtime FROM",
        "postgres": "deploy/postgres/Dockerfile FROM",
    }
    for role in ("api", "web", "postgres"):
        rec = roles.get(role) or {}
        ref = rec.get("base_image") or ""
        m = re.search(r"@sha256:([0-9a-f]{64})", ref)
        if m:
            out.append({"role": role, "kind": "runtime_base", "ref": ref, "expected_id": "sha256:" + m.group(1), "note": notes[role]})
    stage = (roles.get("web") or {}).get("build_stage_base") or ""
    m = re.search(r"@sha256:([0-9a-f]{64})", stage)
    if m:
        ref = stage.split("@", 1)[0].strip()
        out.append({
            "role": "web", "kind": "build_stage_base", "ref": ref,
            "expected_id": "sha256:" + m.group(1),
            "note": "frontend/Dockerfile build stage (node:22-alpine is tag-pinned in the recipe; the frozen build resolved to this digest)",
        })
    return out


# ---------------------------------------------------------------------------
# Docker helpers
# ---------------------------------------------------------------------------
def docker_exe() -> str | None:
    return shutil.which("docker")


def docker_run(args: list[str], timeout: int = 300, cwd: Path | None = None) -> subprocess.CompletedProcess:
    exe = docker_exe()
    if not exe:
        raise FileNotFoundError("docker CLI not found on PATH")
    return subprocess.run(
        [exe] + args, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, cwd=str(cwd or ROOT),
    )


def docker_image_id(ref: str) -> tuple[str | None, str]:
    try:
        proc = docker_run(["image", "inspect", ref, "--format", "{{.Id}}"], timeout=60)
    except FileNotFoundError as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip()[:500] or "docker image inspect failed"
    return proc.stdout.strip(), ""


def inspect_tar(path: Path, tag: str) -> dict:
    """Inspect a frozen docker-save tar; returns binding metadata (no Docker needed)."""
    return rl.inspect_tar(Path(path), expected_tag=tag)


# ---------------------------------------------------------------------------
# Evidence precondition
# ---------------------------------------------------------------------------
def evidence_paths(evidence_root: Path) -> dict[str, Path]:
    root = Path(evidence_root)
    out = {k: root / v for k, v in EXPECTED_EVIDENCE_SUBPATHS.items()}
    for role, tag in EXPECTED_TAGS.items():
        out[f"tar_{role}"] = root / TAR_SUBPATH.format(tag=tag.replace(":", "-"))
        out[f"sbom_{role}"] = root / SBOM_SUBPATH.format(role=role)
        for ext in (".json", ".json.sig", ".json.sigstore.json"):
            out[f"descriptor_{role}{ext}"] = root / "release" / "descriptors" / f"{role}.descriptor{ext}"
    return out


def check_frozen_evidence(evidence_root: Path) -> dict:
    """Return {'ok', 'missing': [...], 'present': [...]}.  Fail-closed precondition."""
    paths = evidence_paths(evidence_root)
    missing = []
    present = []
    for name, p in paths.items():
        if p.is_file() and p.stat().st_size > 0:
            present.append({"name": name, "path": rel(p), "bytes": p.stat().st_size})
        else:
            missing.append({"name": name, "path": rel(p)})
    return {"ok": not missing, "evidence_root": rel(Path(evidence_root)), "missing": missing, "present": present}


# ---------------------------------------------------------------------------
# Generic reporting
# ---------------------------------------------------------------------------
def finish(report: dict, out: Path | None, code_key: str | None, message_ok: str, message_fail: str, details: list[str] | None = None) -> int:
    """Write report and print a concise deterministic summary; return exit code."""
    code = EXIT[code_key] if code_key else 0
    report.setdefault("schema", "opensmith-release-ci-gate/1")
    report["generated_at"] = utc_now()
    report["exit_code"] = code
    report["ok"] = code == 0
    if out is not None:
        write_json(Path(out), report)
    if code == 0:
        print(message_ok)
    else:
        print(message_fail, file=sys.stderr)
        for line in (details or []):
            print("  " + line, file=sys.stderr)
    return code
