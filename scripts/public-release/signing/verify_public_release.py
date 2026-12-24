"""Clean-checkout verifier for the OpenSmith v0.1.1 PUBLIC release bundle.

Only public repository files are required (release/v0.1.1/** + source/build
inputs + deploy/notices + pinned public key). No private key, no .tmp, no
artifacts, no internal reports. cosign v3.1.7 (or compatible) is needed for
detached signature verification; install it on PATH or set
OPENSMITH_COSIGN_CMD (e.g. 'wsl -d Ubuntu-20.04 -e /path/to/cosign').

Exit 0 = all checks pass; non-zero = REFUSE (fail-closed). There are no flags
to skip signature, key-pin, descriptor, SBOM, source or notices checks.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT_DEFAULT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402

REL = "release/v0.1.1"
# Pinned release identity — must match OPENS-2026-012/013. Never rotate here.
PINNED_PEM_SHA256 = "bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2"
PINNED_FP = "SHA256:86:35:DD:BC:77:88:B6:E1:0B:06:9D:2F:C4:D2:39:2C:84:6D:F5:44:A5:17:A1:38:B9:D7:AC:CA:E8:09:BA:FA"
PINNED_CONFIG_SHA256 = "aba555091eb343cfd58968fd493ab34a6c8d1cb7d62ef05332c541d8cc149cfd"


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def safe(base: Path, rel: str) -> Path:
    p = (base / rel).resolve()
    try:
        p.relative_to(base.resolve())
    except ValueError as exc:
        raise ValueError(f"path traversal rejected: {rel}") from exc
    return p


def _bundle_offline_ok(bundle: dict) -> tuple[bool, str]:
    vm = bundle.get("verificationMaterial") or {}
    ms = bundle.get("messageSignature") or {}
    tlog = vm.get("tlogEntries") or []
    tsa = vm.get("timestampVerificationData") or vm.get("rfc3161Timestamp")
    if tlog:
        return False, f"unexpected Rekor transparency entries ({len(tlog)}); release bundle must be offline"
    if tsa:
        return False, "unexpected RFC3161 timestamp material; release bundle must be offline publicKey-only"
    if "publicKey" not in vm or "certificate" in vm:
        return False, "verificationMaterial is not publicKey-only raw key (no certificate/OIDC expected)"
    if not ms.get("signature"):
        return False, "messageSignature.signature missing"
    return True, "offline publicKey-only bundle, 0 tlog, 0 TSA"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-root", default=str(ROOT_DEFAULT))
    ap.add_argument("--release-dir", default=REL)
    ap.add_argument("--tars-dir", default=None, help="optional dir with the 3 release image tars (separate release assets)")
    ap.add_argument("--check-docker", action="store_true", help="optional: compare local Docker image IDs to manifest")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    root = Path(args.repo_root).resolve()
    rel = Path(args.release_dir)
    base = (root / rel).resolve()
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        return bool(ok)

    def finish() -> int:
        passed = sum(1 for c in checks if c["ok"])
        total = len(checks)
        result = {"schema": "opensmith-public-release-verification/1", "repo_root": str(root), "release_dir": str(rel),
                  "checks_total": total, "checks_passed": passed, "checks_failed": total - passed,
                  "result": "PASS" if passed == total else "FAIL", "checks": checks}
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"RESULT: {result['result']} ({passed}/{total} checks passed)")
        return 0 if result["result"] == "PASS" else 1

    try:
        man_path = base / "release-manifest.json"
        pub_path = base / "release-public-key.pem"
        cfg_path = base / "signing-config-no-tlog.json"
        for p, label in [(man_path, "manifest"), (pub_path, "public key"), (cfg_path, "signing config")]:
            if not add(f"exists:{label}", p.is_file(), p.relative_to(root).as_posix() if p.is_file() else "MISSING"):
                return finish()

        # ---- pinned public key -------------------------------------------------
        keyinfo = rl.inspect_public_key(pub_path)
        add("key.pem_sha256_pin", keyinfo["public_key_pem_sha256"] == PINNED_PEM_SHA256,
            f"{keyinfo['public_key_pem_sha256']} vs pinned {PINNED_PEM_SHA256}")
        add("key.fingerprint_pin", keyinfo["public_key_fingerprint"] == PINNED_FP,
            f"{keyinfo['public_key_fingerprint']} vs pinned {PINNED_FP}")
        add("key.signing_config_sha256", sha_file(cfg_path) == PINNED_CONFIG_SHA256, sha_file(cfg_path))
        repo_pub = root / "deploy/release-keys/opensmith-release-v0.1.1.pub.pem"
        if repo_pub.is_file():
            add("key.repo_public_key_equals_bundle", sha_file(repo_pub) == PINNED_PEM_SHA256,
                "deploy/release-keys public key matches pin")
        else:
            add("key.repo_public_key_equals_bundle", False, "deploy/release-keys public key missing")

        # ---- manifest basic shape ---------------------------------------------
        raw = man_path.read_bytes()
        manifest_sha = hashlib.sha256(raw).hexdigest()
        manifest = json.loads(raw.decode("utf-8"))
        add("manifest.schema", manifest.get("schema") == "opensmith-public-release-manifest/1", str(manifest.get("schema")))
        add("manifest.product_release", manifest.get("product") == "OpenSmith" and manifest.get("release") == "0.1.1",
            f"{manifest.get('product')} {manifest.get('release')}")
        sign = manifest.get("signing") or {}
        add("manifest.key_pem_matches_pin", sign.get("public_key_pem_sha256") == PINNED_PEM_SHA256, str(sign.get("public_key_pem_sha256")))
        add("manifest.key_fp_matches_pin", sign.get("public_key_fingerprint") == PINNED_FP, str(sign.get("public_key_fingerprint")))
        add("manifest.signing_config_matches_pin", sign.get("signing_config_sha256") == PINNED_CONFIG_SHA256, str(sign.get("signing_config_sha256")))
        add("manifest.public_status_no_go", (manifest.get("public_status") or {}).get("public_release_go") == "NO_GO",
            str((manifest.get("public_status") or {}).get("public_release_go")))
        if any(c["check"].startswith("key.") and not c["ok"] for c in checks):
            add("key.pin_gate", False, "key pin mismatch — abort before trusting any signature")
            return finish()

        # ---- signature checks (cosign) ----------------------------------------
        try:
            cosign_cmd = rl.default_cosign_cmd(root)
        except Exception as exc:  # noqa: BLE001
            add("cosign.available", False, f"{exc} — install cosign v3.1.7 or set OPENSMITH_COSIGN_CMD")
            return finish()

        def verify_blob(label: str, blob: Path, bundle_path: Path) -> bool:
            if not add(f"signature.{label}.bundle_exists", bundle_path.is_file(), bundle_path.name):
                return False
            try:
                bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                return add(f"signature.{label}.bundle_parse", False, str(exc))
            ok, detail = _bundle_offline_ok(bundle)
            if not add(f"signature.{label}.offline_shape", ok, detail):
                return False
            digest = base64.b64decode(((bundle.get("messageSignature") or {}).get("messageDigest") or {}).get("digest") or "")
            if not add(f"signature.{label}.message_digest", digest == hashlib.sha256(blob.read_bytes()).digest(), "sha256(blob) == bundle messageDigest"):
                return False
            v = rl.run_cosign([
                "verify-blob", "--key", rl.cosign_arg_path(pub_path, root, cosign_cmd),
                "--rekor-threshold=0", "--bundle", rl.cosign_arg_path(bundle_path, root, cosign_cmd),
                rl.cosign_arg_path(blob, root, cosign_cmd),
            ], root, cmd=cosign_cmd, timeout=180)
            text = (v.get("stdout") or "") + (v.get("stderr") or "")
            return add(f"signature.{label}.cosign", bool(v.get("ok")) and "Verified OK" in text,
                       f"rc={v.get('returncode')} {text.strip().splitlines()[-1] if text.strip() else ''}")

        sig_ok = verify_blob("manifest", man_path, base / "release-manifest.json.sigstore.json")
        sidecar = base / "release-manifest.json.sha256"
        if sidecar.is_file():
            add("manifest.sha256_sidecar", sidecar.read_text(encoding="ascii").strip().split()[0] == manifest_sha, manifest_sha)
        else:
            add("manifest.sha256_sidecar", False, "release-manifest.json.sha256 missing")

        # ---- images / descriptors / SBOMs -------------------------------------
        images = manifest.get("images") or {}
        roles_expected = ["api", "web", "postgres"]
        add("images.roles", sorted(images) == sorted(roles_expected), str(sorted(images)))
        for role in roles_expected:
            im = images.get(role)
            if not im:
                add(f"image.{role}.present", False, "missing"); continue
            add(f"image.{role}.tag", im.get("tag") == f"opensmith-{role}:0.1.1-public", str(im.get("tag")))
            add(f"image.{role}.id_format", str(im.get("docker_image_id", "")).startswith("sha256:") and len(str(im.get("docker_image_id"))) == 71, str(im.get("docker_image_id")))
            add(f"image.{role}.config_digest", str(im.get("oci_config_digest", "")).startswith("sha256:"), str(im.get("oci_config_digest")))
            # descriptor
            dpath = base / "descriptors" / f"{role}.descriptor.json"
            if not add(f"descriptor.{role}.exists", dpath.is_file(), dpath.name):
                continue
            desc = json.loads(dpath.read_text(encoding="utf-8"))
            add(f"descriptor.{role}.manifest_sha", desc.get("release_manifest_sha256") == manifest_sha, str(desc.get("release_manifest_sha256"))[:20])
            add(f"descriptor.{role}.image_matches_manifest", desc.get("image") == im, "descriptor image == manifest image")
            verify_blob(f"descriptor.{role}", dpath, base / "descriptors" / f"{role}.descriptor.json.sigstore.json")
            # SBOM
            sp = im.get("sbom") or {}
            srel = sp.get("path", "")
            try:
                spath = safe(base, srel.removeprefix("release/v0.1.1/"))
            except Exception:  # noqa: BLE001
                add(f"sbom.{role}.path", False, f"bad path {srel}"); continue
            if not add(f"sbom.{role}.exists", spath.is_file(), srel):
                continue
            info = rl.inspect_cdx(spath)
            add(f"sbom.{role}.sha256", info["sha256"] == sp.get("sha256"), info["sha256"])
            add(f"sbom.{role}.bytes", info["bytes"] == sp.get("bytes"), f"{info['bytes']} vs {sp.get('bytes')}")
            add(f"sbom.{role}.canonical", info["canonical_sha256"] == sp.get("canonical_sha256"), info["canonical_sha256"])
            add(f"sbom.{role}.component_count", info["component_count"] == sp.get("component_count"), f"{info['component_count']} vs {sp.get('component_count')}")
            add(f"sbom.{role}.image_digest_binding", info["trivy_image_id"] == im.get("oci_config_digest"), f"Trivy ImageID {info['trivy_image_id']} == config digest")
            add(f"sbom.{role}.repo_tag_binding", info["trivy_repo_tag"] == im.get("tag"), f"{info['trivy_repo_tag']} == {im.get('tag')}")
            add(f"sbom.{role}.spec", info["format"] == "CycloneDX" and info["spec_version"] == sp.get("spec_version"), f"{info['format']} {info['spec_version']}")

        # base SBOMs
        for bi in (manifest.get("provenance") or {}).get("build", {}).get("base_images", []):
            sb = bi.get("sbom")
            if not isinstance(sb, dict) or not sb.get("path"):
                continue
            try:
                bp = safe(base, sb["path"].removeprefix("release/v0.1.1/"))
            except Exception:  # noqa: BLE001
                add(f"sbom.base.{bi.get('slug')}.path", False, sb.get("path")); continue
            if not add(f"sbom.base.{bi.get('slug')}.exists", bp.is_file(), sb["path"]):
                continue
            inf = rl.inspect_cdx(bp)
            add(f"sbom.base.{bi.get('slug')}.sha256", inf["sha256"] == sb.get("sha256"), inf["sha256"][:16])
            add(f"sbom.base.{bi.get('slug')}.canonical", inf["canonical_sha256"] == sb.get("canonical_sha256"), inf["canonical_sha256"][:16])

        # ---- source tree and public notices -----------------------------------
        src = manifest.get("source") or {}
        got, _ = rl.tree_hash(root, rl.SOURCE_SCOPE)
        add("source.file_count", got["file_count"] == src.get("file_count"), f"{got['file_count']} vs {src.get('file_count')}")
        add("source.tree_sha256", got["tree_sha256"] == src.get("tree_sha256"), f"{got['tree_sha256']} vs {src.get('tree_sha256')}")
        sf = base / "source-files.sha256"
        add("source.files_list_exists", sf.is_file(), "release/v0.1.1/source-files.sha256")
        if sf.is_file():
            add("source.files_list_sha256", sha_file(sf) == (manifest.get("public_bundle") or {}).get("source_files_list_sha256"), sha_file(sf)[:16])
        nb = manifest.get("public_bundle", {}).get("notices") or {}
        nsum, _ = rl.tree_hash(root, {"include": ["deploy/notices"], "exclude": [], "format": "sha256 over files"})
        add("notices.file_count", nsum["file_count"] == nb.get("file_count"), f"{nsum['file_count']} vs {nb.get('file_count')}")
        add("notices.tree_sha256", nsum["tree_sha256"] == nb.get("tree_sha256"), f"{nsum['tree_sha256']} vs {nb.get('tree_sha256')}")
        nf = base / "notices-files.sha256"
        add("notices.files_list_sha256", nf.is_file() and sha_file(nf) == nb.get("files_list_sha256"), sha_file(nf)[:16] if nf.is_file() else "missing")

        # ---- no private material inside release bundle ------------------------
        priv = []
        for p in base.rglob("*"):
            if p.is_file() and p.stat().st_size < 200000:
                try:
                    t = p.read_text(encoding="utf-8", errors="ignore")
                except Exception:  # noqa: BLE001
                    continue
                if "BEGIN PRIVATE KEY" in t or "BEGIN EC PRIVATE KEY" in t:
                    priv.append(p.relative_to(root).as_posix())
        add("bundle.no_private_key_material", not priv, str(priv))

        # ---- optional tar / Docker checks -------------------------------------
        if args.tars_dir:
            td = Path(args.tars_dir).resolve()
            for role in roles_expected:
                im = images.get(role) or {}
                tar = im.get("tar") or {}
                tp = td / str(tar.get("filename", ""))
                if not add(f"tar.{role}.exists", tp.is_file(), str(tp)):
                    continue
                add(f"tar.{role}.sha256", sha_file(tp) == tar.get("sha256"), sha_file(tp)[:16])
                add(f"tar.{role}.bytes", tp.stat().st_size == tar.get("bytes"), f"{tp.stat().st_size} vs {tar.get('bytes')}")
                try:
                    ti = rl.inspect_tar(tp, expected_tag=im.get("tag"))
                    add(f"tar.{role}.oci_config_digest", ti.get("oci_config_digest") == im.get("oci_config_digest"), str(ti.get("oci_config_digest")))
                except Exception as exc:  # noqa: BLE001
                    add(f"tar.{role}.inspect", False, str(exc))
        else:
            checks.append({"check": "tar.optional", "ok": True, "detail": "NOT_CHECKED — no --tars-dir supplied; tar hashes/OCI config digest only checked when release tars are provided"})
            print("[SKIP] tar.optional: no --tars-dir supplied (tar hashes not checked; pass --tars-dir)")
        if args.check_docker:
            for role in roles_expected:
                im = images.get(role) or {}
                p = subprocess.run(["docker", "image", "inspect", im.get("tag", ""), "--format", "{{.Id}}"], capture_output=True, text=True, encoding="utf-8", errors="replace")
                got_id = p.stdout.strip()
                add(f"docker.{role}.image_id", p.returncode == 0 and got_id == im.get("docker_image_id"), f"{got_id or 'missing'} vs {im.get('docker_image_id')}")
        else:
            checks.append({"check": "docker.optional", "ok": True, "detail": "NOT_CHECKED — pass --check-docker to compare local Docker image IDs"})
            print("[SKIP] docker.optional: --check-docker not requested")

        return finish()
    except Exception as exc:  # noqa: BLE001
        add("unexpected_error", False, f"{type(exc).__name__}: {exc}")
        return finish()


if __name__ == "__main__":
    raise SystemExit(main())
