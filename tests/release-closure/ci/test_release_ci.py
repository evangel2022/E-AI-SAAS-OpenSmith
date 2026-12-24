#!/usr/bin/env python3
"""Unit + negative-mutation tests for scripts/release-ci (OPENS-2026-013 B-10).

Self-contained: builds a tiny synthetic frozen-release fixture (tars, SBOMs,
manifest, lock, key-pin placeholders) in a temp dir and exercises the real gate
CLIs against it.  No Docker, cosign or Trivy binary is needed for these cases.
The real frozen evidence under artifacts/public-release-hardening/signing is
exercised by RealEvidenceTests when present (local host); it is skipped on a
clean CI checkout (artifacts/ is git-ignored) - documented in the audit report.

Run:
  python -m unittest discover -s tests/release-closure/ci -p "test_*.py" -v
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "release-ci"))
import release_ci_lib as lib  # noqa: E402
import public_bundle  # noqa: E402  (OPENS-2026-014 P0-A public clean-checkout bundle pins)

import yaml  # noqa: E402

SCRIPTS = ROOT / "scripts" / "release-ci"
REAL_EVIDENCE = ROOT / "artifacts" / "public-release-hardening" / "signing"
REAL_LOCK = ROOT / "deploy" / "images.public-release.lock"
REAL_PUBKEY = ROOT / "deploy" / "release-keys" / "opensmith-release-v0.1.1.pub.pem"
REAL_PUBLIC_BUNDLE = ROOT / "release" / "v0.1.1"
PUBLIC_PINS = json.loads((ROOT / "scripts" / "release-ci" / "tool_pins.json").read_text(encoding="utf-8")).get("public_release") or {}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def make_tar(path: Path, tag: str, image_id: str, config_digest: str, config_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = [{"Config": f"blobs/sha256/{config_digest.split(':', 1)[1]}", "RepoTags": [tag], "Layers": []}]
    index = {"schemaVersion": 2, "manifests": [{"digest": image_id, "mediaType": "application/vnd.oci.image.index.v1+json"}]}
    with tarfile.open(path, "w") as tf:
        for name, data in (
            ("manifest.json", json.dumps(manifest).encode()),
            ("index.json", json.dumps(index).encode()),
            (f"blobs/sha256/{config_digest.split(':', 1)[1]}", config_bytes),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            import io

            tf.addfile(info, io.BytesIO(data))


def make_cdx(tag: str, config_digest: str, root_name: str) -> dict:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.7",
        "serialNumber": "urn:uuid:00000000-0000-4000-8000-000000000001",
        "version": 1,
        "metadata": {
            "timestamp": "2026-12-24T00:00:00Z",
            "tools": {"components": [{"type": "application", "name": "trivy", "version": "0.77.0"}]},
            "component": {
                "type": "container",
                "name": root_name,
                "properties": [
                    {"name": "aquasecurity:trivy:ImageID", "value": config_digest},
                    {"name": "aquasecurity:trivy:RepoTag", "value": tag},
                    {"name": "aquasecurity:trivy:Reference", "value": tag},
                    {"name": "aquasecurity:trivy:SchemaVersion", "value": "2"},
                ],
            },
        },
        "components": [
            {"type": "library", "bom-ref": "pkg:apk/alpine/openssl@3.0.0", "name": "openssl", "version": "3.0.0", "purl": "pkg:apk/alpine/openssl@3.0.0"},
            {"type": "library", "bom-ref": "pkg:apk/alpine/busybox@1.38.0", "name": "busybox", "version": "1.38.0", "purl": "pkg:apk/alpine/busybox@1.38.0"},
        ],
        "dependencies": [
            {"ref": root_name, "dependsOn": ["pkg:apk/alpine/openssl@3.0.0", "pkg:apk/alpine/busybox@1.38.0"]},
            {"ref": "pkg:apk/alpine/openssl@3.0.0", "dependsOn": []},
            {"ref": "pkg:apk/alpine/busybox@1.38.0", "dependsOn": []},
        ],
    }


def build_fixture(tmp: Path) -> dict:
    """Create a minimal but structurally real frozen-release fixture."""
    ev = tmp / "evidence"
    real_lock = yaml.safe_load(REAL_LOCK.read_text(encoding="utf-8"))
    lock = copy.deepcopy(real_lock)
    lock["release_images"] = {}
    manifest = {
        "schema": "opensmith-release-manifest/1",
        "product": "OpenSmith",
        "release": "0.1.1",
        "images": {},
        "signing": {
            "public_key_pem_sha256": lib.EXPECTED_KEY_PEM_SHA256,
            "public_key_fingerprint": lib.EXPECTED_KEY_FINGERPRINT,
        },
    }
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        image_id = "sha256:" + sha256_bytes(f"image-id-{role}".encode())
        config_bytes = json.dumps({
            "architecture": "amd64", "os": "linux", "created": "2026-12-24T00:00:00Z",
            "config": {"Env": ["PATH=/usr/bin"]}, "rootfs": {"type": "layers", "diff_ids": []}, "history": [],
        }).encode()
        config_digest = "sha256:" + sha256_bytes(config_bytes)
        tar_path = ev / "images" / f"{tag.replace(':', '-')}.tar"
        make_tar(tar_path, tag, image_id, config_digest, config_bytes)
        tar_sha = lib.sha256_file(tar_path)
        root_name = f"/images/{tag}.tar"
        sbom_path = ev / "sbom" / "final" / f"container-{role}.cdx.json"
        write_json(sbom_path, make_cdx(tag, config_digest, root_name))
        cinfo = lib.rl.inspect_cdx(sbom_path)
        lock["release_images"][tag] = {
            "docker_image_id": image_id,
            "created_utc": "2026-12-24T00:00:00Z",
            "tar": str(tar_path),
            "tar_sha256": tar_sha,
            "build_recipe": f"fixture {role}",
            "base_image": "fixture-base@sha256:" + "0" * 64,
            "os": "fixture",
        }
        manifest["images"][role] = {
            "tag": tag, "repo_tags": [tag], "docker_image_id": image_id,
            "oci_config_digest": config_digest,
            "tar": {"path": str(tar_path), "sha256": tar_sha, "bytes": tar_path.stat().st_size},
            "sbom": {
                "path": str(sbom_path), "sha256": cinfo["sha256"], "bytes": cinfo["bytes"],
                "component_count": cinfo["component_count"], "canonical_sha256": cinfo["canonical_sha256"],
                "spec_version": cinfo["spec_version"], "trivy_image_id": cinfo["trivy_image_id"],
                "trivy_repo_tag": cinfo["trivy_repo_tag"], "trivy_reference": cinfo["trivy_reference"],
            },
        }
    lock_path = tmp / "images.public-release.lock"
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    # Evidence layout expected by check_frozen_evidence.py
    rel = ev / "release"
    rel.mkdir(parents=True, exist_ok=True)
    write_json(rel / "release-manifest.json", manifest)
    (rel / "release-manifest.json.sha256").write_text(f"{lib.sha256_file(rel / 'release-manifest.json')}  release-manifest.json\n", encoding="ascii")
    (rel / "release-manifest.json.sig").write_text("fixture-sig\n", encoding="ascii")
    (rel / "release-manifest.json.sigstore.json").write_text('{"fixture": true}\n', encoding="ascii")
    shutil.copyfile(REAL_PUBKEY, rel / "release-public-key.pem")
    desc = rel / "descriptors"
    desc.mkdir(parents=True, exist_ok=True)
    for role in ("api", "web", "postgres"):
        write_json(desc / f"{role}.descriptor.json", {"role": role})
        (desc / f"{role}.descriptor.json.sig").write_text("fixture-sig\n", encoding="ascii")
        (desc / f"{role}.descriptor.json.sigstore.json").write_text('{"fixture": true}\n', encoding="ascii")
    return {"evidence": ev, "lock": lock_path, "manifest": rel / "release-manifest.json"}


def make_reports(reports_dir: Path, manifest: dict, *, high_role: str | None = None, critical_role: str | None = None,
                 bad_binding_role: str | None = None) -> None:
    reports_dir.mkdir(parents=True, exist_ok=True)
    for role in ("api", "web", "postgres"):
        tag = lib.EXPECTED_TAGS[role]
        mrec = manifest["images"][role]
        vulns = []
        if role == high_role:
            vulns.append({"VulnerabilityID": "CVE-2026-0001", "PkgName": "openssl", "InstalledVersion": "3.0.0",
                          "FixedVersion": "3.0.1", "Severity": "HIGH", "Title": "fixture high"})
        if role == critical_role:
            vulns.append({"VulnerabilityID": "CVE-2026-0002", "PkgName": "busybox", "InstalledVersion": "1.38.0",
                          "FixedVersion": "", "Severity": "CRITICAL", "Title": "fixture critical"})
        image_id = mrec["oci_config_digest"]
        if role == bad_binding_role:
            image_id = "sha256:" + "f" * 64
        report = {
            "SchemaVersion": 2, "Trivy": {"Version": "0.77.0"}, "ArtifactName": mrec["tar"]["path"],
            "ArtifactType": "container_image",
            "Metadata": {"ImageID": image_id, "RepoTags": [tag], "Reference": tag, "RepoTagsRaw": [tag]},
            "Results": [{"Target": "fixture", "Vulnerabilities": vulns}] if vulns else [],
        }
        write_json(reports_dir / f"{role}.vuln.critical-high.json", report)


def build_public_bundle_fixture(tmp: Path) -> tuple[Path, Path, dict]:
    """Create a tiny self-consistent public clean-checkout bundle + verifier stub."""
    repo = tmp / "repo"
    bdir = repo / "release" / "v0.1.1"
    (bdir / "descriptors").mkdir(parents=True)
    (bdir / "sbom" / "base").mkdir(parents=True)
    (repo / "scripts" / "public-release" / "signing").mkdir(parents=True)
    (repo / "tests" / "pre-push-audit" / "signature").mkdir(parents=True)
    (repo / "deploy" / "release-keys").mkdir(parents=True)
    pins = copy.deepcopy(PUBLIC_PINS)

    shutil.copyfile(REAL_PUBKEY, bdir / "release-public-key.pem")
    shutil.copyfile(REAL_PUBKEY, repo / "deploy" / "release-keys" / "opensmith-release-v0.1.1.pub.pem")
    cfg_src = REAL_PUBLIC_BUNDLE / "signing-config-no-tlog.json"
    if cfg_src.is_file():
        shutil.copyfile(cfg_src, bdir / "signing-config-no-tlog.json")
    else:
        (bdir / "signing-config-no-tlog.json").write_text('{"rekorTlogConfig":{}}\n', encoding="utf-8")
        pins["signing_config_sha256"] = lib.sha256_file(bdir / "signing-config-no-tlog.json")
    (repo / "scripts" / "public-release" / "signing" / "verify_public_release.py").write_text(
        '"""stub public verifier for fixture tests"""\n'
        f'REL = "{pins["dir"]}"\n'
        f'PINNED_PEM_SHA256 = "{pins["public_key_pem_sha256"]}"\n'
        f'PINNED_FP = "{pins["public_key_fingerprint"]}"\n'
        f'PINNED_CONFIG_SHA256 = "{pins["signing_config_sha256"]}"\n',
        encoding="utf-8",
    )
    (repo / "scripts" / "public-release" / "signing" / "verify-public-release.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (repo / "tests" / "pre-push-audit" / "signature" / "test_public_release.py").write_text("# fixture stub\n", encoding="utf-8")

    (bdir / "README.md").write_text("# public release bundle fixture\n", encoding="utf-8")
    (bdir / "SIGNATURE-INFO.json").write_text('{"fixture": true}\n', encoding="utf-8")
    (bdir / "release-manifest.json.sig").write_text("fixture-sig\n", encoding="ascii")
    (bdir / "release-manifest.json.sigstore.json").write_text('{"fixture": true}\n', encoding="ascii")
    (bdir / "source-files.sha256").write_text("0" * 64 + "  backend/example.py\n", encoding="utf-8")
    (bdir / "notices-files.sha256").write_text("# fixture\n" + "0" * 64 + "  deploy/notices/README.md\n", encoding="utf-8")
    for role in ("api", "web", "postgres"):
        (bdir / "descriptors" / f"{role}.descriptor.json").write_text(json.dumps({"role": role}), encoding="utf-8")
        (bdir / "descriptors" / f"{role}.descriptor.json.sig").write_text("fixture-sig\n", encoding="ascii")
        (bdir / "descriptors" / f"{role}.descriptor.json.sigstore.json").write_text('{"fixture": true}\n', encoding="ascii")
        (bdir / "sbom" / f"container-{role}.cdx.json").write_text(json.dumps({"bomFormat": "CycloneDX", "role": role}), encoding="utf-8")
    for base in ("nginx-1.30-alpine", "node-22-alpine", "postgres-16-alpine", "python-3.12-alpine"):
        (bdir / "sbom" / "base" / f"container-base-{base}.cdx.json").write_text('{"bomFormat": "CycloneDX"}\n', encoding="utf-8")
    manifest = {
        "schema": "opensmith-public-release-manifest/1",
        "product": "OpenSmith",
        "release": "0.1.1",
        "signing": {
            "public_key_pem_sha256": pins["public_key_pem_sha256"],
            "public_key_fingerprint": pins["public_key_fingerprint"],
            "signing_config_sha256": pins["signing_config_sha256"],
        },
        "public_bundle": {
            "release_dir": pins["dir"],
            "verification_script": pins["verifier"],
            "source_files_list_sha256": lib.sha256_file(bdir / "source-files.sha256"),
            "notices": {
                "file_count": pins.get("notices_file_count", 462),
                "tree_sha256": pins.get("notices_tree_sha256", "0" * 64),
                "files_list_sha256": lib.sha256_file(bdir / "notices-files.sha256"),
            },
        },
        "public_status": {"public_release_go": "NO_GO"},
        "images": {},
    }
    (bdir / "release-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    man_sha = lib.sha256_file(bdir / "release-manifest.json")
    (bdir / "release-manifest.json.sha256").write_text(f"{man_sha}  release-manifest.json\n", encoding="ascii")
    lines = []
    for p in sorted(bdir.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS":
            lines.append(f"{lib.sha256_file(p)}  {str(p.relative_to(bdir)).replace(os.sep, '/')}")
    (bdir / "SHA256SUMS").write_text("# fixture\n" + "\n".join(lines) + "\n", encoding="utf-8")
    pins["manifest_sha256"] = man_sha
    pins["sha256sums_sha256"] = lib.sha256_file(bdir / "SHA256SUMS")
    pins["readme_sha256"] = lib.sha256_file(bdir / "README.md")
    return repo, bdir, pins


class PublicBundleTests(unittest.TestCase):
    """OPENS-2026-014 P0-A: static public-bundle pin/structure validation."""

    def _fixture(self):
        td = tempfile.TemporaryDirectory(prefix="opensmith-public-bundle-fixture-")
        self.addCleanup(td.cleanup)
        return build_public_bundle_fixture(Path(td.name))

    def test_public_bundle_fixture_pass(self):
        repo, bdir, pins = self._fixture()
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertTrue(pb["ok"], pb["errors"])
        self.assertEqual(pb["manifest_sha256"], pins["manifest_sha256"])
        self.assertEqual(pb["key_pem_sha256"], pins["public_key_pem_sha256"])
        self.assertGreaterEqual(pb["files_checked"], 20)

    def test_public_bundle_rejects_missing_manifest(self):
        repo, bdir, pins = self._fixture()
        (bdir / "release-manifest.json").unlink()
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.manifest" in e for e in pb["errors"]), pb["errors"])

    def test_public_bundle_rejects_tampered_manifest_and_wrong_pin(self):
        repo, bdir, pins = self._fixture()
        mp = bdir / "release-manifest.json"
        doc = json.loads(mp.read_text(encoding="utf-8"))
        doc["images"] = {"api": {"tag": "opensmith-api:0.1.1"}}
        mp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.manifest_pin" in e or "bundle.manifest_sidecar" in e for e in pb["errors"]), pb["errors"])
        # wrong pinned manifest digest on an otherwise intact fixture
        repo2, bdir2, pins2 = self._fixture()
        pins2 = copy.deepcopy(pins2)
        pins2["manifest_sha256"] = "0" * 64
        pb2 = public_bundle.validate_public_bundle(repo2, pins2)
        self.assertFalse(pb2["ok"])
        self.assertIn("PUBLIC-RELEASE-DIGEST-DRIFT", " ".join(pb2["errors"]))

    def test_public_bundle_rejects_wrong_public_key(self):
        repo, bdir, pins = self._fixture()
        (bdir / "release-public-key.pem").write_text("not the release public key\n", encoding="utf-8")
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.public_key_pin" in e for e in pb["errors"]), pb["errors"])

    def test_public_bundle_rejects_stale_sha256sums_and_private_material(self):
        repo, bdir, pins = self._fixture()
        readme = bdir / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "\nextra line not in SHA256SUMS\n", encoding="utf-8")
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.sha256sums" in e for e in pb["errors"]), pb["errors"])
        # private key material in the public bundle must be rejected
        repo2, bdir2, pins2 = self._fixture()
        (bdir2 / "README.md").write_text("# fixture\n-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n", encoding="utf-8")
        pb2 = public_bundle.validate_public_bundle(repo2, pins2)
        self.assertFalse(pb2["ok"])
        self.assertTrue(any("bundle.no_private_key_material" in e for e in pb2["errors"]), pb2["errors"])

    def test_public_bundle_rejects_missing_descriptor_and_verifier_pin_drift(self):
        repo, bdir, pins = self._fixture()
        (bdir / "descriptors" / "api.descriptor.json").unlink()
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.required_files" in e for e in pb["errors"]), pb["errors"])
        repo2, bdir2, pins2 = self._fixture()
        vp = repo2 / "scripts" / "public-release" / "signing" / "verify_public_release.py"
        vp.write_text(vp.read_text(encoding="utf-8").replace(pins2["public_key_pem_sha256"], "0" * 64), encoding="utf-8")
        pb2 = public_bundle.validate_public_bundle(repo2, pins2)
        self.assertFalse(pb2["ok"])
        self.assertTrue(any("bundle.verifier_pins" in e for e in pb2["errors"]), pb2["errors"])

    def test_public_bundle_rejects_manifest_pinned_key_mismatch(self):
        repo, bdir, pins = self._fixture()
        mp = bdir / "release-manifest.json"
        doc = json.loads(mp.read_text(encoding="utf-8"))
        doc["signing"]["public_key_fingerprint"] = "SHA256:" + "00:" * 31 + "00"
        mp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        pb = public_bundle.validate_public_bundle(repo, pins)
        self.assertFalse(pb["ok"])
        self.assertTrue(any("bundle.manifest_key_pins" in e for e in pb["errors"]), pb["errors"])

    @unittest.skipUnless((REAL_PUBLIC_BUNDLE / "release-manifest.json").is_file(), "public release bundle release/v0.1.1 not present")
    def test_real_public_bundle_is_pinned_and_self_consistent(self):
        pins = public_bundle.load_public_pins()
        pb = public_bundle.validate_public_bundle(ROOT, pins)
        self.assertTrue(pb["ok"], pb["errors"])
        self.assertEqual(pb["manifest_sha256"], pins["manifest_sha256"])
        self.assertEqual(pb["key_pem_sha256"], pins["public_key_pem_sha256"])
        self.assertGreaterEqual(pb["files_checked"], 26)


class FixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="opensmith-release-ci-fixture-")
        cls.tmp = Path(cls._tmp.name)
        cls.fx = build_fixture(cls.tmp)
        cls.ev = cls.fx["evidence"]
        cls.lock = cls.fx["lock"]
        cls.manifest = json.loads(cls.fx["manifest"].read_text(encoding="utf-8"))
        cls.lock_doc = yaml.safe_load(cls.lock.read_text(encoding="utf-8"))
        cls.out = cls.tmp / "out"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    # ---------------- helpers ----------------
    def mutate_file(self, path: Path, transform) -> None:
        original = path.read_text(encoding="utf-8")
        try:
            path.write_text(transform(original), encoding="utf-8")
            yield
        finally:
            path.write_text(original, encoding="utf-8")

    # ---------------- frozen evidence precondition ----------------
    def test_frozen_evidence_pass(self):
        p = run_script("check_frozen_evidence.py", "--evidence-root", str(self.ev), "--out", str(self.out / "ev-pass.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("FROZEN-EVIDENCE: PASS", p.stdout)

    def test_frozen_evidence_missing_is_fail_closed_exit3(self):
        empty = self.tmp / "empty-evidence"
        empty.mkdir(exist_ok=True)
        p = run_script("check_frozen_evidence.py", "--evidence-root", str(empty), "--out", str(self.out / "ev-missing.json"))
        self.assertEqual(p.returncode, lib.EXIT["EVIDENCE_MISSING"], p.stderr)
        self.assertIn("EVIDENCE-MISSING", p.stderr)

    # ---------------- lock consistency ----------------
    def test_lock_consistency_pass(self):
        p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--out", str(self.out / "lock-pass.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("LOCK-CONSISTENCY: PASS", p.stdout)

    def test_lock_consistency_expected_lock_sha_pin(self):
        good = lib.sha256_file(self.lock)
        p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--expected-lock-sha256", good, "--out", str(self.out / "lock-sha-good.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--expected-lock-sha256", "0" * 64, "--out", str(self.out / "lock-sha-bad.json"))
        self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
        self.assertIn("LOCK-DIGEST-DRIFT", p.stderr)

    def test_lock_consistency_rejects_wrong_digest_and_stale_tag(self):
        # (a) wrong lock docker image ID
        orig = self.lock.read_text(encoding="utf-8")
        try:
            doc = yaml.safe_load(orig)
            tag = lib.EXPECTED_TAGS["api"]
            doc["release_images"][tag]["docker_image_id"] = "sha256:" + "a" * 64
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--out", str(self.out / "lock-bad-id.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("tar.binding", p.stderr)
            # (b) stale old non-public tag added to the lock
            doc = yaml.safe_load(orig)
            doc["release_images"]["opensmith-api:0.1.1"] = copy.deepcopy(doc["release_images"][tag])
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--out", str(self.out / "lock-stale-tag.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("opensmith-api:0.1.1", p.stderr)
            # (c) stale tar sha256 in the lock
            doc = yaml.safe_load(orig)
            doc["release_images"][tag]["tar_sha256"] = "b" * 64
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--out", str(self.out / "lock-bad-tar.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("tar.sha256", p.stderr)
        finally:
            self.lock.write_text(orig, encoding="utf-8")

    def test_lock_consistency_rejects_manifest_and_sbom_tamper(self):
        api_sbom = self.ev / "sbom" / "final" / "container-api.cdx.json"
        orig = api_sbom.read_text(encoding="utf-8")
        try:
            # SBOM ImageID tampered
            doc = json.loads(orig)
            for prop in doc["metadata"]["component"]["properties"]:
                if prop["name"] == "aquasecurity:trivy:ImageID":
                    prop["value"] = "sha256:" + "c" * 64
            api_sbom.write_text(json.dumps(doc), encoding="utf-8")
            p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--out", str(self.out / "lock-bad-sbom-id.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("sbom.binding", p.stderr)
        finally:
            api_sbom.write_text(orig, encoding="utf-8")
        manifest_path = self.fx["manifest"]
        orig_m = manifest_path.read_text(encoding="utf-8")
        try:
            doc = json.loads(orig_m)
            doc["images"]["api"]["docker_image_id"] = "sha256:" + "d" * 64
            manifest_path.write_text(json.dumps(doc), encoding="utf-8")
            p = run_script("check_release_lock.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--out", str(self.out / "lock-bad-manifest.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("tar.binding", p.stderr)
        finally:
            manifest_path.write_text(orig_m, encoding="utf-8")

    # ---------------- build inputs ----------------
    def test_build_inputs_pass_and_mutations(self):
        p = run_script("check_build_inputs.py", "--lock", str(self.lock), "--out", str(self.out / "bi-pass.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("BUILD-INPUTS: PASS", p.stdout)
        orig = self.lock.read_text(encoding="utf-8")
        try:
            doc = yaml.safe_load(orig)
            doc["build_input_sha256"]["docker-compose.yml"] = "e" * 64
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            p = run_script("check_build_inputs.py", "--lock", str(self.lock), "--out", str(self.out / "bi-drift.json"))
            self.assertEqual(p.returncode, lib.EXIT["BUILD_INPUT_DRIFT"], p.stderr)
            self.assertIn("BUILD-INPUT-DRIFT", p.stderr)
            p = run_script("check_build_inputs.py", "--lock", str(self.lock), "--expected-lock-sha256", "0" * 64,
                           "--out", str(self.out / "bi-lock-sha.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("LOCK-DIGEST-DRIFT", p.stderr)
        finally:
            self.lock.write_text(orig, encoding="utf-8")

    def test_expected_base_images_from_frozen_lock(self):
        real_lock = yaml.safe_load(REAL_LOCK.read_text(encoding="utf-8"))
        bases = lib.expected_base_images(real_lock)
        by_kind = {(b["role"], b["kind"]): b for b in bases}
        self.assertEqual(by_kind[("api", "runtime_base")]["expected_id"], "sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc")
        self.assertEqual(by_kind[("web", "runtime_base")]["expected_id"], "sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce")
        self.assertEqual(by_kind[("postgres", "runtime_base")]["expected_id"], "sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93")
        self.assertEqual(by_kind[("web", "build_stage_base")]["expected_id"], "sha256:fe4f6d74e20370acb04ad889077d14d0f64a9c8ea6a42bc60cddf1e844699914")
        self.assertEqual(by_kind[("web", "build_stage_base")]["ref"], "node:22-alpine")

    def test_validate_lock_rejects_stale_tags_directly(self):
        doc = copy.deepcopy(self.lock_doc)
        doc["release_images"]["opensmith-web:0.1.1"] = copy.deepcopy(doc["release_images"][lib.EXPECTED_TAGS["web"]])
        errs = lib.validate_lock(doc)
        self.assertTrue(any("old/non-public tags" in e for e in errs), errs)
        doc = copy.deepcopy(self.lock_doc)
        doc["freeze_status"] = "DRAFT"
        self.assertTrue(any("freeze_status" in e for e in lib.validate_lock(doc)))

    # ---------------- rebuild digest drift gate ----------------
    def _snapshot(self) -> dict:
        return {role: {"tag": lib.EXPECTED_TAGS[role], "docker_image_id": rec["docker_image_id"],
                       "tar_sha256": rec["tar_sha256"], "tar_size": 100 + i}
                for i, (role, rec) in enumerate(lib.images_by_role(self.lock_doc).items())}

    def test_digest_drift_snapshot_pass(self):
        snap = self.tmp / "snapshot-ok.json"
        write_json(snap, self._snapshot())
        p = run_script("check_digest_drift.py", "--lock", str(self.lock), "--actual-json", str(snap),
                       "--out", str(self.out / "drift-pass.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("DIGEST-DRIFT: PASS", p.stdout)

    def test_digest_drift_rejects_wrong_image_id_tar_hash_missing_role(self):
        cases = []
        s = self._snapshot()
        s["api"]["docker_image_id"] = "sha256:" + "9" * 64
        cases.append(("wrong image id", s))
        s = self._snapshot()
        s["web"]["tar_sha256"] = "8" * 64
        cases.append(("wrong tar sha256", s))
        s = self._snapshot()
        del s["postgres"]
        cases.append(("missing rebuilt image", s))
        s = self._snapshot()
        s["postgres"]["tag"] = "opensmith-postgres:0.1.1"
        cases.append(("wrong tag", s))
        for i, (label, snap) in enumerate(cases):
            pth = self.tmp / f"snapshot-bad-{i}.json"
            write_json(pth, snap)
            p = run_script("check_digest_drift.py", "--lock", str(self.lock), "--actual-json", str(pth),
                           "--out", str(self.out / f"drift-bad-{i}.json"))
            self.assertEqual(p.returncode, lib.EXIT["DIGEST_DRIFT"], f"{label}: {p.stderr}")
            self.assertIn("DIGEST-DRIFT", p.stderr, label)
            self.assertIn("authorized re-freeze", p.stderr.lower(), label)
        # stale lock (old tag) => rejected before any comparison
        orig = self.lock.read_text(encoding="utf-8")
        try:
            doc = yaml.safe_load(orig)
            doc["release_images"]["opensmith-api:0.1.1"] = copy.deepcopy(doc["release_images"][lib.EXPECTED_TAGS["api"]])
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            pth = self.tmp / "snapshot-ok2.json"
            write_json(pth, self._snapshot())
            p = run_script("check_digest_drift.py", "--lock", str(self.lock), "--actual-json", str(pth),
                           "--out", str(self.out / "drift-stale-lock.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"])
            self.assertIn("opensmith-api:0.1.1", p.stderr)
        finally:
            self.lock.write_text(orig, encoding="utf-8")

    # ---------------- Trivy vulnerability gate ----------------
    def _run_trivy_gate(self, reports: Path, out: Path, *extra: str):
        return run_script("trivy_gate.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                          "--reports-dir", str(reports), "--expected-trivy-version", "0.77.0",
                          "--out", str(out), *extra)

    def test_trivy_gate_clean_passes(self):
        reports = self.tmp / "reports-clean"
        make_reports(reports, self.manifest)
        p = self._run_trivy_gate(reports, self.out / "trivy-clean.json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("TRIVY-GATE: PASS", p.stdout)

    def test_trivy_gate_fails_on_high_and_critical(self):
        for sev, kw in (("HIGH", "high_role"), ("CRITICAL", "critical_role")):
            reports = self.tmp / f"reports-{sev}"
            make_reports(reports, self.manifest, **{kw: "web"})
            p = self._run_trivy_gate(reports, self.out / f"trivy-{sev}.json")
            self.assertEqual(p.returncode, lib.EXIT["VULN_GATE_FAIL"], f"{sev}: {p.stderr}")
            self.assertIn("VULN-GATE-FAIL", p.stderr)
            self.assertIn(f"CRITICAL={1 if sev == 'CRITICAL' else 0}", p.stderr)
            self.assertIn(f"HIGH={1 if sev == 'HIGH' else 0}", p.stderr)
        # medium/low only => NOT part of the CRITICAL/HIGH gate
        reports = self.tmp / "reports-medium"
        make_reports(reports, self.manifest)
        rp = reports / "api.vuln.critical-high.json"
        doc = json.loads(rp.read_text(encoding="utf-8"))
        doc["Results"] = [{"Target": "fixture", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-2026-9999", "PkgName": "x", "Severity": "MEDIUM"},
            {"VulnerabilityID": "CVE-2026-9998", "PkgName": "y", "Severity": "LOW"},
        ]}]
        rp.write_text(json.dumps(doc), encoding="utf-8")
        p = self._run_trivy_gate(reports, self.out / "trivy-medium.json")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_trivy_gate_rejects_report_not_bound_to_frozen_image(self):
        reports = self.tmp / "reports-bad-binding"
        make_reports(reports, self.manifest, bad_binding_role="api")
        p = self._run_trivy_gate(reports, self.out / "trivy-bad-binding.json")
        self.assertEqual(p.returncode, lib.EXIT["TRIVY_BINDING_FAIL"], p.stderr)
        self.assertIn("TRIVY-BINDING-FAIL", p.stderr)

    def test_trivy_gate_rejects_missing_report(self):
        reports = self.tmp / "reports-missing"
        make_reports(reports, self.manifest)
        (reports / "postgres.vuln.critical-high.json").unlink()
        p = self._run_trivy_gate(reports, self.out / "trivy-missing.json")
        self.assertEqual(p.returncode, lib.EXIT["TRIVY_EXEC_FAIL"], p.stderr)

    def test_trivy_gate_rejects_wrong_tool_version(self):
        reports = self.tmp / "reports-old-tool"
        make_reports(reports, self.manifest)
        p = run_script("trivy_gate.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--reports-dir", str(reports), "--expected-trivy-version", "0.76.0",
                       "--out", str(self.out / "trivy-old-tool.json"))
        self.assertEqual(p.returncode, lib.EXIT["TRIVY_BINDING_FAIL"], p.stderr)

    # ---------------- SBOM <-> image digest binding ----------------
    def test_sbom_binding_pass_on_fixture(self):
        p = run_script("verify_sbom_binding.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--sbom-dir", str(self.ev / "sbom" / "final"), "--out", str(self.out / "sbom-pass.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("SBOM-BINDING: PASS", p.stdout)

    def test_sbom_binding_rejects_tampered_imageid_repotag_and_extra(self):
        sbom = self.ev / "sbom" / "final" / "container-web.cdx.json"
        orig = sbom.read_text(encoding="utf-8")
        try:
            doc = json.loads(orig)
            for prop in doc["metadata"]["component"]["properties"]:
                if prop["name"] == "aquasecurity:trivy:ImageID":
                    prop["value"] = "sha256:" + "7" * 64
            sbom.write_text(json.dumps(doc), encoding="utf-8")
            p = run_script("verify_sbom_binding.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--sbom-dir", str(self.ev / "sbom" / "final"), "--out", str(self.out / "sbom-bad-id.json"))
            self.assertEqual(p.returncode, lib.EXIT["SBOM_BINDING_FAIL"], p.stderr)
            self.assertIn("sbom.web.imageid", p.stderr)
        finally:
            sbom.write_text(orig, encoding="utf-8")
        try:
            doc = json.loads(orig)
            for prop in doc["metadata"]["component"]["properties"]:
                if prop["name"] == "aquasecurity:trivy:RepoTag":
                    prop["value"] = "opensmith-web:0.1.1"
            sbom.write_text(json.dumps(doc), encoding="utf-8")
            p = run_script("verify_sbom_binding.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                           "--sbom-dir", str(self.ev / "sbom" / "final"), "--out", str(self.out / "sbom-bad-tag.json"))
            self.assertEqual(p.returncode, lib.EXIT["SBOM_BINDING_FAIL"], p.stderr)
            self.assertIn("sbom.web.repotag", p.stderr)
        finally:
            sbom.write_text(orig, encoding="utf-8")
        # a directory containing an extra image SBOM is ignored; a missing role is rejected
        only = self.tmp / "sbom-only-two"
        only.mkdir(exist_ok=True)
        for role in ("api", "web"):
            shutil.copyfile(self.ev / "sbom" / "final" / f"container-{role}.cdx.json", only / f"container-{role}.cdx.json")
        p = run_script("verify_sbom_binding.py", "--lock", str(self.lock), "--evidence-root", str(self.ev),
                       "--sbom-dir", str(only), "--out", str(self.out / "sbom-missing-role.json"))
        self.assertEqual(p.returncode, lib.EXIT["SBOM_BINDING_FAIL"], p.stderr)

    # ---------------- build plan / frozen guard ----------------
    def test_build_plan_dry_run(self):
        out = self.out / "build-plan.json"
        p = run_script("build_final_images.py", "--lock", str(self.lock), "--dry-run", "--out", str(out))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("dry-run", p.stdout)
        plan = json.loads(out.read_text(encoding="utf-8"))
        cmds = [" ".join(c["cmd"]) for c in plan["plan"]]
        self.assertIn("docker compose build --no-cache postgres", cmds)
        self.assertIn("docker compose build --no-cache web", cmds)
        self.assertIn("docker compose build --no-cache api", cmds)
        self.assertIn("docker tag opensmith-api:0.1.1-public opensmith-api:0.1.1-public-base", cmds)
        self.assertIn("docker build --no-cache -f deploy/api-flat/Dockerfile -t opensmith-api:0.1.1-public deploy/api-flat", cmds)
        self.assertTrue(all("opensmith-api:0.1.1 " not in c for c in cmds), cmds)  # no non-public release tag

    def test_build_plan_refuses_stale_lock_tag(self):
        orig = self.lock.read_text(encoding="utf-8")
        try:
            doc = yaml.safe_load(orig)
            doc["release_images"]["opensmith-api:0.1.1"] = copy.deepcopy(doc["release_images"][lib.EXPECTED_TAGS["api"]])
            self.lock.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            p = run_script("build_final_images.py", "--lock", str(self.lock), "--dry-run", "--out", str(self.out / "build-stale.json"))
            self.assertEqual(p.returncode, lib.EXIT["LOCK_CONSISTENCY_FAIL"], p.stderr)
            self.assertIn("opensmith-api:0.1.1", p.stderr)
        finally:
            self.lock.write_text(orig, encoding="utf-8")


@unittest.skipUnless((REAL_EVIDENCE / "release" / "release-manifest.json").is_file(), "frozen release evidence not present (clean checkout)")
class RealEvidenceTests(unittest.TestCase):
    """Positive checks against the actual frozen release evidence (local host only)."""

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="opensmith-release-ci-real-"))

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)

    def test_real_frozen_evidence_present(self):
        p = run_script("check_frozen_evidence.py", "--evidence-root", str(REAL_EVIDENCE), "--out", str(self.out / "ev.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("FROZEN-EVIDENCE: PASS", p.stdout)

    def test_real_lock_consistency(self):
        expected = lib.sha256_file(REAL_LOCK)
        p = run_script("check_release_lock.py", "--lock", str(REAL_LOCK), "--evidence-root", str(REAL_EVIDENCE),
                       "--expected-lock-sha256", expected, "--out", str(self.out / "lock.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("LOCK-CONSISTENCY: PASS", p.stdout)

    def test_real_frozen_sbom_binding(self):
        p = run_script("verify_sbom_binding.py", "--lock", str(REAL_LOCK), "--evidence-root", str(REAL_EVIDENCE),
                       "--sbom-dir", str(REAL_EVIDENCE / "sbom" / "final"), "--out", str(self.out / "sbom.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("SBOM-BINDING: PASS", p.stdout)

    def test_real_frozen_images_match_lock(self):
        if lib.docker_exe() is None:
            self.skipTest("docker CLI not available")
        for role, tag in lib.EXPECTED_TAGS.items():
            image_id, _ = lib.docker_image_id(tag)
            if image_id is None:
                self.skipTest(f"frozen image {tag} not present locally")
        p = run_script("check_digest_drift.py", "--lock", str(REAL_LOCK),
                       "--out", str(self.out / "drift-real.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("DIGEST-DRIFT: PASS", p.stdout)
        report = json.loads((self.out / "drift-real.json").read_text(encoding="utf-8"))
        self.assertFalse(report["drift_detected"])
        self.assertEqual(len(report["images"]), 3)

    def test_real_build_inputs_docker_bases_preflight(self):
        if lib.docker_exe() is None:
            self.skipTest("docker CLI not available")
        p = run_script("check_build_inputs.py", "--lock", str(REAL_LOCK), "--check-docker-bases",
                       "--out", str(self.out / "bi.json"))
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn("base-image preflight=PASS", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
