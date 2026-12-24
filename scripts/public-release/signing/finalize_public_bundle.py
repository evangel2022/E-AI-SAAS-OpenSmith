"""Sanitize public signing metadata and write release/v0.1.1/SHA256SUMS."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REL = ROOT / "release" / "v0.1.1"


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> int:
    info_p = REL / "SIGNATURE-INFO.json"
    if info_p.is_file():
        d = json.loads(info_p.read_text(encoding="utf-8"))
        # Never publish local key location details; keep only public-safe info.
        d["private_key"] = {
            "note": "The release private key is stored outside the repository in an ACL-protected local directory; it is never copied into the public bundle, Git, CI or reports. Only the public key is published.",
            "key_file_sha256_not_recorded": True,
        }
        d["public_key"].pop("path", None) if isinstance(d.get("public_key"), dict) else None
        info_p.write_text(json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    files = sorted(p for p in REL.rglob("*") if p.is_file() and p.name != "SHA256SUMS")
    lines = ["# OpenSmith v0.1.1 public release bundle — SHA-256 (relative to release/v0.1.1/)", ""]
    for p in files:
        lines.append(f"{sha(p)}  {p.relative_to(REL).as_posix()}")
    (REL / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"SHA256SUMS: {len(files)} files")
    # leak check across small public text files
    bad = []
    for p in REL.rglob("*"):
        if p.is_file() and p.stat().st_size < 200000:
            t = p.read_text(encoding="utf-8", errors="ignore")
            for tok in ("BEGIN PRIVATE KEY", "BEGIN EC PRIVATE KEY", ".tmp/release-keys", "items/release-keys"):
                if tok in t:
                    bad.append((p.relative_to(ROOT).as_posix(), tok))
    if bad:
        print("ERROR: sensitive token in public bundle:", bad)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
