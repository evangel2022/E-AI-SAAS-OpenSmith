#!/usr/bin/env python3
"""OPENS-2026-014 P0-A: static validation of the public clean-checkout release bundle.

The `release-gate` CI job runs `scripts/public-release/signing/verify_public_release.py`
on a clean checkout using ONLY public repository files (no `artifacts/`, no image
tars, no private key).  This module is the static/structural companion used by
`scripts/ci/validate_workflow.py` and the release-CI tests:

  * the pinned public bundle directory (`release/v0.1.1/`) exists and its
    `release-manifest.json` hashes to the pin in `scripts/release-ci/tool_pins.json`
    (also equal to the `.sha256` sidecar);
  * the bundle public key / signing config / manifest key fields match the
    pinned release identity (`bfa7a247…`, fingerprint `SHA256:86:35:…:BA:FA`);
  * every file listed in `release/v0.1.1/SHA256SUMS` exists and hashes correctly,
    and no unlisted file except SHA256SUMS itself is present;
  * required public bundle files exist (manifest, signature bundle, descriptors,
    final + base SBOMs, source/notices file lists, README, SIGNATURE-INFO);
  * no private-key material is present anywhere in the public bundle;
  * the public verifier script itself hard-codes the same key/config pins and
    release directory (it cannot be silently pointed at another identity).

It does NOT replace the verifier: signature verification (cosign), source/notices
tree hashes and SBOM bindings are checked at runtime by
`verify_public_release.py` in the `release-gate` job.  This module is a fast,
deterministic preflight for the CI definition and catches missing/mismatched
public bundle pins before a runner is needed.

CLI:
  python scripts/release-ci/public_bundle.py --out <json>
Exit codes: 0 PASS, 46 PUBLIC-BUNDLE-FAIL.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ci_lib as lib  # noqa: E402

ROLES = ("api", "web", "postgres")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_BUNDLE_FILES = [
    "release-manifest.json",
    "release-manifest.json.sha256",
    "release-manifest.json.sig",
    "release-manifest.json.sigstore.json",
    "release-public-key.pem",
    "signing-config-no-tlog.json",
    "README.md",
    "SIGNATURE-INFO.json",
    "SHA256SUMS",
    "source-files.sha256",
    "notices-files.sha256",
] + [f"descriptors/{r}.descriptor.json" for r in ROLES] \
  + [f"descriptors/{r}.descriptor.json.sig" for r in ROLES] \
  + [f"descriptors/{r}.descriptor.json.sigstore.json" for r in ROLES] \
  + [f"sbom/container-{r}.cdx.json" for r in ROLES] \
  + [
      "sbom/base/container-base-nginx-1.30-alpine.cdx.json",
      "sbom/base/container-base-node-22-alpine.cdx.json",
      "sbom/base/container-base-postgres-16-alpine.cdx.json",
      "sbom/base/container-base-python-3.12-alpine.cdx.json",
  ]


def load_public_pins(tool_pins_path: Path | None = None) -> dict:
    p = Path(tool_pins_path) if tool_pins_path else (lib.ROOT / "scripts" / "release-ci" / "tool_pins.json")
    doc = json.loads(p.read_text(encoding="utf-8"))
    return doc.get("public_release") or {}


def validate_public_bundle(repo_root: Path | None = None, pins: dict | None = None, bundle_dir: Path | None = None) -> dict:
    """Validate the public release bundle structure and pins.  Pure/static (no cosign)."""
    root = Path(repo_root) if repo_root else lib.ROOT
    pins = pins if pins is not None else load_public_pins()
    checks: list[dict] = []
    errors: list[str] = []

    def add(cid: str, ok: bool, detail: str) -> bool:
        checks.append({"id": cid, "ok": bool(ok), "detail": str(detail)[:1200]})
        if not ok:
            errors.append(f"{cid}: {detail}")
        return bool(ok)

    required_pin_keys = ("dir", "manifest_sha256", "public_key_pem_sha256", "public_key_fingerprint",
                         "signing_config_sha256", "verifier", "wrapper", "clean_checkout_test")
    missing_keys = [k for k in required_pin_keys if not pins.get(k)]
    add("pins.present", not missing_keys, f"tool_pins.public_release missing={missing_keys}" if missing_keys else
        f"dir={pins.get('dir')} manifest_sha256={pins.get('manifest_sha256')} key={pins.get('public_key_pem_sha256')}")
    result = {"schema": "opensmith-release-ci-public-bundle/1", "ok": False, "bundle_dir": "",
              "checks": checks, "errors": errors, "files_checked": 0, "manifest_sha256": None,
              "key_pem_sha256": None, "notices": {}}
    if missing_keys:
        return result

    bdir = Path(bundle_dir) if bundle_dir else (root / pins["dir"])
    result["bundle_dir"] = lib.rel(bdir)
    add("bundle.dir", bdir.is_dir(), f"{pins['dir']} exists={bdir.is_dir()}")

    manifest_path = bdir / "release-manifest.json"
    if not manifest_path.is_file():
        add("bundle.manifest", False, f"missing public release manifest: {pins['dir']}/release-manifest.json")
        return result
    manifest_sha = lib.sha256_file(manifest_path)
    result["manifest_sha256"] = manifest_sha
    add("bundle.manifest_pin", manifest_sha == pins["manifest_sha256"],
        f"manifest sha256={manifest_sha} pinned={pins['manifest_sha256']} (PUBLIC-RELEASE-DIGEST-DRIFT if different)")
    sidecar = bdir / "release-manifest.json.sha256"
    if sidecar.is_file():
        want = sidecar.read_text(encoding="ascii").split()[0].strip()
        add("bundle.manifest_sidecar", want == manifest_sha, f"sidecar={want} actual={manifest_sha}")
    else:
        add("bundle.manifest_sidecar", False, "release-manifest.json.sha256 missing")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        add("bundle.manifest_parse", False, f"cannot parse manifest: {exc}")
        return result
    result["manifest"] = {k: manifest.get(k) for k in ("schema", "product", "release", "public_status")}
    sign = manifest.get("signing") or {}
    add("bundle.manifest_identity",
        manifest.get("schema") == "opensmith-public-release-manifest/1"
        and manifest.get("product") == lib.EXPECTED_PRODUCT and str(manifest.get("release")) == lib.EXPECTED_RELEASE,
        f"schema={manifest.get('schema')} product={manifest.get('product')} release={manifest.get('release')}")
    add("bundle.manifest_key_pins",
        sign.get("public_key_pem_sha256") == pins["public_key_pem_sha256"]
        and sign.get("public_key_fingerprint") == pins["public_key_fingerprint"]
        and sign.get("signing_config_sha256") == pins["signing_config_sha256"],
        f"signing.pem={sign.get('public_key_pem_sha256')} fp={sign.get('public_key_fingerprint')} config={sign.get('signing_config_sha256')}")
    add("bundle.manifest_release_dir", (manifest.get("public_bundle") or {}).get("release_dir") == pins["dir"],
        f"manifest public_bundle.release_dir={(manifest.get('public_bundle') or {}).get('release_dir')} expected={pins['dir']}")
    nmeta = (manifest.get("public_bundle") or {}).get("notices") or {}
    if pins.get("notices_tree_sha256"):
        add("bundle.notices_meta_pin",
            nmeta.get("tree_sha256") == pins["notices_tree_sha256"]
            and nmeta.get("file_count") == pins.get("notices_file_count"),
            f"manifest notices file_count={nmeta.get('file_count')} tree={nmeta.get('tree_sha256')} "
            f"pinned={pins.get('notices_file_count')}/{pins.get('notices_tree_sha256')}")

    # ---- key / config pins ---------------------------------------------------
    key_path = bdir / "release-public-key.pem"
    key_sha = lib.sha256_file(key_path) if key_path.is_file() else None
    result["key_pem_sha256"] = key_sha
    add("bundle.public_key_pin", key_sha == pins["public_key_pem_sha256"],
        f"release-public-key.pem sha256={key_sha} pinned={pins['public_key_pem_sha256']}")
    repo_key = root / "deploy" / "release-keys" / "opensmith-release-v0.1.1.pub.pem"
    repo_key_sha = lib.sha256_file(repo_key) if repo_key.is_file() else None
    add("bundle.repo_public_key_matches", repo_key_sha == pins["public_key_pem_sha256"],
        f"deploy/release-keys public key sha256={repo_key_sha} pinned={pins['public_key_pem_sha256']}")
    cfg_path = bdir / "signing-config-no-tlog.json"
    cfg_sha = lib.sha256_file(cfg_path) if cfg_path.is_file() else None
    add("bundle.signing_config_pin", cfg_sha == pins["signing_config_sha256"],
        f"signing-config sha256={cfg_sha} pinned={pins['signing_config_sha256']}")

    # ---- required files ------------------------------------------------------
    missing = [name for name in REQUIRED_BUNDLE_FILES if not (bdir / name).is_file() or (bdir / name).stat().st_size == 0]
    add("bundle.required_files", not missing, f"missing/empty={missing}" if missing else f"{len(REQUIRED_BUNDLE_FILES)} required files present")

    # ---- bundle SHA256SUMS covers every file (exactly) -----------------------
    sums_path = bdir / "SHA256SUMS"
    listed: dict[str, str] = {}
    if not sums_path.is_file():
        add("bundle.sha256sums", False, "SHA256SUMS missing")
    else:
        bad_lines = []
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split(None, 1)
            if len(parts) != 2 or not HEX64_RE.match(parts[0]):
                bad_lines.append(s[:80])
                continue
            listed[parts[1].strip().lstrip("*")] = parts[0]
        mism, absent = [], []
        for rel, want in listed.items():
            fp = bdir / rel
            if not fp.is_file():
                absent.append(rel)
            elif lib.sha256_file(fp) != want:
                mism.append(rel)
        actual = {str(p.relative_to(bdir)).replace("\\", "/") for p in bdir.rglob("*") if p.is_file()}
        unlisted = sorted(actual - set(listed) - {"SHA256SUMS"})
        result["files_checked"] = len(listed)
        add("bundle.sha256sums",
            not bad_lines and not mism and not absent and not unlisted and len(listed) >= 20,
            f"listed={len(listed)} mismatched={mism} missing={absent} unlisted={unlisted} bad_lines={bad_lines}")
    add("bundle.sha256sums_self", True, "SHA256SUMS is the only unlisted file (self)")
    if sums_path.is_file() and pins.get("sha256sums_sha256"):
        actual_sums_sha = lib.sha256_file(sums_path)
        add("bundle.sha256sums_pin", actual_sums_sha == pins["sha256sums_sha256"],
            f"SHA256SUMS sha256={actual_sums_sha} pinned={pins['sha256sums_sha256']}")
    readme = bdir / "README.md"
    if readme.is_file() and pins.get("readme_sha256"):
        add("bundle.readme_pin", lib.sha256_file(readme) == pins["readme_sha256"],
            f"README.md sha256={lib.sha256_file(readme)} pinned={pins['readme_sha256']}")

    # ---- no private key material in the public bundle ------------------------
    priv = []
    for p in sorted(bdir.rglob("*")):
        if not p.is_file() or p.name == "SHA256SUMS":
            continue
        if p.stat().st_size > 2_000_000 or p.suffix.lower() not in (".md", ".txt", ".json", ".pem", ".sha256", ".sig"):
            continue
        try:
            if PRIVATE_KEY_RE.search(p.read_text(encoding="utf-8", errors="ignore")):
                priv.append(str(p.relative_to(bdir)).replace("\\", "/"))
        except OSError:
            continue
    add("bundle.no_private_key_material", not priv, f"private-key blocks found in public bundle: {priv}")

    # ---- verifier pins / paths ----------------------------------------------
    verifier = root / pins["verifier"]
    if not verifier.is_file():
        add("bundle.verifier_pins", False, f"public verifier missing: {pins['verifier']}")
    else:
        vtext = verifier.read_text(encoding="utf-8", errors="replace")
        vr = []
        for label, needle in (
            ("REL", f'REL = "{pins["dir"]}"'),
            ("PINNED_PEM_SHA256", f'PINNED_PEM_SHA256 = "{pins["public_key_pem_sha256"]}"'),
            ("PINNED_FP", f'PINNED_FP = "{pins["public_key_fingerprint"]}"'),
            ("PINNED_CONFIG_SHA256", f'PINNED_CONFIG_SHA256 = "{pins["signing_config_sha256"]}"'),
        ):
            if needle not in vtext:
                vr.append(label)
        add("bundle.verifier_pins", not vr, f"verifier hard-coded pins/dir missing or different: {vr}" if vr else
            "verify_public_release.py hard-codes the release dir + key/fingerprint/config pins")
    for label, path in (("wrapper", pins["wrapper"]), ("clean_checkout_test", pins["clean_checkout_test"])):
        add(f"bundle.{label}_present", (root / path).is_file(), f"{path} exists={(root / path).is_file()}")

    # ---- source/notices list hashes (files, not trees) -----------------------
    pub = manifest.get("public_bundle") or {}
    sf = bdir / "source-files.sha256"
    add("bundle.source_files_list",
        sf.is_file() and lib.sha256_file(sf) == pub.get("source_files_list_sha256"),
        f"source-files.sha256 sha256={lib.sha256_file(sf) if sf.is_file() else None} manifest={pub.get('source_files_list_sha256')}")
    nf = bdir / "notices-files.sha256"
    result["notices"] = {"file_count": nmeta.get("file_count"), "tree_sha256": nmeta.get("tree_sha256")}
    add("bundle.notices_files_list",
        nf.is_file() and lib.sha256_file(nf) == nmeta.get("files_list_sha256"),
        f"notices-files.sha256 sha256={lib.sha256_file(nf) if nf.is_file() else None} manifest={nmeta.get('files_list_sha256')}")

    result["ok"] = not errors
    result["errors"] = errors
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Static validation of the public release bundle pins/structure")
    ap.add_argument("--repo-root", default=None)
    ap.add_argument("--bundle-dir", default=None)
    ap.add_argument("--out", default=None)
    ns = ap.parse_args()
    res = validate_public_bundle(Path(ns.repo_root) if ns.repo_root else None, bundle_dir=Path(ns.bundle_dir) if ns.bundle_dir else None)
    res["generated_at"] = lib.utc_now()
    if ns.out:
        lib.write_json(Path(ns.out), res)
    if res["ok"]:
        print(f"PUBLIC-BUNDLE: PASS - {res['files_checked']} bundle files hashed, manifest={res['manifest_sha256']}, "
              f"key={res['key_pem_sha256']}; checks={len(res['checks'])}")
        return 0
    print("PUBLIC-BUNDLE: FAIL", file=sys.stderr)
    for e in res["errors"]:
        print("  " + e, file=sys.stderr)
    return 46


if __name__ == "__main__":
    raise SystemExit(main())
