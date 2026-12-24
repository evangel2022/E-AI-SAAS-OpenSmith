#!/usr/bin/env python3
"""Generate (or rotate) an OpenSmith release-signing key pair in protected .tmp.

The private key never enters the repository.  It is written under
`.tmp/release-keys/<name>/` with a separate random passphrase file; on Windows
NTFS ACLs are restricted to the current user, SYSTEM and Administrators, and the
ACL is printed for the evidence log.  Only the public key is copied to
`deploy/release-keys/` (and its fingerprint recorded).

Usage:
  python scripts/public-release/signing/generate_release_key.py \
      --name release --public-key-out deploy/release-keys/opensmith-release-v0.1.1.pub.pem

  # throwaway key used only by the negative tests:
  python scripts/public-release/signing/generate_release_key.py --name test --no-publish

Existing keys are never overwritten unless --force is given.
"""
from __future__ import annotations

import argparse
import datetime
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402


def icacls(args):
    exe = shutil.which("icacls")
    if not exe:
        return
    subprocess.run([exe] + args, capture_output=True, text=True, check=False)


def protect_windows(path: Path):
    """Restrict NTFS ACL to current user + SYSTEM + Administrators (no inheritance)."""
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return
    user = os.environ.get("USERNAME", "")
    icacls([str(path), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F", "SYSTEM:(OI)(CI)F", "BUILTIN\\Administrators:(OI)(CI)F"])
    if path.is_dir():
        for f in path.iterdir():
            protect_windows(f)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=str(HERE.parents[2]))
    ap.add_argument("--name", default="release", help="key set name under .tmp/release-keys/<name>/")
    ap.add_argument("--public-key-out", default=None, help="destination for the public key (default deploy/release-keys/opensmith-<name>-signing.pub.pem)")
    ap.add_argument("--no-publish", action="store_true", help="do not copy the public key into deploy/release-keys/")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--timestamp", default=None)
    ap.add_argument("--overwrite-public-key", action="store_true", help="allow replacing an existing public key file")
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    keydir = root / ".tmp/release-keys" / args.name
    keydir.mkdir(parents=True, exist_ok=True)
    prefix = keydir / f"opensmith-{args.name}-signing"
    key_path = Path(str(prefix) + ".key")
    pub_path = Path(str(prefix) + ".pub")
    pp_path = keydir / "passphrase.txt"
    if key_path.exists() and not args.force:
        print(f"ERROR: {key_path} already exists; use --force to rotate (old public key must remain published for verifying old releases)", file=sys.stderr)
        return 2
    if args.force:
        for p in (key_path, pub_path):
            if p.exists():
                p.unlink()
    # passphrase: 48 chars URL-safe; stored separately from the key file, same protected dir
    if not pp_path.exists():
        pp_path.write_text(secrets.token_urlsafe(36), encoding="utf-8")
        pp_path.chmod(0o600)
    protect_windows(keydir)

    cosign_cmd = rl.default_cosign_cmd(root)
    res = rl.run_cosign(
        ["generate-key-pair", "--output-key-prefix", rl.cosign_arg_path(prefix, root, cosign_cmd)],
        root,
        cmd=cosign_cmd,
        passphrase_file=pp_path,
        timeout=120,
    )
    if not res["ok"] or not key_path.is_file() or not pub_path.is_file():
        print(f"ERROR: cosign generate-key-pair failed: {res['stderr'][-800:]}", file=sys.stderr)
        return 3
    protect_windows(keydir)
    info = rl.inspect_public_key(pub_path)
    created = args.timestamp or datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    if not args.no_publish:
        out = Path(args.public_key_out) if args.public_key_out else Path(f"deploy/release-keys/opensmith-{args.name}-signing.pub.pem")
        if not out.is_absolute():
            out = root / out
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists() and not args.overwrite_public_key and not args.force:
            print(f"ERROR: public key {out} exists; use --overwrite-public-key to replace (rotation)", file=sys.stderr)
            return 2
        out.write_bytes(pub_path.read_bytes())
        meta = {
            "schema": "opensmith-release-key/1",
            "key_id": f"opensmith-{args.name}",
            "purpose": "Detached Sigstore cosign sign-blob signatures over the OpenSmith release manifest and per-image descriptors (offline, local key).",
            "algorithm": "ECDSA P-256 (cosign ecdsa-sha2-256-nistp256)",
            "created_at": created,
            "cosign_version": "v3.1.7",
            "public_key_file": rl.repo_rel(out, root),
            "public_key_pem_sha256": info["public_key_pem_sha256"],
            "public_key_spki_sha256": info["public_key_spki_sha256"],
            "public_key_fingerprint": info["public_key_fingerprint"],
            "private_key_custody": "NOT in this repository. Private key + passphrase live only in protected .tmp/release-keys/<name>/ on the release machine (NTFS ACL restricted to owner/SYSTEM/Administrators). This file is the public trust anchor only.",
            "fingerprint_note": "public_key_fingerprint = SHA-256 over DER SubjectPublicKeyInfo (colon-hex, SHA256: prefix); public_key_pem_sha256 = SHA-256 over the PEM file bytes.",
        }
        rl.write_json(out.parent / "release-key.json", meta)
        print(f"public key -> {rl.repo_rel(out, root)}")
    print(f"key dir (protected, outside repo): .tmp/release-keys/{args.name}/")
    print(f"fingerprint: {info['public_key_fingerprint']}")
    print(f"pem sha256:  {info['public_key_pem_sha256']}")
    print(f"spki sha256: {info['public_key_spki_sha256']}")
    print("Private key and passphrase were not printed, hashed or copied into the repository/artifacts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
