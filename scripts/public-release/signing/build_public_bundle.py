"""Build the public, clean-checkout-verifiable release bundle for OpenSmith v0.1.1.

Creates release/v0.1.1/ containing a public release manifest, public key,
offline cosign signature bundles, per-image descriptors, final + base SBOMs,
source file list, notices file list and verification instructions.

Design goals (OPENS-2026-014 P0-A):
  * no dependency on git-ignored artifacts/.tmp or internal reports for the
    signature verification path;
  * same release public key/fingerprint as the OPENS-2026-012/013 release
    (no key rotation);
  * no tar blobs in Git (too large); tar hashes are bound in the manifest and
    can be checked with --tars-dir; Docker image IDs can be checked with
    --check-docker when images are present;
  * public manifest excludes internal evidence tree files and private paths.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402

OLD_MANIFEST = ROOT / "artifacts/public-release-hardening/signing/release/release-manifest.json"
SBOM_FINAL = ROOT / "artifacts/public-release-hardening/signing/sbom/final"
SBOM_BASE = ROOT / "artifacts/public-release-hardening/signing/sbom/base"
OLD_SRC_LIST = ROOT / "artifacts/public-release-hardening/signing/release/source-files.sha256"
OLD_PUBKEY = ROOT / "deploy/release-keys/opensmith-release-v0.1.1.pub.pem"
SIGNING_CONFIG = ROOT / "deploy/release-keys/signing-config-no-tlog.json"
DEFAULT_OUT = ROOT / "release/v0.1.1"


def sha(p: Path) -> str:
    return rl.sha256_file(p)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--timestamp", default=None, help="unused; manifest is deterministic and timestamp-free")
    args = ap.parse_args()
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "sbom" / "base").mkdir(parents=True, exist_ok=True)
    (out / "descriptors").mkdir(parents=True, exist_ok=True)

    old = json.loads(OLD_MANIFEST.read_text(encoding="utf-8"))
    pubkey = rl.inspect_public_key(OLD_PUBKEY)
    config_hash = sha(SIGNING_CONFIG)

    # ---- copy public SBOMs --------------------------------------------------
    sbom_names = {"api": "container-api.cdx.json", "web": "container-web.cdx.json", "postgres": "container-postgres.cdx.json"}
    base_src = {
        Path(bi["sbom"]["path"]).name: ROOT / bi["sbom"]["path"]
        for bi in old.get("provenance", {}).get("build", {}).get("base_images", [])
        if isinstance(bi.get("sbom"), dict) and bi["sbom"].get("path")
    }
    base_sbom_names = sorted(base_src)
    for name in list(sbom_names.values()) + base_sbom_names:
        src = SBOM_FINAL / name if (SBOM_FINAL / name).is_file() else (SBOM_BASE / name if (SBOM_BASE / name).is_file() else base_src.get(name))
        if src is None or not src.is_file():
            raise SystemExit(f"missing SBOM {name}")
        dst = (out / "sbom" / ("base/" + name if name in base_sbom_names else name))
        shutil.copy2(src, dst)

    # ---- public source / notices file lists --------------------------------
    shutil.copy2(OLD_SRC_LIST, out / "source-files.sha256")
    notices_scope = {"include": ["deploy/notices"], "exclude": [], "format": "sha256 over '<file_sha256>  <path>\\n' sorted by path"}
    nsum, nrows = rl.tree_hash(ROOT, notices_scope)
    (out / "notices-files.sha256").write_text(
        f"# tree_sha256={nsum['tree_sha256']} file_count={nsum['file_count']}\n"
        + "".join(f"{d}  {rel}\n" for d, rel, _ in nrows),
        encoding="utf-8",
    )

    # ---- public manifest images --------------------------------------------
    images = {}
    for role, entry in old["images"].items():
        e = json.loads(json.dumps(entry))
        e["sbom"]["path"] = f"release/v0.1.1/sbom/{sbom_names[role]}"
        tar = e.get("tar") or {}
        e["tar"] = {
            "filename": Path(tar.get("path", f"opensmith-{role}-0.1.1-public.tar")).name,
            "sha256": tar.get("sha256"),
            "bytes": tar.get("bytes"),
            "distribution": "separate release asset; not stored in Git (supply with --tars-dir to verify tar hash/config digest)",
        }
        e["descriptor"] = f"release/v0.1.1/descriptors/{role}.descriptor.json"
        images[role] = e

    # ---- public provenance (strip private/internal paths) -------------------
    prov = json.loads(json.dumps(old["provenance"]))
    for bi in prov.get("build", {}).get("base_images", []):
        if isinstance(bi.get("sbom"), dict):
            p = Path(bi["sbom"].get("path", "")).name
            bi["sbom"]["path"] = f"release/v0.1.1/sbom/base/{p}"
    prov["build"]["ci_note"] = (
        "Remote GitHub Actions execution NOT_RUN (repository had no commits and no remote runs at signing time). "
        "Local workflow static validation and clean-checkout public verification only; see release/v0.1.1/README.md."
    )
    prov["sbom_generation"].pop("db_source", None)
    prov["sbom_generation"]["db_source"] = "local offline Trivy DB cache used by the release engineer (not distributed); DB SHA-256 bound in db_sha256"

    public_bundle = {
        "release_dir": "release/v0.1.1",
        "description": "Public, clean-checkout verification materials for the OpenSmith v0.1.1 hardened Release Candidate. Image tar blobs are separate release assets (not in Git). Internal audit reports and private keys are NOT part of the public bundle.",
        "source_files_list": "release/v0.1.1/source-files.sha256",
        "source_files_list_sha256": sha(out / "source-files.sha256"),
        "notices": {
            "path": "deploy/notices",
            "file_count": nsum["file_count"],
            "tree_sha256": nsum["tree_sha256"],
            "files_list": "release/v0.1.1/notices-files.sha256",
            "files_list_sha256": sha(out / "notices-files.sha256"),
            "note": "Companion notice bundle delivered with the distribution source; NOT baked into the frozen images (see README/notices).",
        },
        "verification_script": "scripts/public-release/signing/verify_public_release.py",
        "verification_runner": "scripts/public-release/signing/verify-public-release.sh",
        "public_key": "release/v0.1.1/release-public-key.pem",
        "signing_config": "release/v0.1.1/signing-config-no-tlog.json",
        "verification_notes": [
            "Detached offline cosign ECDSA-P256 signature over this manifest, plus one descriptor per image; local key only, no registry/Rekor/TSA/OIDC/SLSA.",
            "Clean checkout verification needs only public repository files + a cosign v3.1.7 binary. No private key, .tmp, artifacts or internal reports are required.",
            "Image tarballs are not in Git; pass --tars-dir to verify tar SHA-256/OCI config digest; pass --check-docker to compare local Docker image IDs.",
            "Release is v0.1.1 hardened Release Candidate / controlled pilot; public release GO is NO_GO (external gates listed in public_status)."
        ],
    }

    public_status = {
        "stage": "v0.1.1 hardened Release Candidate — controlled pilot / private evaluation",
        "public_release_go": "NO_GO",
        "external_gates_not_run": [
            "B-01 real public-CA HTTPS on a real domain (local internal-CA test only)",
            "B-02 independent third-party penetration test",
            "B-03 remote GitHub Actions execution (repository had no commits/push)",
            "B-04 registry-attached signatures, Rekor transparency, OIDC, RFC3161, SLSA",
            "B-05 newest Trivy DB rescan (scans used 2026-12-24T07:22:07Z DB)",
            "B-06 legal/trademark opinion and final notice/source-offer closure",
            "B-07 external KMS/HSM and real third-party offsite backup",
            "B-08 production topology/CDN/WAF/real client-IP/public soak",
        ],
        "limits": "No independent third-party security certification; no legal approval; 'OpenSmith' trademark not cleared; not HA/SLA; not validated on macOS or other clouds.",
    }

    manifest = {
        "schema": "opensmith-public-release-manifest/1",
        "product": old["product"],
        "release": old["release"],
        "release_channel": old["release_channel"],
        "release_date": old["release_date"],
        "platform": old["platform"],
        "source": old["source"],
        "images": images,
        "provenance": prov,
        "signing": {
            **old["signing"],
            "public_key_path": "release/v0.1.1/release-public-key.pem",
            "signing_config_path": "release/v0.1.1/signing-config-no-tlog.json",
            "signing_config_sha256": config_hash,
            "public_key_pem_sha256": pubkey["public_key_pem_sha256"],
            "public_key_fingerprint": pubkey["public_key_fingerprint"],
            "image_descriptors": True,
            "verify_command": "python scripts/public-release/signing/verify_public_release.py --repo-root . [--tars-dir <dir>] [--check-docker]",
            "note": "Detached offline cosign signatures over this public manifest and one descriptor per image, using the pinned release public key (same key as the original release; no rotation). No Rekor entry, no RFC3161 timestamp, no OIDC/Fulcio identity, no registry-attached signature. The two public Rekor entries 4577761248/4577762467 belong to a throwaway test key and are NOT release signatures.",
        },
        "public_bundle": public_bundle,
        "public_status": public_status,
    }
    # Normalise internal/local paths in inherited provenance to public references.
    manifest["source"]["files_list"] = "release/v0.1.1/source-files.sha256"
    manifest["source"]["git"]["note"] = (
        "Repository had no commits (unborn HEAD) and no remote CI runs at signing time; source state is identified solely by tree_sha256. "
        "Local audit reports are not part of the public bundle."
    )

    def clean_obj(obj):
        if isinstance(obj, dict):
            return {k: clean_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [clean_obj(v) for v in obj]
        if isinstance(obj, str):
            s = obj
            s = s.replace("artifacts/public-release-hardening/signing/sbom/final/container-base-", "release/v0.1.1/sbom/base/container-base-")
            s = s.replace("artifacts/public-release-hardening/signing/sbom/final/container-", "release/v0.1.1/sbom/container-")
            s = s.replace("artifacts/public-release-hardening/signing/sbom/final/container-base-", "release/v0.1.1/sbom/base/container-base-")
            if "artifacts/public-release-hardening/signing/sbom/repro/" in s:
                s = "reproducibility second-generation SBOM (not distributed; canonical hash recorded)"
            if "artifacts/public-release-hardening/" in s:
                s = s.replace("artifacts/public-release-hardening/", "(local release-engineer artifact, not distributed)/")
            if "reports/public-release-hardening/" in s:
                s = s.replace("reports/public-release-hardening/", "(local audit report, not distributed)/")
            s = s.replace(".tmp/", "(local temp, not distributed)/")
            return s
        return obj

    manifest = clean_obj(manifest)

    # Ensure no internal paths leaked into public manifest.
    text = json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    leak_tokens = ("artifacts/", ".tmp/", "reports/public-release-hardening", "reports/release-closure", "reports/pre-push-audit", "private-key", "passphrase")
    leaked = [token for token in leak_tokens if token in text]
    if leaked:
        def walk(obj, prefix=""):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    walk(v, f"{prefix}.{k}" if prefix else k)
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    walk(v, f"{prefix}[{i}]")
            elif isinstance(obj, str):
                for token in leak_tokens:
                    if token in obj:
                        print(f"LEAK {token} at {prefix}: {obj[:220]!r}", file=sys.stderr)
        walk(manifest)
        print("ERROR: internal path/token leaked into public manifest:", leaked, file=sys.stderr)
        return 3
    (out / "release-manifest.json").write_text(text, encoding="utf-8", newline="\n")
    shutil.copy2(OLD_PUBKEY, out / "release-public-key.pem")
    shutil.copy2(SIGNING_CONFIG, out / "signing-config-no-tlog.json")
    print(f"public manifest sha256={sha(out / 'release-manifest.json')} bytes={(out / 'release-manifest.json').stat().st_size}")
    print(f"source={manifest['source']['file_count']} files {manifest['source']['tree_sha256']}")
    print(f"notices={nsum['file_count']} files {nsum['tree_sha256']}")
    print("NOW sign: python scripts/public-release/signing/sign_release.py --manifest release/v0.1.1/release-manifest.json --descriptors yes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
