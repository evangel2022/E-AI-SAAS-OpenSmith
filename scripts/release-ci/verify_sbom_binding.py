#!/usr/bin/env python3
"""Verify SBOM <-> frozen image digest binding.

Used after ``generate_sboms.py`` (CI, fresh Trivy SBOMs) and also directly on
the frozen SBOM set as a local positive test.  Each CycloneDX SBOM must bind
to the exact frozen image, and the chain must terminate in the frozen lock:

  SBOM ImageID == tar OCI config digest == manifest oci_config_digest
  SBOM RepoTag == frozen tag (and tag in tar RepoTags)
  tar sha256 == lock tar_sha256 == manifest tar.sha256
  tar docker image ID == lock docker_image_id == manifest docker_image_id
  (--check-docker) local Docker daemon image ID == lock docker_image_id
  SBOM components > 0; component count / canonical hash / spec version recorded
  (optional --require-canonical: must equal the signed manifest's frozen SBOM)

Exit codes: 0 PASS, 3 EVIDENCE-MISSING, 61 SBOM-BINDING-FAIL.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify SBOM <-> image digest binding")
    ap.add_argument("--lock", default="deploy/images.public-release.lock")
    ap.add_argument("--expected-lock-sha256", default=os.environ.get("RELEASE_LOCK_SHA256") or None)
    ap.add_argument("--evidence-root", default="artifacts/public-release-hardening/signing")
    ap.add_argument("--manifest", default=None, help="signed release manifest (default: <evidence-root>/release/release-manifest.json)")
    ap.add_argument("--sbom-dir", required=True, help="directory containing container-{api,web,postgres}.cdx.json")
    ap.add_argument("--check-docker", action="store_true", help="also require local Docker daemon image IDs == lock")
    ap.add_argument("--require-canonical", action="store_true", help="require CI SBOM canonical hash == signed frozen SBOM canonical hash")
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()

    lock_path = Path(ns.lock)
    if not lock_path.is_absolute():
        lock_path = lib.ROOT / lock_path
    ev = Path(ns.evidence_root)
    if not ev.is_absolute():
        ev = lib.ROOT / ev
    sbom_dir = Path(ns.sbom_dir)
    if not sbom_dir.is_absolute():
        sbom_dir = lib.ROOT / sbom_dir
    manifest_path = Path(ns.manifest) if ns.manifest else ev / "release" / "release-manifest.json"
    if not manifest_path.is_absolute():
        manifest_path = lib.ROOT / manifest_path

    report: dict = {
        "schema": "opensmith-release-ci-sbom-binding/1",
        "lock": lib.rel(lock_path),
        "manifest": lib.rel(manifest_path),
        "sbom_dir": lib.rel(sbom_dir),
        "signed_frozen_evidence": bool(ev == (lib.ROOT / "artifacts/public-release-hardening/signing").resolve()),  # informational
        "checks": [],
        "images": [],
    }
    errors: list[str] = []

    def add(cid: str, ok: bool, detail: str) -> None:
        report["checks"].append({"id": cid, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{cid}: {detail}")

    if not lock_path.is_file() or not manifest_path.is_file():
        report["errors"] = ["EVIDENCE-MISSING: lock or signed manifest absent"]
        return lib.finish(report, Path(ns.out) if ns.out else None, "EVIDENCE_MISSING",
                          "", "EVIDENCE-MISSING: lock or signed release manifest absent", report["errors"])
    lock = lib.load_lock(lock_path)
    lock_errors = lib.validate_lock(lock, lock_path, ns.expected_lock_sha256)
    if lock_errors:
        report["errors"] = lock_errors
        return lib.finish(report, Path(ns.out) if ns.out else None, "LOCK_CONSISTENCY_FAIL",
                          "", "LOCK-CONSISTENCY: FAIL - frozen lock invalid/stale", lock_errors)
    manifest = lib.load_json(manifest_path)
    roles = lib.images_by_role(lock)
    m_images = manifest.get("images") or {}
    docker_ok = lib.docker_exe() is not None

    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        rec = roles[role]
        mrec = m_images.get(role) or {}
        msbom = mrec.get("sbom") or {}
        tar_path = lib.ROOT / rec["tar"]
        sbom_path = sbom_dir / f"container-{role}.cdx.json"
        entry = {"role": role, "tag": tag, "sbom": lib.rel(sbom_path), "tar": rec["tar"]}
        if not tar_path.is_file():
            add(f"image.{role}.tar", False, f"frozen tar missing: {rec['tar']}")
            report["images"].append({**entry, "ok": False})
            continue
        if not sbom_path.is_file():
            add(f"image.{role}.sbom", False, f"SBOM missing: {lib.rel(sbom_path)}")
            report["images"].append({**entry, "ok": False})
            continue
        tar_sha = lib.sha256_file(tar_path)
        tinfo = lib.inspect_tar(tar_path, tag)
        cinfo = lib.rl.inspect_cdx(sbom_path)
        entry.update({
            "sbom_sha256": cinfo["sha256"], "sbom_bytes": cinfo["bytes"],
            "sbom_tool": cinfo["tool"], "sbom_tool_version": cinfo["tool_version"],
            "sbom_spec_version": cinfo["spec_version"], "sbom_components": cinfo["component_count"],
            "sbom_canonical_sha256": cinfo["canonical_sha256"],
            "sbom_image_id": cinfo["trivy_image_id"], "sbom_repo_tag": cinfo["trivy_repo_tag"],
            "tar_docker_image_id": tinfo["docker_image_id"], "tar_oci_config_digest": tinfo["oci_config_digest"],
            "tar_sha256": tar_sha,
        })
        # 1. SBOM <-> image config digest
        add(f"sbom.{role}.imageid",
            cinfo["trivy_image_id"] == tinfo["oci_config_digest"] == mrec.get("oci_config_digest")
            and cinfo["trivy_image_id"] == msbom.get("trivy_image_id")
            and bool(cinfo["trivy_image_id"]),
            f"SBOM ImageID={cinfo['trivy_image_id']} tar OCI config={tinfo['oci_config_digest']} "
            f"manifest oci_config_digest={mrec.get('oci_config_digest')} manifest sbom.trivy_image_id={msbom.get('trivy_image_id')}")
        # 2. RepoTag binding
        add(f"sbom.{role}.repotag",
            cinfo["trivy_repo_tag"] == tag and tag in (tinfo.get("repo_tags") or []) and mrec.get("tag") == tag,
            f"SBOM RepoTag={cinfo['trivy_repo_tag']} tar RepoTags={tinfo.get('repo_tags')} manifest tag={mrec.get('tag')} expected={tag}")
        # 3. tar <-> lock <-> manifest
        add(f"tar.{role}.sha256",
            tar_sha == rec["tar_sha256"] == (mrec.get("tar") or {}).get("sha256"),
            f"actual={tar_sha} lock={rec['tar_sha256']} manifest={(mrec.get('tar') or {}).get('sha256')}")
        add(f"tar.{role}.imageid",
            tinfo["docker_image_id"] == rec["docker_image_id"] == mrec.get("docker_image_id"),
            f"tar={tinfo['docker_image_id']} lock={rec['docker_image_id']} manifest={mrec.get('docker_image_id')}")
        # 4. content sanity + optional canonical equality with frozen signed SBOM
        add(f"sbom.{role}.content",
            cinfo["component_count"] > 0 and (cinfo["root_component_type"] in ("container", None)),
            f"components={cinfo['component_count']} root_type={cinfo['root_component_type']} spec={cinfo['spec_version']} tool={cinfo['tool']} {cinfo['tool_version']}")
        frozen_canonical = msbom.get("canonical_sha256")
        canonical_match = cinfo["canonical_sha256"] == frozen_canonical if frozen_canonical else None
        entry["canonical_matches_frozen"] = canonical_match
        if ns.require_canonical:
            add(f"sbom.{role}.canonical",
                canonical_match is True,
                f"generated canonical={cinfo['canonical_sha256']} frozen canonical={frozen_canonical}")
        # 5. optional Docker daemon image ID
        if ns.check_docker:
            actual_id, err = lib.docker_image_id(tag)
            entry["docker_image_id"] = actual_id
            add(f"docker.{role}.imageid", actual_id == rec["docker_image_id"],
                f"docker inspect={actual_id} lock={rec['docker_image_id']}" + (f" ({err})" if err else ""))
        entry["ok"] = all(c["ok"] for c in report["checks"] if c["id"].split(".")[1] == role)
        report["images"].append(entry)

    if ns.check_docker and not docker_ok:
        add("docker.available", False, "docker CLI not found; --check-docker requested")
    report["errors"] = errors
    if errors:
        return lib.finish(report, Path(ns.out) if ns.out else None, "SBOM_BINDING_FAIL",
                          "", f"SBOM-BINDING: FAIL - {len(errors)} binding check(s) failed", errors)
    return lib.finish(
        report, Path(ns.out) if ns.out else None, None,
        f"SBOM-BINDING: PASS - 3 SBOMs bind to frozen image config digests, tags, tar hashes and lock "
        f"({len(report['checks'])} checks; sbom_dir={lib.rel(sbom_dir)})",
        "",
    )


if __name__ == "__main__":
    raise SystemExit(main())
