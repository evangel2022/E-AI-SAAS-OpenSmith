#!/usr/bin/env python3
"""Bind the frozen public-release lock to the signed manifest, tars and SBOMs.

This is the lock <-> signed-evidence consistency gate that runs BEFORE the
cryptographic ``verify-release.sh`` gate.  It does not replace the signature
check: it proves that the release-closure reference (``deploy/images.public-release.lock``)
names exactly the same images, tars and SBOMs as the signed release manifest,
using only files on disk (no Docker daemon or cosign required).

Checks per image role (api | web | postgres):
  * lock has exactly the three frozen `*-public` tags, FINAL, no registry push;
  * recipe hashes == lock.build_input_sha256;
  * manifest image entry == lock: tag, docker image ID, tar path/sha256/size,
    OCI config digest == tar config digest == SBOM Trivy ImageID;
  * SBOM sha256/component count/canonical hash/spec == manifest SBOM entry;
  * SBOM RepoTag == frozen tag; tar RepoTag includes the frozen tag;
  * release public-key PEM SHA-256 == hard-coded pin == manifest.signing pin.

Exit codes: 0 PASS, 41 LOCK-CONSISTENCY-FAIL, 3 EVIDENCE-MISSING.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Lock <-> signed manifest/tar/SBOM consistency gate")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--public-key", default="deploy/release-keys/opensmith-release-v0.1.1.pub.pem")
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()

    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    ev = Path(ns.evidence_root)
    if not ev.is_absolute():
        ev = lib.ROOT / ev
    pubkey = Path(ns.public_key)
    if not pubkey.is_absolute():
        pubkey = lib.ROOT / pubkey

    report: dict = {
        "schema": "opensmith-release-ci-lock-consistency/1",
        "lock": lib.rel(lock_path),
        "evidence_root": lib.rel(ev),
        "checks": [],
    }
    errors: list[str] = []

    def add(cid: str, ok: bool, detail: str) -> None:
        report["checks"].append({"id": cid, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{cid}: {detail}")

    # --- evidence precondition ------------------------------------------------
    pre = lib.check_frozen_evidence(ev)
    report["frozen_evidence"] = pre
    if not pre["ok"]:
        missing = [m["path"] for m in pre["missing"]]
        report["errors"] = missing
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", "EVIDENCE-MISSING: frozen release evidence is absent; lock consistency cannot be verified", missing)

    if not lock_path.is_file():
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", f"EVIDENCE-MISSING: lock not found: {lock_path}")
    lock = lib.load_lock(lock_path)
    lock_sha = lib.sha256_file(lock_path)
    report["lock_sha256"] = lock_sha
    report["expected_lock_sha256"] = ns.expected_lock_sha256
    lock_errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    add("lock.schema", not lock_errors, f"lock_schema/release/tags valid; errors={lock_errors}" if lock_errors else
        f"lock_schema={lock.get('lock_schema')} release={lock.get('release')} freeze={lock.get('freeze_status')} tags={sorted(lock.get('release_images', {}))}")
    if lock_errors:
        report["errors"] = errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL - invalid/stale frozen lock", errors)

    inputs = lib.check_build_inputs(lib.ROOT, lock)
    report["build_inputs"] = inputs
    add("lock.build_inputs", inputs["ok"], "5 recipe hashes match lock.build_input_sha256" if inputs["ok"] else "; ".join(inputs["errors"]))

    manifest_path = ev / "release" / "release-manifest.json"
    manifest = lib.load_json(manifest_path)
    manifest_sha = lib.sha256_file(manifest_path)
    report["manifest"] = {"path": lib.rel(manifest_path), "sha256": manifest_sha}
    add("manifest.identity",
        manifest.get("schema") == "opensmith-release-manifest/1" and manifest.get("product") == lib.EXPECTED_PRODUCT
        and str(manifest.get("release")) == lib.EXPECTED_RELEASE,
        f"schema={manifest.get('schema')} product={manifest.get('product')} release={manifest.get('release')}")
    sidecar = ev / "release" / "release-manifest.json.sha256"
    if sidecar.is_file():
        want = sidecar.read_text(encoding="ascii").split()[0].strip()
        add("manifest.sidecar", want == manifest_sha, f"sidecar={want} actual={manifest_sha}")
    else:
        add("manifest.sidecar", False, "release-manifest.json.sha256 missing")

    # --- key pin --------------------------------------------------------------
    signing = manifest.get("signing") or {}
    pem_sha = lib.sha256_file(pubkey) if pubkey.is_file() else None
    ev_pub_sha = lib.sha256_file(ev / "release" / "release-public-key.pem")
    add("key.pin",
        pem_sha == lib.EXPECTED_KEY_PEM_SHA256 and ev_pub_sha == pem_sha
        and signing.get("public_key_pem_sha256") == pem_sha
        and signing.get("public_key_fingerprint") == lib.EXPECTED_KEY_FINGERPRINT,
        f"deploy_pub_sha256={pem_sha} evidence_pub_sha256={ev_pub_sha} manifest_pin={signing.get('public_key_pem_sha256')} "
        f"expected_pin={lib.EXPECTED_KEY_PEM_SHA256} fingerprint={signing.get('public_key_fingerprint')}")

    roles = lib.images_by_role(lock)
    m_images = manifest.get("images") or {}
    summary = []
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        rec = roles.get(role)
        mrec = m_images.get(role)
        if not rec or not isinstance(mrec, dict):
            add(f"image.{role}.present", False, f"lock or manifest entry missing for {role}")
            continue
        # The lock records the release export copy (artifacts/public-release-hardening/images/<tar>);
        # the signed manifest records the archived signing copy (.../signing/images/<tar>).
        # Both must exist and be byte-identical (same tar sha256 == lock tar_sha256).
        tar_path = lib.ROOT / rec["tar"]
        manifest_tar_path = lib.ROOT / (mrec.get("tar", {}).get("path") or "")
        tar_ok = tar_path.is_file()
        manifest_tar_ok = bool(mrec.get("tar", {}).get("path")) and manifest_tar_path.is_file()
        add(f"image.{role}.tar.path", tar_ok and manifest_tar_ok,
            f"lock_export={rec['tar']} exists={tar_ok}; manifest_signing={mrec.get('tar', {}).get('path')} exists={manifest_tar_ok}")
        if not tar_ok or not manifest_tar_ok:
            add(f"image.{role}.tar.sha256", False, f"tar missing: lock={rec['tar']} manifest={mrec.get('tar', {}).get('path')}")
            continue
        tar_sha = lib.sha256_file(tar_path)
        tar_bytes = tar_path.stat().st_size
        mtar_sha = lib.sha256_file(manifest_tar_path)
        mtar_bytes = manifest_tar_path.stat().st_size
        add(f"image.{role}.tar.sha256",
            tar_sha == rec["tar_sha256"] == mtar_sha
            and mrec.get("tar", {}).get("sha256") == rec["tar_sha256"]
            and mrec.get("tar", {}).get("bytes") == mtar_bytes == tar_bytes,
            f"lock_tar={tar_sha} ({tar_bytes}B) manifest_tar={mtar_sha} ({mtar_bytes}B) lock={rec['tar_sha256']} manifest={mrec.get('tar', {}).get('sha256')}")
        try:
            tinfo = lib.inspect_tar(tar_path, tag)
        except Exception as exc:  # noqa: BLE001
            add(f"image.{role}.tar.inspect", False, f"tar inspection failed: {exc}")
            continue
        add(f"image.{role}.tar.binding",
            tinfo["docker_image_id"] == rec["docker_image_id"] == mrec.get("docker_image_id")
            and tinfo["oci_config_digest"] == mrec.get("oci_config_digest")
            and tag in tinfo["repo_tags"],
            f"tar_docker_id={tinfo['docker_image_id']} lock_id={rec['docker_image_id']} manifest_id={mrec.get('docker_image_id')} "
            f"tar_oci_config={tinfo['oci_config_digest']} manifest_oci_config={mrec.get('oci_config_digest')} repo_tags={tinfo['repo_tags']}")
        add(f"image.{role}.tag", mrec.get("tag") == tag and mrec.get("repo_tags") == [tag],
            f"manifest_tag={mrec.get('tag')} repo_tags={mrec.get('repo_tags')} expected={tag}")

        # SBOM binding
        sbom_rel = (mrec.get("sbom") or {}).get("path")
        sbom_path = lib.ROOT / sbom_rel if sbom_rel else None
        if not sbom_rel or not sbom_path.is_file():
            add(f"image.{role}.sbom", False, f"SBOM missing: {sbom_rel}")
            continue
        try:
            cinfo = lib.rl.inspect_cdx(sbom_path)
        except Exception as exc:  # noqa: BLE001
            add(f"image.{role}.sbom.inspect", False, f"SBOM parse failed: {exc}")
            continue
        msbom = mrec.get("sbom") or {}
        add(f"image.{role}.sbom.hash",
            cinfo["sha256"] == msbom.get("sha256") and cinfo["bytes"] == msbom.get("bytes"),
            f"actual={cinfo['sha256']} bytes={cinfo['bytes']} manifest={msbom.get('sha256')}")
        add(f"image.{role}.sbom.binding",
            cinfo["trivy_image_id"] == tinfo["oci_config_digest"] == mrec.get("oci_config_digest")
            and cinfo["trivy_repo_tag"] == tag and msbom.get("trivy_image_id") == cinfo["trivy_image_id"]
            and msbom.get("trivy_repo_tag") == tag,
            f"sbom_ImageID={cinfo['trivy_image_id']} tar_config={tinfo['oci_config_digest']} sbom_RepoTag={cinfo['trivy_repo_tag']}")
        add(f"image.{role}.sbom.content",
            cinfo["component_count"] > 0
            and cinfo["component_count"] == msbom.get("component_count")
            and cinfo["canonical_sha256"] == msbom.get("canonical_sha256")
            and cinfo["spec_version"] == msbom.get("spec_version"),
            f"components={cinfo['component_count']} manifest_count={msbom.get('component_count')} "
            f"canonical={cinfo['canonical_sha256']} manifest_canonical={msbom.get('canonical_sha256')} spec={cinfo['spec_version']}")
        summary.append({
            "role": role, "tag": tag, "docker_image_id": rec["docker_image_id"],
            "oci_config_digest": tinfo["oci_config_digest"], "tar_sha256": tar_sha,
            "tar_bytes": tar_bytes, "sbom_sha256": cinfo["sha256"], "sbom_components": cinfo["component_count"],
            "sbom_canonical_sha256": cinfo["canonical_sha256"],
        })
    report["images"] = summary
    report["errors"] = errors
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", f"LOCK-CONSISTENCY: FAIL - {len(errors)} check(s) failed", errors)
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"LOCK-CONSISTENCY: PASS - lock == signed manifest == 3 tars == 3 SBOMs == key pin "
        f"({len(report['checks'])} checks); lock_sha256={lock_sha} manifest_sha256={manifest_sha}",
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
