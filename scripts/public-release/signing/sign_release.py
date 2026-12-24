#!/usr/bin/env python3
"""Sign the OpenSmith v0.1.1 release manifest (and per-image descriptors) offline.

Workflow (Sigstore cosign v3.1.7, local ECDSA P-256 key, offline signing config):

  1. `cosign sign-blob --signing-config <no-tlog.json> --key <priv> --bundle
     release-manifest.json.sigstore.json --yes release-manifest.json`
     -> Sigstore bundle containing ONLY the public key hint + message signature
        (no Rekor entry, no RFC3161 timestamp, no certificate).
  2. Extract the detached base64 signature from the bundle to
     `release-manifest.json.sig` (convenience; cosign v3 verifies via --bundle).
  3. Write `release-manifest.json.sha256` and `SIGNATURE-INFO.json` (hashes,
     timestamps, commands; no secrets).
  4. Derive one deterministic descriptor per image and sign each the same way.

The private key and passphrase are read from `.tmp/release-keys/` (never from
the repository, never printed, never written into artifacts).  The passphrase is
passed inside the WSL shell via `$(cat <passphrase-file>)`, not on a command
line, and never logged.

This script deliberately FAILS if the resulting bundle contains a transparency
log entry or an RFC3161 timestamp: this release is not authorized to publish
signature metadata to public logs, and the workflow must be offline.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402


def _sha512_b64(data: bytes) -> str:
    import hashlib

    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def sign_one(blob: Path, bundle: Path, sig: Path, root: Path, key: Path, passphrase: Path, signing_config: Path, public_key: Path, cosign_cmd):
    """Sign one blob offline; returns (bundle_obj, record)."""
    if blob.resolve() == bundle.resolve():
        raise ValueError("bundle path must differ from blob path")
    res = rl.run_cosign(
        [
            "sign-blob",
            "--signing-config",
            rl.cosign_arg_path(signing_config, root, cosign_cmd),
            "--key",
            rl.cosign_arg_path(key, root, cosign_cmd),
            "--bundle",
            rl.cosign_arg_path(bundle, root, cosign_cmd),
            "--yes",
            rl.cosign_arg_path(blob, root, cosign_cmd),
        ],
        root,
        cmd=cosign_cmd,
        passphrase_file=passphrase,
        timeout=120,
    )
    if not res["ok"] or not bundle.is_file():
        raise RuntimeError(f"cosign sign-blob failed for {blob}: rc={res['returncode']}\n{res['stderr'][-2000:]}")
    bundle_obj = json.loads(bundle.read_text(encoding="utf-8"))
    vm = bundle_obj.get("verificationMaterial") or {}
    ms = bundle_obj.get("messageSignature") or {}
    tlog = vm.get("tlogEntries") or []
    tsa = (vm.get("timestampVerificationData") or {}).get("rfc3161Timestamps") or []
    if tlog:
        raise RuntimeError(f"REFUSING: bundle {bundle} contains {len(tlog)} Rekor transparency-log entries; offline signing config was not honoured")
    if tsa:
        raise RuntimeError(f"REFUSING: bundle {bundle} contains {len(tsa)} RFC3161 timestamp(s); offline signing config was not honoured")
    if not ms.get("signature"):
        raise RuntimeError(f"REFUSING: bundle {bundle} has no messageSignature.signature")
    if vm.get("publicKey") is None:
        raise RuntimeError(f"REFUSING: bundle {bundle} has no verificationMaterial.publicKey (unexpected keyless bundle)")
    digest = ms.get("messageDigest") or {}
    if digest.get("algorithm") != "SHA2_256":
        raise RuntimeError(f"REFUSING: unexpected digest algorithm {digest.get('algorithm')}")
    want = _sha512_b64(blob.read_bytes())
    if digest.get("digest") != want:
        raise RuntimeError("REFUSING: bundle messageDigest does not match SHA-256 of signed blob")
    sig.write_text(ms["signature"] + "\n", encoding="ascii")
    return bundle_obj, {
        "blob": rl.repo_rel(blob, root),
        "blob_sha256": rl.sha256_file(blob),
        "blob_bytes": blob.stat().st_size,
        "bundle": rl.repo_rel(bundle, root),
        "bundle_sha256": rl.sha256_file(bundle),
        "bundle_bytes": bundle.stat().st_size,
        "sig": rl.repo_rel(sig, root),
        "sig_sha256": rl.sha256_file(sig),
        "sig_base64_bytes": len(ms["signature"]),
        "bundle_media_type": bundle_obj.get("mediaType"),
        "verification_material": sorted(vm.keys()),
        "tlog_entries": 0,
        "rfc3161_timestamps": 0,
        "public_key_hint": (vm.get("publicKey") or {}).get("hint"),
        "message_digest": digest.get("digest"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=str(HERE.parents[2]))
    ap.add_argument("--manifest", default=f"{rl.ARTIFACT_REL}/release/release-manifest.json")
    ap.add_argument("--public-key", default=rl.DEFAULT_PUBLIC_KEY)
    ap.add_argument("--signing-config", default=rl.DEFAULT_SIGNING_CONFIG)
    ap.add_argument("--key", default=".tmp/release-keys/release/opensmith-release-signing.key")
    ap.add_argument("--passphrase-file", default=".tmp/release-keys/release/passphrase.txt")
    ap.add_argument("--descriptors", choices=["auto", "yes", "no"], default="auto")
    ap.add_argument("--timestamp", default=None, help="ISO-8601 record timestamp (default: now, local with UTC offset)")
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    manifest_path = (root / args.manifest).resolve()
    pubkey_path = (root / args.public_key).resolve()
    sc_path = (root / args.signing_config).resolve()
    key_path = (root / args.key).resolve()
    pp_path = (root / args.passphrase_file).resolve()
    for label, p in (("manifest", manifest_path), ("public key", pubkey_path), ("signing config", sc_path)):
        if not p.is_file():
            print(f"ERROR: {label} not found: {p}", file=sys.stderr)
            return 2
    if not key_path.is_file():
        print(f"ERROR: private key not found: {key_path} (expected only in protected .tmp/release-keys/)", file=sys.stderr)
        return 2
    if not pp_path.is_file():
        print(f"ERROR: passphrase file not found: {pp_path}", file=sys.stderr)
        return 2

    cosign_cmd = rl.default_cosign_cmd(root)
    cosign = rl.cosign_version(root, cmd=cosign_cmd)
    if not cosign.get("ok"):
        print("ERROR: cosign not runnable", file=sys.stderr)
        return 2

    manifest = rl.load_json(manifest_path)
    manifest_sha = rl.sha256_file(manifest_path)
    keyinfo = rl.inspect_public_key(pubkey_path)
    signing = manifest.get("signing") or {}
    if signing.get("public_key_pem_sha256") != keyinfo["public_key_pem_sha256"]:
        print("ERROR: manifest signing.public_key_pem_sha256 does not match --public-key; refuse to sign", file=sys.stderr)
        return 3
    if signing.get("signing_config_sha256") != rl.sha256_file(sc_path):
        print("ERROR: manifest signing.signing_config_sha256 does not match --signing-config; refuse to sign", file=sys.stderr)
        return 3
    if signing.get("cosign", {}).get("version") != cosign.get("GitVersion"):
        print("ERROR: cosign version differs from the version bound in the manifest; rebuild manifest first", file=sys.stderr)
        return 3

    release_dir = manifest_path.parent
    now = args.timestamp or datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    # ---- manifest signature -------------------------------------------------
    bundle_path = release_dir / "release-manifest.json.sigstore.json"
    sig_path = release_dir / "release-manifest.json.sig"
    print("signing release manifest (offline cosign sign-blob)…")
    _, rec = sign_one(manifest_path, bundle_path, sig_path, root, key_path, pp_path, sc_path, pubkey_path, cosign_cmd)
    (release_dir / "release-manifest.json.sha256").write_text(
        f"{manifest_sha}  release-manifest.json\n", encoding="ascii", newline="\n"
    )

    # ---- per-image descriptors ---------------------------------------------
    records = {"release_manifest": rec}
    if args.descriptors != "no":
        desc_dir = release_dir / "descriptors"
        desc_dir.mkdir(parents=True, exist_ok=True)
        records["image_descriptors"] = {}
        for role, entry in manifest["images"].items():
            descriptor = {
                "schema": rl.IMAGE_DESCRIPTOR_SCHEMA,
                "product": manifest["product"],
                "release": manifest["release"],
                "release_date": manifest["release_date"],
                "role": role,
                "release_manifest_sha256": manifest_sha,
                "image": entry,
            }
            dpath = desc_dir / f"{role}.descriptor.json"
            rl.write_json(dpath, descriptor)
            print(f"signing {role} descriptor (offline cosign sign-blob)…")
            _, drec = sign_one(
                dpath,
                desc_dir / f"{role}.descriptor.json.sigstore.json",
                desc_dir / f"{role}.descriptor.json.sig",
                root,
                key_path,
                pp_path,
                sc_path,
                pubkey_path,
                cosign_cmd,
            )
            drec["role"] = role
            drec["image_tag"] = entry["tag"]
            drec["docker_image_id"] = entry["docker_image_id"]
            records["image_descriptors"][role] = drec

    # ---- local verification of every signature ------------------------------
    verifications = []
    for label, blob, bundle in [
        ("release-manifest", manifest_path, bundle_path),
        *[
            (
                f"image-descriptor:{role}",
                release_dir / "descriptors" / f"{role}.descriptor.json",
                release_dir / "descriptors" / f"{role}.descriptor.json.sigstore.json",
            )
            for role in records.get("image_descriptors", {})
        ],
    ]:
        v = rl.run_cosign(
            [
                "verify-blob",
                "--key",
                rl.cosign_arg_path(pubkey_path, root, cosign_cmd),
                "--rekor-threshold=0",
                "--bundle",
                rl.cosign_arg_path(bundle, root, cosign_cmd),
                rl.cosign_arg_path(blob, root, cosign_cmd),
            ],
            root,
            cmd=cosign_cmd,
            timeout=120,
        )
        verifications.append(
            {
                "label": label,
                "blob": rl.repo_rel(blob, root),
                "bundle": rl.repo_rel(bundle, root),
                "cosign_returncode": v["returncode"],
                "cosign_verified": v["ok"] and "Verified OK" in (v["stdout"] + v["stderr"]),
                "stdout": (v["stdout"] + v["stderr"]).strip()[-800:],
            }
        )
    if not all(v["cosign_verified"] for v in verifications):
        print("ERROR: post-sign verification failed", file=sys.stderr)
        for v in verifications:
            print(f"  {v['label']}: {v['stdout']}", file=sys.stderr)
        return 4

    # ---- copy public verification material into the release artifact dir ----
    (release_dir / "release-public-key.pem").write_bytes(pubkey_path.read_bytes())
    (release_dir / "signing-config-no-tlog.json").write_bytes(sc_path.read_bytes())

    info = {
        "schema": rl.SIGNATURE_SCHEMA,
        "signed_at": now,
        "product": manifest["product"],
        "release": manifest["release"],
        "scheme": "detached-sigstore-cosign-blob",
        "signing_mode": "local-key-offline",
        "cosign": {
            "version": cosign.get("GitVersion"),
            "git_commit": cosign.get("GitCommit"),
            "platform": cosign.get("Platform"),
        },
        "public_key": {
            "path": rl.repo_rel(pubkey_path, root),
            "copied_to": rl.repo_rel(release_dir / "release-public-key.pem", root),
            "pem_sha256": keyinfo["public_key_pem_sha256"],
            "spki_sha256": keyinfo["public_key_spki_sha256"],
            "fingerprint": keyinfo["public_key_fingerprint"],
        },
        "private_key": {
            "storage": "outside repository: .tmp/release-keys/release/ (NTFS ACL restricted to owner/SYSTEM/Administrators); passphrase in a separate file in the same protected directory; never copied into artifacts or reports",
            "key_file_sha256_not_recorded": True,
            "note": "The private key file hash is intentionally not recorded or logged; only the public key is published.",
        },
        "signing_config": {
            "path": rl.repo_rel(sc_path, root),
            "sha256": rl.sha256_file(sc_path),
            "content": json.loads(sc_path.read_text(encoding="utf-8")),
        },
        "offline_guarantees": {
            "rekor_transparency_log": False,
            "rfc3161_timestamp": False,
            "oidc_keyless": False,
            "registry_attached": False,
        },
        "signatures": records,
        "cosign_verify_results": verifications,
        "verification_command_template": "cosign verify-blob --key release-public-key.pem --rekor-threshold=0 --bundle <blob>.sigstore.json <blob>",
        "note": "All signatures are detached Sigstore bundles produced offline with a local ECDSA P-256 key. No transparency-log entry, trusted timestamp, OIDC identity or OCI registry attachment exists. Provenance fields in the manifest are signer-asserted build metadata, not an attested provenance statement.",
    }
    info_path = release_dir / "SIGNATURE-INFO.json"
    rl.write_json(info_path, info)
    print(f"wrote {rl.repo_rel(info_path, root)}")
    print("signatures verified locally:")
    for v in verifications:
        print(f"  {v['label']}: Verified OK ({rl.repo_rel(Path(root / v['bundle']), root)})")
    print(f"manifest sha256: {manifest_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
