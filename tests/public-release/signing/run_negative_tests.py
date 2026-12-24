#!/usr/bin/env python3
"""Negative + positive tests for the OpenSmith v0.1.1 release verification gate.

Runs the real `scripts/public-release/signing/verify_release.py` against:
  * the real release bundle (positive control, when present);
  * a test-key-signed copy of the real manifest (positive control);
  * mutated bundles/manifests/tars/SBOMs/source/evidence/descriptors that MUST
    be rejected with a non-zero exit code and the expected failing check id.

Fixture signatures use a separate throwaway test key in
.tmp/release-keys/test/ (never the release private key).  The release key is
only used where a test needs to prove rejection (wrong key, tampered release
manifest/bundle).  Private keys never enter the repository or artifacts.

Outputs: <work-dir>/results.json + per-case verifier JSON.  Non-zero exit if any
case does not behave as expected.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT_DEFAULT = HERE.parents[2]
sys.path.insert(0, str(ROOT_DEFAULT / "scripts/public-release/signing"))
import release_lib as rl  # noqa: E402

RELEASE_KEY = ".tmp/release-keys/release/opensmith-release-signing.key"
RELEASE_PASS = ".tmp/release-keys/release/passphrase.txt"
TEST_KEY = ".tmp/release-keys/test/opensmith-test-signing.key"
TEST_PASS = ".tmp/release-keys/test/passphrase.txt"
TEST_PUB = ".tmp/release-keys/test/opensmith-test-signing.pub"
RELEASE_PUB = "deploy/release-keys/opensmith-release-v0.1.1.pub.pem"
SIGNING_CONFIG = "deploy/release-keys/signing-config-no-tlog.json"


def sha256_file(p: Path) -> str:
    return rl.sha256_file(p)


def offline_assert(bundle: Path):
    b = json.loads(bundle.read_text(encoding="utf-8"))
    vm = b.get("verificationMaterial") or {}
    tlog = len(vm.get("tlogEntries") or [])
    tsa = len((vm.get("timestampVerificationData") or {}).get("rfc3161Timestamps") or [])
    assert tlog == 0 and tsa == 0 and "certificate" not in vm and vm.get("publicKey") is not None, f"bundle not offline: tlog={tlog} tsa={tsa} keys={list(vm)}"


def cosign_sign(blob: Path, bundle: Path, root: Path, key_rel: str, pass_rel: str):
    res = rl.run_cosign(
        [
            "sign-blob",
            "--signing-config",
            SIGNING_CONFIG,
            "--key",
            key_rel,
            "--bundle",
            rl.cosign_arg_path(bundle, root, rl.default_cosign_cmd(root)),
            "--yes",
            rl.cosign_arg_path(blob, root, rl.default_cosign_cmd(root)),
        ],
        root,
        passphrase_file=(root / pass_rel).resolve(),
        timeout=120,
    )
    if not res["ok"] or not bundle.is_file():
        raise RuntimeError(f"cosign sign-blob failed for {blob}: {res['stderr'][-800:]}")
    offline_assert(bundle)


def apply_test_key(m: dict, root: Path):
    ti = rl.inspect_public_key(root / TEST_PUB)
    s = m["signing"]
    s["public_key_path"] = TEST_PUB
    s["public_key_pem_sha256"] = ti["public_key_pem_sha256"]
    s["public_key_spki_sha256"] = ti["public_key_spki_sha256"]
    s["public_key_fingerprint"] = ti["public_key_fingerprint"]
    s["image_descriptors"] = False
    return ti


def sign_fixture(m: dict, case_dir: Path, root: Path, name="release-manifest.json"):
    """Write manifest + sidecar + test-key bundle; return (manifest, bundle)."""
    case_dir.mkdir(parents=True, exist_ok=True)
    mp = case_dir / name
    rl.write_json(mp, m)
    bundle = case_dir / (name + ".sigstore.json")
    cosign_sign(mp, bundle, root, TEST_KEY, TEST_PASS)
    (case_dir / (name + ".sha256")).write_text(f"{sha256_file(mp)}  {name}\n", encoding="ascii")
    return mp, bundle


class Runner:
    def __init__(self, root: Path, work: Path, results_dir: Path):
        self.root = root
        self.work = work
        self.results_dir = results_dir
        self.py = sys.executable
        self.results = []
        self.release_manifest = root / rl.ARTIFACT_REL / "release/release-manifest.json"
        self.release_dir = self.release_manifest.parent
        self.real_manifest = rl.load_json(self.release_manifest)
        self.test_pub = TEST_PUB

    def verify(self, case_id, manifest, pubkey, *, bundle=None, extra=(), expect_pass=False):
        outdir = self.results_dir / case_id
        outdir.mkdir(parents=True, exist_ok=True)
        jout = outdir / "verifier-result.json"
        cmd = [
            self.py,
            str(self.root / "scripts/public-release/signing/verify_release.py"),
            "--repo-root",
            str(self.root),
            "--manifest",
            str(manifest),
            "--public-key",
            pubkey,
            "--json-out",
            str(jout),
            "--quiet",
        ]
        if bundle is not None:
            cmd += ["--bundle", str(bundle)]
        cmd += list(extra)
        t0 = time.time()
        import subprocess

        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        dur = round(time.time() - t0, 1)
        data = rl.load_json(jout) if jout.is_file() else {"result": "ERROR", "failures": [{"id": "verifier.no_output"}]}
        (outdir / "verifier.log").write_text((p.stdout or "") + "\n" + (p.stderr or ""), encoding="utf-8")
        failed_ids = [f["id"] for f in data.get("failures", [])]
        return {"exit": p.returncode, "result": data.get("result"), "failed_ids": failed_ids, "data": data, "duration": dur}

    def record(self, case_id, description, expected_failures, res, expect_pass=False):
        if expect_pass:
            passed = res["exit"] == 0 and res["result"] == "PASS"
            expectation = "PASS (exit 0)"
        else:
            passed = res["exit"] != 0 and res["result"] == "FAIL" and all(e in res["failed_ids"] for e in expected_failures)
            expectation = f"FAIL (exit != 0) with checks {expected_failures}"
        item = {
            "id": case_id,
            "description": description,
            "expectation": expectation,
            "actual_exit": res["exit"],
            "actual_result": res["result"],
            "failed_check_ids": res["failed_ids"],
            "expected_failures": expected_failures,
            "passed": passed,
            "duration_seconds": res["duration"],
        }
        self.results.append(item)
        print(f"[{'PASS' if passed else 'FAIL'}] {case_id}: exit={res['exit']} failed={res['failed_ids'][:6]}{'…' if len(res['failed_ids']) > 6 else ''}")
        return passed

    def fresh_fixture(self, case_dir_rel: str, mutate, sign=True):
        """Load the real manifest, mutate it, switch to test key, sign."""
        import copy

        m = copy.deepcopy(self.real_manifest)
        apply_test_key(m, self.root)
        mutate(m)
        case_dir = self.work / case_dir_rel
        if sign:
            mp, bp = sign_fixture(m, case_dir, self.root)
            return m, mp, bp, case_dir
        mp = case_dir / "release-manifest.json"
        case_dir.mkdir(parents=True, exist_ok=True)
        rl.write_json(mp, m)
        return m, mp, None, case_dir

    def run_all(self):
        root = self.root
        real_dir = self.release_dir
        rel_manifest_bytes = self.release_manifest.read_bytes()
        real_bundle = real_dir / "release-manifest.json.sigstore.json"

        # --- A. positive control: real release bundle -------------------------
        if real_bundle.is_file():
            res = self.verify("positive-real-release", self.release_manifest, RELEASE_PUB)
            self.record("positive-real-release", "Real release manifest + cosign bundle + release public key + real tars/SBOMs/source/evidence -> PASS", [], res, expect_pass=True)
        else:
            print("[SKIP] positive-real-release (no release bundle yet)")

        # --- B. positive control: test-key fixture ---------------------------
        m0, mp0, bp0, _ = self.fresh_fixture("fixtures/positive", lambda m: None)
        res = self.verify("positive-test-key-fixture", mp0, TEST_PUB)
        self.record("positive-test-key-fixture", "Manifest re-signed with the test key and verified with the test public key -> PASS (proves fixtures are otherwise valid)", [], res, expect_pass=True)

        # --- C. tampered release manifest (real signature) -------------------
        cdir = self.work / "tamper-manifest"
        if cdir.exists():
            shutil.rmtree(cdir)
        cdir.mkdir(parents=True)
        (cdir / "release-manifest.json").write_bytes(rel_manifest_bytes.replace(b'"release_date": "2026-12-24"', b'"release_date": "2026-12-25"', 1))
        shutil.copy2(real_bundle, cdir / "release-manifest.json.sigstore.json")
        if (real_dir / "descriptors").is_dir():
            shutil.copytree(real_dir / "descriptors", cdir / "descriptors")
        res = self.verify("tamper-manifest", cdir / "release-manifest.json", RELEASE_PUB)
        self.record("tamper-manifest", "Manifest body altered after signing (release_date changed); original bundle retained -> cosign signature verification fails", ["signature.manifest"], res)

        # --- D. tampered release signature bundle ----------------------------
        ddir = self.work / "tamper-bundle"
        if ddir.exists():
            shutil.rmtree(ddir)
        ddir.mkdir(parents=True)
        shutil.copy2(self.release_manifest, ddir / "release-manifest.json")
        b = json.loads(real_bundle.read_text(encoding="utf-8"))
        sig = b["messageSignature"]["signature"]
        b["messageSignature"]["signature"] = ("A" if sig[0] != "A" else "B") + sig[1:]
        (ddir / "release-manifest.json.sigstore.json").write_text(json.dumps(b), encoding="utf-8")
        res = self.verify("tamper-signature-bundle", ddir / "release-manifest.json", RELEASE_PUB)
        self.record("tamper-signature-bundle", "Signature bytes in the bundle altered -> cosign verification fails", ["signature.manifest"], res)

        # --- E. wrong public key ---------------------------------------------
        m1, mp1, bp1, _ = self.fresh_fixture("fixtures/wrong-key", lambda m: None)
        res = self.verify("wrong-public-key", mp1, RELEASE_PUB)
        self.record("wrong-public-key", "Manifest signed with test key but verified with the release public key -> signature fails", ["signature.manifest", "key.pin"], res)

        # --- F. out-of-band public key pin mismatch ---------------------------
        res = self.verify("expected-key-pin-mismatch", self.release_manifest, RELEASE_PUB, extra=["--expected-public-key-sha256", "0" * 64])
        self.record("expected-key-pin-mismatch", "Correct release key but --expected-public-key-sha256 pin is wrong -> key.pin fails", ["key.pin"], res)

        # --- G. tampered tar bytes --------------------------------------------
        tdir = self.work / "tamper-tar"
        if tdir.exists():
            shutil.rmtree(tdir)
        (tdir / "images").mkdir(parents=True)
        src_tar = root / self.real_manifest["images"]["web"]["tar"]["path"]
        dst_tar = tdir / "images/web.tar"
        shutil.copy2(src_tar, dst_tar)
        with open(dst_tar, "r+b") as fh:
            fh.seek(dst_tar.stat().st_size // 2)
            b0 = fh.read(1)
            fh.seek(-1, 1)
            fh.write(bytes([b0[0] ^ 0xFF]))
        tar_rel = rl.repo_rel(dst_tar, root)

        def mut_tar(m):
            m["images"]["web"]["tar"]["path"] = tar_rel

        m, mp, bp, _ = self.fresh_fixture("fixtures/tamper-tar", mut_tar)
        res = self.verify("tamper-tar", mp, TEST_PUB)
        self.record("tamper-tar", "One byte flipped in a copy of the web image tar; manifest still carries the signed SHA-256 -> image.web.tar fails", ["image.web.tar"], res)

        # --- H. tampered SBOM bytes (append whitespace) -----------------------
        sdir = self.work / "tamper-sbom"
        if sdir.exists():
            shutil.rmtree(sdir)
        sdir.mkdir(parents=True)
        src_sbom = root / self.real_manifest["images"]["api"]["sbom"]["path"]
        dst_sbom = sdir / "container-api.cdx.json"
        dst_sbom.write_bytes(src_sbom.read_bytes() + b"\n")
        sbom_rel = rl.repo_rel(dst_sbom, root)

        def mut_sbom(m):
            m["images"]["api"]["sbom"]["path"] = sbom_rel

        m, mp, bp, _ = self.fresh_fixture("fixtures/tamper-sbom", mut_sbom)
        res = self.verify("tamper-sbom-bytes", mp, TEST_PUB)
        self.record("tamper-sbom-bytes", "SBOM file content altered (whitespace appended), signed sha256 unchanged -> image.api.sbom fails", ["image.api.sbom"], res)

        # --- I. SBOM internal ImageID altered + manifest hash updated + re-signed ---
        idir = self.work / "sbom-imageid"
        if idir.exists():
            shutil.rmtree(idir)
        idir.mkdir(parents=True)
        doc = rl.load_json(src_sbom)
        props = doc["metadata"]["component"]["properties"]
        for pr in props:
            if pr.get("name") == "aquasecurity:trivy:ImageID":
                pr["value"] = "sha256:" + "0" * 64
        dst2 = idir / "container-api.cdx.json"
        rl.write_json(dst2, doc)
        rel2 = rl.repo_rel(dst2, root)
        cdx2 = rl.inspect_cdx(dst2)

        def mut_imageid(m):
            m["images"]["api"]["sbom"].update(
                {
                    "path": rel2,
                    "sha256": cdx2["sha256"],
                    "bytes": cdx2["bytes"],
                    "canonical_sha256": cdx2["canonical_sha256"],
                }
            )

        m, mp, bp, _ = self.fresh_fixture("fixtures/sbom-imageid", mut_imageid)
        res = self.verify("sbom-imageid-mismatch", mp, TEST_PUB)
        self.record("sbom-imageid-mismatch", "SBOM sha256/canonical updated and re-signed, but Trivy ImageID inside the SBOM was changed -> SBOM<->image digest binding fails", ["image.api.sbom.binding"], res)

        # --- J. SBOM swapped between images (web SBOM under api) + re-signed ---
        sswap = self.work / "sbom-swap"
        if sswap.exists():
            shutil.rmtree(sswap)
        sswap.mkdir(parents=True)
        web_sbom = root / self.real_manifest["images"]["web"]["sbom"]["path"]
        shutil.copy2(web_sbom, sswap / "container-api.cdx.json")
        swrel = rl.repo_rel(sswap / "container-api.cdx.json", root)
        cdxsw = rl.inspect_cdx(sswap / "container-api.cdx.json")

        def mut_swap(m):
            m["images"]["api"]["sbom"].update(
                {
                    "path": swrel,
                    "sha256": cdxsw["sha256"],
                    "bytes": cdxsw["bytes"],
                    "serial_number": cdxsw["serial_number"],
                    "metadata_timestamp": cdxsw["metadata_timestamp"],
                    "component_count": cdxsw["component_count"],
                    "trivy_image_id": cdxsw["trivy_image_id"],
                    "trivy_repo_tag": cdxsw["trivy_repo_tag"],
                    "trivy_reference": cdxsw["trivy_reference"],
                    "root_component_name": cdxsw["root_component_name"],
                    "canonical_sha256": cdxsw["canonical_sha256"],
                }
            )

        m, mp, bp, _ = self.fresh_fixture("fixtures/sbom-swap", mut_swap)
        res = self.verify("sbom-swap-images", mp, TEST_PUB)
        self.record("sbom-swap-images", "Web SBOM consistently substituted for api (hash, count, canonical updated and re-signed) -> SBOM<->image binding still fails on ImageID/RepoTag", ["image.api.sbom.binding"], res)

        # --- K. OCI config digest mismatch in manifest + re-signed ------------
        def mut_cfg(m):
            m["images"]["api"]["oci_config_digest"] = "sha256:" + "1" * 64

        m, mp, bp, _ = self.fresh_fixture("fixtures/oci-digest", mut_cfg)
        res = self.verify("oci-config-digest-mismatch", mp, TEST_PUB)
        self.record("oci-config-digest-mismatch", "Manifest OCI config digest altered (tar unchanged), re-signed -> tar binding + SBOM binding fail", ["image.api.tar.binding", "image.api.sbom.binding"], res)

        # --- L. docker image ID mismatch + re-signed --------------------------
        def mut_imgid(m):
            m["images"]["web"]["docker_image_id"] = "sha256:" + "2" * 64

        m, mp, bp, _ = self.fresh_fixture("fixtures/image-id", mut_imgid)
        res = self.verify("image-id-mismatch", mp, TEST_PUB)
        self.record("image-id-mismatch", "Manifest docker image ID altered (tar unchanged), re-signed -> image.web.tar.binding fails", ["image.web.tar.binding"], res)

        # --- M. missing SBOM file ---------------------------------------------
        def mut_missing(m):
            m["images"]["api"]["sbom"]["path"] = f"{rl.ARTIFACT_REL}/sbom/final/does-not-exist.cdx.json"

        m, mp, bp, _ = self.fresh_fixture("fixtures/missing-sbom", mut_missing)
        res = self.verify("missing-sbom", mp, TEST_PUB)
        self.record("missing-sbom", "Manifest points at a non-existent SBOM -> verification fails", ["image.api.sbom"], res)

        # --- N. tampered descriptor (real release descriptors) ----------------
        if (real_dir / "descriptors").is_dir():
            ndir = self.work / "tamper-descriptor"
            if ndir.exists():
                shutil.rmtree(ndir)
            shutil.copytree(real_dir, ndir)
            dp = ndir / "descriptors/web.descriptor.json"
            desc = rl.load_json(dp)
            desc["image"]["tag"] = "opensmith-web:EVIL"
            rl.write_json(dp, desc)
            res = self.verify("tamper-descriptor", ndir / "release-manifest.json", RELEASE_PUB)
            self.record("tamper-descriptor", "Per-image descriptor content altered but signature bundle unchanged -> descriptor content + signature checks fail", ["image.web.descriptor", "image.web.descriptor.signature"], res)

            # descriptor swap: api path gets web descriptor+bundle
            sdir2 = self.work / "swap-descriptor"
            if sdir2.exists():
                shutil.rmtree(sdir2)
            shutil.copytree(real_dir, sdir2)
            shutil.copy2(sdir2 / "descriptors/web.descriptor.json", sdir2 / "descriptors/api.descriptor.json")
            shutil.copy2(sdir2 / "descriptors/web.descriptor.json.sigstore.json", sdir2 / "descriptors/api.descriptor.json.sigstore.json")
            res = self.verify("swap-descriptor", sdir2 / "release-manifest.json", RELEASE_PUB)
            self.record("swap-descriptor", "Web descriptor+bundle swapped into the api descriptor path (signature is valid for the web descriptor) -> descriptor content-vs-manifest check fails", ["image.api.descriptor"], res)

        # --- O. source tree tamper --------------------------------------------
        sroot = self.work / "source-root"
        if sroot.exists():
            shutil.rmtree(sroot)
        for rel, fp in rl.collect_scope_files(root, rl.SOURCE_SCOPE):
            out = sroot / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, out)
        source_summary, _ = rl.tree_hash(sroot, rl.SOURCE_SCOPE)

        def mut_src(m):
            m["source"]["file_count"] = source_summary["file_count"]
            m["source"]["tree_sha256"] = source_summary["tree_sha256"]

        m, mp, bp, _ = self.fresh_fixture("fixtures/source-tamper", mut_src)
        res = self.verify("source-copy-positive", mp, TEST_PUB, extra=["--source-root", str(sroot)])
        self.record("source-copy-positive", "Positive control for source scope: pristine copy of image build inputs matches the signed source tree hash", [], res, expect_pass=True)
        with open(sroot / "backend/Dockerfile", "ab") as fh:
            fh.write(b"\n# tampered after signing\n")
        res = self.verify("source-tamper", mp, TEST_PUB, extra=["--source-root", str(sroot)])
        self.record("source-tamper", "One byte appended to backend/Dockerfile in the source tree -> source.tree fails", ["source.tree"], res)

        # --- P. evidence tree tamper ------------------------------------------
        eroot = self.work / "evidence-root"
        if eroot.exists():
            shutil.rmtree(eroot)
        ev_files = rl.collect_scope_files(root, rl.EVIDENCE_SCOPE)
        for rel, fp in ev_files:
            out = eroot / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, out)
        ev_summary, _ = rl.tree_hash(eroot, rl.EVIDENCE_SCOPE)
        evm_src = root / "reports/v0.1.1/EVIDENCE_MANIFEST.sha256"
        evm_bytes = evm_src.read_bytes()

        def mut_ev(m):
            m["evidence"]["file_count"] = ev_summary["file_count"]
            m["evidence"]["tree_sha256"] = ev_summary["tree_sha256"]

        m, mp, bp, _ = self.fresh_fixture("fixtures/evidence-tamper", mut_ev)
        res = self.verify("evidence-copy-positive", mp, TEST_PUB, extra=["--evidence-root", str(eroot)])
        self.record("evidence-copy-positive", "Positive control for evidence scope: pristine copy of reports/v0.1.1 matches the signed evidence tree hash", [], res, expect_pass=True)
        with open(eroot / "reports/v0.1.1/KNOWN_LIMITATIONS.md", "ab") as fh:
            fh.write(b"\n<!-- tampered after signing -->\n")
        res = self.verify("evidence-tamper", mp, TEST_PUB, extra=["--evidence-root", str(eroot)])
        self.record("evidence-tamper", "A v0.1.1 report in the evidence tree was modified after signing -> evidence.tree fails", ["evidence.tree"], res)
        # restore report, tamper EVIDENCE_MANIFEST.sha256 digest
        shutil.copy2(root / "reports/v0.1.1/KNOWN_LIMITATIONS.md", eroot / "reports/v0.1.1/KNOWN_LIMITATIONS.md")
        with open(eroot / "reports/v0.1.1/EVIDENCE_MANIFEST.sha256", "ab") as fh:
            fh.write(b"# tampered\n")
        res = self.verify("evidence-manifest-tamper", mp, TEST_PUB, extra=["--evidence-root", str(eroot)])
        self.record("evidence-manifest-tamper", "EVIDENCE_MANIFEST.sha256 altered after signing -> evidence.manifest + evidence.tree fail", ["evidence.manifest", "evidence.tree"], res)

        # --- Q. summary --------------------------------------------------------
        passed = sum(1 for r in self.results if r["passed"])
        total = len(self.results)
        summary = {
            "schema": "opensmith-signing-negative-tests/1",
            "run_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "repo_root": str(root),
            "release_manifest_sha256": sha256_file(self.release_manifest) if self.release_manifest.is_file() else None,
            "release_public_key_sha256": rl.sha256_file(root / RELEASE_PUB) if (root / RELEASE_PUB).is_file() else None,
            "test_public_key_sha256": rl.sha256_file(root / TEST_PUB) if (root / TEST_PUB).is_file() else None,
            "note": "Fixture manifests are re-signed with a separate throwaway test key under .tmp/release-keys/test/; the release private key is used only to sign the real release manifest. Negative cases prove the verifier fails closed on tampering even when signatures/hashes are updated consistently.",
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "all_passed": passed == total,
            "cases": self.results,
        }
        return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=str(ROOT_DEFAULT))
    ap.add_argument("--work-dir", default=None)
    ap.add_argument("--results-dir", default=None)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--keep-work", action="store_true")
    args = ap.parse_args()
    root = Path(args.repo_root).resolve()
    art = root / rl.ARTIFACT_REL
    work = Path(args.work_dir).resolve() if args.work_dir else art / "negative-tests" / "work"
    results_dir = Path(args.results_dir).resolve() if args.results_dir else art / "negative-tests" / "cases"
    out = Path(args.json_out).resolve() if args.json_out else art / "negative-tests" / "results.json"
    for rel in (RELEASE_KEY, RELEASE_PASS, TEST_KEY, TEST_PASS, TEST_PUB):
        if not (root / rel).is_file():
            print(f"ERROR: missing {rel}; generate the release/test keys first (scripts/public-release/signing/generate_release_key.ps1)", file=sys.stderr)
            return 2
    if not (root / SIGNING_CONFIG).is_file():
        print(f"ERROR: missing {SIGNING_CONFIG}", file=sys.stderr)
        return 2
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)
    r = Runner(root, work, results_dir)
    summary = r.run_all()
    rl.write_json(out, summary)
    print(f"\nnegative tests: {summary['passed']}/{summary['total']} passed; results -> {out}")
    if not args.keep_work:
        # large copies are not kept; per-case verifier JSON/logs remain in cases/
        shutil.rmtree(work, ignore_errors=True)
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
