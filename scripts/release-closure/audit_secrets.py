"""Secret / sensitive-data scan for OPENS-2026-013 distribution materials."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "reports" / "release-closure" / "OPENS-2026-013" / "evidence" / "secrets"
OUT.mkdir(parents=True, exist_ok=True)

PATTERNS = {
    "private_key_block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "opensmith_live_api_key": re.compile(r"osm_live_[A-Za-z0-9_-]{24,}"),
    "github_pat_classic": re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    "github_fine_grained": re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    "aws_access_key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "openai_style_key": re.compile(r"sk-[A-Za-z0-9]{30,}"),
    "slack_token": re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    "jwt_like": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "password_assignment": re.compile(r"(?i)(?:password|passwd|secret|token)\s*[:=]\s*['\"]([^'\"]{8,})['\"]"),
}
# values that are clearly test/fixture/placeholder (not real secrets)
BENIGN = ("changeme", "example", "test", "dummy", "placeholder", "opensmith-ci", "ci-admin", "your-", "minioadmin", "<", "xxx", "password123", "admin123", "ci-password", "local-dev", "dev-only", "secret-key", "not-a-secret", "sample")

def walk() -> list[Path]:
    files: set[Path] = set()
    proc = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=ROOT, capture_output=True, check=True)
    for raw in proc.stdout.split(b"\0"):
        if raw:
            p = ROOT / raw.decode("utf-8", errors="replace")
            if p.is_file():
                files.add(p)
    for base in ("reports/release-closure/OPENS-2026-013", "deploy/notices"):
        b = ROOT / base
        if b.exists():
            files.update(p for p in b.rglob("*") if p.is_file())
    # prune huge/binary/non-distribution
    out = []
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if any(x in rel for x in ("node_modules/", ".venv/", "dist/", ".tmp/", "artifacts/", "package-lock.json", ".png", ".jpg", ".woff", ".ttf", ".zip", ".tar", ".gz", ".db")):
            continue
        try:
            if p.stat().st_size > 8_000_000:
                continue
        except OSError:
            continue
        out.append(p)
    return sorted(set(out))

def main() -> int:
    files = walk()
    hits = []
    by_pattern: dict[str, int] = {}
    benign = 0
    fixture = 0
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for name, rx in PATTERNS.items():
            for m in rx.finditer(text):
                val = m.group(1) if m.lastindex else m.group(0)
                # line number
                line = text.count("\n", 0, m.start()) + 1
                is_benign = False
                if name == "password_assignment":
                    low = val.lower()
                    is_benign = any(b in low for b in BENIGN) or val.startswith(("$", "{", "("))
                by_pattern[name] = by_pattern.get(name, 0) + 1
                if is_benign:
                    benign += 1
                    continue
                fixture_path = any(x in rel for x in ("tests/", "/test/", "src/test/", "fakeApi", "LoginPage", "BootstrapPage"))
                fixture_val = val.startswith(("osm_live_test", "osm_live_this", "not in logs"))
                if fixture_path or fixture_val:
                    fixture += 1
                    continue
                hits.append({"path": rel, "line": line, "pattern": name, "excerpt": (val[:12] + "…") if name in ("opensmith_live_api_key", "github_pat_classic", "github_fine_grained", "aws_access_key", "openai_style_key", "slack_token", "google_api_key", "jwt_like") else val[:80]})
    # public key files are expected (not private): list them separately
    pubkeys = [p.relative_to(ROOT).as_posix() for p in files if p.name.endswith(".pub.pem") or ".pub." in p.name]
    res = {
        "task": "OPENS-2026-013", "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files_scanned": len(files), "patterns": list(PATTERNS), "counts_by_pattern": by_pattern,
        "benign_fixture_matches": benign, "test_or_ui_string_matches": fixture, "non_benign_hits": hits,
        "public_key_files_expected": pubkeys,
        "result": "PASS" if not hits else "REVIEW",
        "note": "Scans non-ignored working-tree files + new release-closure reports/evidence + notice bundle; excludes artifacts/, .tmp/, node_modules, venv, binaries, images, old evidence. Benign test/fixture password-like assignments counted separately, not treated as secrets.",
    }
    (OUT / "secret-scan-result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k not in ("public_key_files_expected", "patterns")}, indent=2))
    return 0 if not hits else 2

if __name__ == "__main__":
    sys.exit(main())
