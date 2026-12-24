"""Clean-checkout + negative tests for the public release verification bundle.

Creates an isolated 'clean checkout' copy under .tmp/op14-clean-checkout that
contains NO .tmp/, artifacts/, reports/, .env, node_modules or .venv, then runs
scripts/public-release/signing/verify_public_release.py against it. Positive
must pass (exit 0); every negative mutation must fail closed (non-zero).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import argparse
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EV = ROOT / "reports/pre-push-audit/OPENS-2026-014/evidence/signature/clean-checkout"
CLEAN = ROOT / ".tmp/op14-clean-checkout"
CASES = ROOT / ".tmp/op14-clean-cases"
VERIFIER = "scripts/public-release/signing/verify_public_release.py"

EXCLUDE_DIRS = {".git", ".tmp", "artifacts", "reports", "node_modules", ".venv", "__pycache__", ".pytest_cache", "dist", "coverage", "htmlcov", "playwright-report", "test-results", "blob-report", ".ruff_cache", ".mypy_cache", "screenshots"}
EXCLUDE_FILE_PATHS = {".env", "docs/PROJECT_RISKS.md", "docs/LICENSE_REVIEW.md", "sdks/VERIFICATION.md", "tests/e2e/CROSS_BROWSER.md", "tests/public-release/pentest/README.md", "tests/public-release/pentest/TEST_CASES.md", "scripts/release-ci/README.md", "deploy/tls/README.md"}
EXCLUDE_FILE_PARTS = ("/evidence/",)


def ignore(dirpath, names):
    out = []
    for n in names:
        if n in EXCLUDE_DIRS or n.endswith(".egg-info"):
            out.append(n)
        elif n.endswith((".pyc", ".log", ".tgz")) or n.startswith(".env.") and n != ".env.example":
            out.append(n)
    return out


def make_clean(use_candidate: bool = False) -> None:
    if CLEAN.exists():
        shutil.rmtree(CLEAN)
    CLEAN.mkdir(parents=True)
    cand = ROOT / "reports/pre-push-audit/OPENS-2026-014/INITIAL_COMMIT_CANDIDATE_MANIFEST.csv"
    if use_candidate and cand.is_file():
        with cand.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if row.get("commit_decision") != "INCLUDE":
                    continue
                rel = row["path"]
                src = ROOT / rel
                if not src.is_file():
                    continue
                dst = CLEAN / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        return
    top_dirs = [p for p in ROOT.iterdir() if p.is_dir() and p.name not in EXCLUDE_DIRS]
    top_files = [p for p in ROOT.iterdir() if p.is_file() and p.name not in EXCLUDE_FILES]
    # copy all top-level dirs, then remove excluded internal docs / egg-info / nested test output
    for d in top_dirs:
        shutil.copytree(d, CLEAN / d.name, ignore=ignore, symlinks=False)
    for f in top_files:
        if f.name in (".coverage",) or f.name.endswith(".log"):
            continue
        shutil.copy2(f, CLEAN / f.name)
    for keep in list(CLEAN.rglob("*")):
        rel = keep.relative_to(CLEAN).as_posix()
        if keep.is_file() and (rel in EXCLUDE_FILE_PATHS or any(part in ("/"+rel) for part in EXCLUDE_FILE_PARTS)):
            keep.unlink()


def run_verifier(repo: Path, out_json: Path) -> tuple[int, str]:
    env = dict(**__import__("os").environ)
    # tool-only dependency: cosign executable outside the checkout (no keys/evidence from .tmp)
    cosign = ROOT / ".tmp/public-release-tools/cosign"
    if cosign.is_file() and "OPENSMITH_COSIGN_CMD" not in env:
        env["OPENSMITH_COSIGN_CMD"] = "wsl -d Ubuntu-20.04 -e /mnt/e/AI-SAAS/OpenSmith/.tmp/public-release-tools/cosign"
    p = subprocess.run([sys.executable, str(CLEAN / VERIFIER), "--repo-root", str(repo), "--json-out", str(out_json)],
                       cwd=str(CLEAN), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    return p.returncode, p.stdout + p.stderr


def clone_case(name: str) -> Path:
    d = CASES / name
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(CLEAN, d)
    return d


def mutate_json(p: Path, fn) -> None:
    obj = json.loads(p.read_text(encoding="utf-8"))
    fn(obj)
    p.write_text(json.dumps(obj, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--use-candidate", action="store_true", help="build clean checkout from INITIAL_COMMIT_CANDIDATE_MANIFEST.csv INCLUDE rows")
    args = ap.parse_args()
    EV.mkdir(parents=True, exist_ok=True)
    CASES.mkdir(parents=True, exist_ok=True)
    make_clean(args.use_candidate)
    # Verify the clean checkout really lacks private/local material.
    forbidden = [p.name for p in (CLEAN / ".tmp", CLEAN / "artifacts", CLEAN / "reports", CLEAN / ".env") if p.exists()]
    files = [p for p in CLEAN.rglob("*") if p.is_file()]
    nfiles = len(files)
    size = sum(p.stat().st_size for p in files)
    priv_hits = []
    pattern_literal_files = []
    for p in files:
        if p.stat().st_size < 200000 and p.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml", ".py", ".sh", ".pem", ".env", ".example"):
            try:
                t = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            if "BEGIN PRIVATE KEY" in t or "BEGIN EC PRIVATE KEY" in t:
                if p.suffix.lower() == ".py":
                    pattern_literal_files.append(str(p.relative_to(CLEAN)))
                else:
                    priv_hits.append(str(p.relative_to(CLEAN)))
    tree = {"clean_root": str(CLEAN), "files": nfiles, "bytes": size, "forbidden_present": forbidden,
            "built_from_candidate_manifest": bool(args.use_candidate),
            "private_key_hits": priv_hits, "private_key_pattern_literals_in_python_source": pattern_literal_files,
            "contains_tmp_artifacts_reports": bool(forbidden)}
    (EV / "clean-checkout-tree.json").write_text(json.dumps(tree, indent=2), encoding="utf-8")

    results = []
    # ---- positive ----
    rc, log = run_verifier(CLEAN, EV / "positive.json")
    (EV / "positive.log").write_text(log, encoding="utf-8")
    results.append({"case": "positive_clean_checkout_no_tars_no_docker", "expected": "PASS", "exit_code": rc, "ok": rc == 0, "log": "positive.log"})
    print(f"positive exit={rc} (expect 0)")

    # ---- negative cases ----
    cases = []

    def add(name, expected_fail: bool = True):
        cases.append((name, expected_fail))

    add("missing_manifest"); add("missing_signature"); add("corrupt_signature"); add("wrong_public_key_test_identity")
    add("tampered_manifest_image_digest"); add("tampered_manifest_image_id"); add("tampered_sbom"); add("tampered_descriptor")
    add("missing_sbom"); add("missing_descriptor"); add("tampered_source"); add("tampered_notices")
    add("tlog_injection"); add("private_key_material_in_bundle")

    # real test-only public key (no private key needed for pin-mismatch test)
    test_pub = ROOT / ".tmp/release-keys/test/opensmith-test-signing.pub"
    for name, expected_fail in cases:
        d = clone_case(name)
        rel = d / "release/v0.1.1"
        note = ""
        if name == "missing_manifest":
            (rel / "release-manifest.json").unlink()
        elif name == "missing_signature":
            (rel / "release-manifest.json.sigstore.json").unlink()
        elif name == "corrupt_signature":
            mutate_json(rel / "release-manifest.json.sigstore.json", lambda o: o.setdefault("messageSignature", {}).__setitem__("signature", "AAAA" + o.get("messageSignature", {}).get("signature", "")[4:]))
        elif name == "wrong_public_key_test_identity":
            if test_pub.is_file():
                shutil.copy2(test_pub, rel / "release-public-key.pem")
                # also change the manifest's declared key hashes to the test key? leave pin checks to fail first
                note = "test public key impersonation; pinned release identity expected"
            else:
                note = "test public key missing; using invalid key"
                (rel / "release-public-key.pem").write_text("-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n")
        elif name == "tampered_manifest_image_digest":
            mutate_json(rel / "release-manifest.json", lambda o: o["images"]["api"].__setitem__("oci_config_digest", "sha256:" + "0" * 64))
        elif name == "tampered_manifest_image_id":
            mutate_json(rel / "release-manifest.json", lambda o: o["images"]["web"].__setitem__("docker_image_id", "sha256:" + "1" * 64))
        elif name == "tampered_sbom":
            p = rel / "sbom/container-api.cdx.json"
            p.write_bytes(p.read_bytes() + b" ")
        elif name == "tampered_descriptor":
            mutate_json(rel / "descriptors/api.descriptor.json", lambda o: o["image"].__setitem__("tag", "opensmith-api:9.9.9-tampered"))
        elif name == "missing_sbom":
            (rel / "sbom/container-web.cdx.json").unlink()
        elif name == "missing_descriptor":
            (rel / "descriptors/postgres.descriptor.json").unlink()
        elif name == "tampered_source":
            p = d / "backend/app/main.py"
            if p.is_file():
                p.write_bytes(p.read_bytes() + b"\n# tampered\n")
            else:
                (d / "backend/app/main.py").write_text("# tampered\n")
        elif name == "tampered_notices":
            p = d / "deploy/notices/README.md"
            if p.is_file():
                p.write_bytes(p.read_bytes() + b"\ntampered\n")
            else:
                p = d / "deploy/notices/LICENSE"
                p.write_bytes(p.read_bytes() + b"\ntampered\n")
        elif name == "tlog_injection":
            mutate_json(rel / "release-manifest.json.sigstore.json", lambda o: o.setdefault("verificationMaterial", {}).__setitem__("tlogEntries", [{"logIndex": 1, "kindVersion": {"kind": "hashedrekord"}}]))
        elif name == "private_key_material_in_bundle":
            (rel / "LEAKED-KEY.txt").write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
        out_json = EV / f"case-{name}.json"
        rc, log = run_verifier(d, out_json)
        (EV / f"case-{name}.log").write_text(log, encoding="utf-8")
        failed_checks = []
        try:
            j = json.loads(out_json.read_text(encoding="utf-8"))
            failed_checks = [c["check"] for c in j.get("checks", []) if not c["ok"]]
        except Exception:
            pass
        ok = (rc != 0) if expected_fail else (rc == 0)
        results.append({"case": name, "expected": "FAIL" if expected_fail else "PASS", "exit_code": rc, "ok": ok, "failed_checks": failed_checks[:6], "note": note, "log": f"case-{name}.log"})
        print(f"{name}: exit={rc} ok={ok} failed={failed_checks[:3]}")
        shutil.rmtree(d, ignore_errors=True)

    summary = {"task": "OPENS-2026-014", "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "clean_checkout": tree, "verifier": VERIFIER, "cosign_cmd_env": "WSL external cosign tool (not part of checkout)",
               "total": len(results), "passed": sum(1 for r in results if r["ok"]), "failed": sum(1 for r in results if not r["ok"]), "results": results}
    (EV / "results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"SUMMARY passed={summary['passed']}/{summary['total']} clean_files={nfiles}")
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
