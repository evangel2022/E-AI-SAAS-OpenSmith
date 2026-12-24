#!/usr/bin/env python3
"""OpenSmith v0.1.1 release verification gate.

Run this before publishing anything.  Exit code 0 = PASS (publish allowed),
non-zero = FAIL (refuse publish).  It verifies, independently of the signing
step:

  1. the release manifest is a well-formed opensmith-release-manifest/1 for
     OpenSmith 0.1.1;
  2. the detached Sigstore cosign bundle verifies over the manifest bytes with
     the pinned public key, and the bundle is offline (no Rekor entry, no
     RFC3161 timestamp, no certificate/OIDC identity);
  3. the manifest's recorded public-key fingerprint matches the key supplied;
  4. every image tar matches its signed SHA-256/size and its internal OCI
     config digest, image ID, RepoTag(s), platform and created time;
  5. every CycloneDX SBOM matches its signed SHA-256, component count, spec
     version, canonical hash, and its Trivy ImageID == the image's OCI config
     digest and RepoTag == the signed image tag (SBOM <-> image binding);
  6. each per-image detached descriptor equals the signed manifest entry and
     its own cosign bundle verifies;
  7. the image build-input source tree hash, the frozen v0.1.1 evidence tree
     hash, the EVIDENCE_MANIFEST.sha256 digest, Dockerfile/compose hashes and
     base-image provenance still match;
  8. (optional --check-docker) the local Docker daemon image ID for each tag
     matches the signed image ID.

No network access is required: cosign is invoked with --rekor-threshold=0 and
the bundle contains no transparency-log or timestamp material.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402


class Verifier:
    def __init__(self, args, root: Path):
        self.args = args
        self.root = root
        self.manifest_path = Path(args.manifest)
        if not self.manifest_path.is_absolute():
            self.manifest_path = root / self.manifest_path
        self.manifest_path = self.manifest_path.resolve()
        self.release_dir = self.manifest_path.parent
        self.pubkey_path = Path(args.public_key)
        if not self.pubkey_path.is_absolute():
            self.pubkey_path = root / self.pubkey_path
        self.pubkey_path = self.pubkey_path.resolve()
        self.bundle_path = (
            Path(args.bundle).resolve()
            if args.bundle
            else self.release_dir / (self.manifest_path.name + ".sigstore.json")
        )
        self.cosign_cmd = rl.default_cosign_cmd(root)
        self.checks = []
        self.failures = []
        self.manifest = None
        self.manifest_sha = None

    def add(self, check_id, ok, detail, skipped=False):
        entry = {"id": check_id, "ok": bool(ok), "detail": detail}
        if skipped:
            entry["skipped"] = True
        self.checks.append(entry)
        if not ok:
            self.failures.append({"id": check_id, "detail": detail})

    def run(self):
        # ---- 1. manifest ----------------------------------------------------
        try:
            raw = self.manifest_path.read_bytes()
            self.manifest_sha = rl.sha256_bytes(raw)
            m = json.loads(raw.decode("utf-8"))
            self.manifest = m
        except Exception as exc:  # noqa: BLE001
            self.add("manifest.read", False, f"cannot read/parse manifest {self.manifest_path}: {exc}")
            return
        self.add("manifest.read", True, f"{rl.repo_rel(self.manifest_path, self.root) if self._inside(self.manifest_path) else self.manifest_path} sha256={self.manifest_sha}")
        ok = (
            m.get("schema") == rl.MANIFEST_SCHEMA
            and m.get("product") == rl.PRODUCT
            and m.get("release") == self.args.expected_release
        )
        self.add(
            "manifest.release",
            ok,
            f"schema={m.get('schema')} product={m.get('product')} release={m.get('release')} (expected {rl.MANIFEST_SCHEMA}, {rl.PRODUCT}, {self.args.expected_release})",
        )
        if not ok:
            return

        sidecar = self.manifest_path.with_name(self.manifest_path.name + ".sha256")
        if sidecar.is_file():
            try:
                want = sidecar.read_text(encoding="ascii").split()[0].strip()
                self.add("manifest.sidecar", want == self.manifest_sha, f"{sidecar.name}: {want} vs actual {self.manifest_sha}")
            except Exception as exc:  # noqa: BLE001
                self.add("manifest.sidecar", False, f"cannot parse {sidecar}: {exc}")
        else:
            self.add("manifest.sidecar", True, "sidecar not present (skipped; bundle signature is authoritative)", skipped=True)

        # ---- 2. public key pin ---------------------------------------------
        try:
            keyinfo = rl.inspect_public_key(self.pubkey_path)
            signing = m.get("signing") or {}
            pin_ok = (
                keyinfo["public_key_pem_sha256"] == signing.get("public_key_pem_sha256")
                and keyinfo["public_key_spki_sha256"] == signing.get("public_key_spki_sha256")
                and keyinfo["public_key_fingerprint"] == signing.get("public_key_fingerprint")
            )
            detail = f"fingerprint={keyinfo['public_key_fingerprint']} spki_sha256={keyinfo['public_key_spki_sha256']}"
            if self.args.expected_public_key_sha256:
                exp = self.args.expected_public_key_sha256.strip().lower()
                pin_ok = pin_ok and (keyinfo["public_key_pem_sha256"].lower() == exp or keyinfo["public_key_spki_sha256"].lower() == exp)
                detail += f" expected_pin={exp}"
            self.add("key.pin", pin_ok, detail)
            self.keyinfo = keyinfo
        except Exception as exc:  # noqa: BLE001
            self.add("key.pin", False, f"cannot read public key {self.pubkey_path}: {exc}")
            self.keyinfo = None

        # ---- 3. manifest signature -----------------------------------------
        sig_ok = False
        detail = ""
        if self.bundle_path.is_file():
            try:
                b = json.loads(self.bundle_path.read_text(encoding="utf-8"))
                vm = b.get("verificationMaterial") or {}
                ms = b.get("messageSignature") or {}
                tlog = len(vm.get("tlogEntries") or [])
                tsa = len((vm.get("timestampVerificationData") or {}).get("rfc3161Timestamps") or [])
                want_digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
                offline = tlog == 0 and tsa == 0 and "certificate" not in vm and vm.get("publicKey") is not None
                digest_ok = (ms.get("messageDigest") or {}).get("digest") == want_digest
                self.add(
                    "signature.bundle_offline",
                    offline and digest_ok,
                    f"tlogEntries={tlog} rfc3161={tsa} verificationMaterial={sorted(vm.keys())} messageDigestMatches={digest_ok}",
                )
                if self.args.detached_sig is not None:
                    ds = Path(self.args.detached_sig)
                    if ds.is_file() and ds.read_text(encoding="ascii").strip() == (ms.get("signature") or "").strip():
                        self.add("signature.detached_sig", True, f"{ds.name} equals bundle messageSignature.signature")
                    else:
                        self.add("signature.detached_sig", False, f"{ds} missing or differs from bundle signature")
                else:
                    ds = self.release_dir / (self.manifest_path.name + ".sig")
                    if ds.is_file():
                        same = ds.read_text(encoding="ascii").strip() == (ms.get("signature") or "").strip()
                        self.add("signature.detached_sig", same, f"{ds.name}: {'equals' if same else 'DIFFERS from'} bundle signature")
                    else:
                        self.add("signature.detached_sig", True, "detached .sig not present (skipped; bundle is authoritative)", skipped=True)
                res = rl.run_cosign(
                    [
                        "verify-blob",
                        "--key",
                        rl.cosign_arg_path(self.pubkey_path, self.root, self.cosign_cmd),
                        "--rekor-threshold=0",
                        "--bundle",
                        rl.cosign_arg_path(self.bundle_path, self.root, self.cosign_cmd),
                        rl.cosign_arg_path(self.manifest_path, self.root, self.cosign_cmd),
                    ],
                    self.root,
                    cmd=self.cosign_cmd,
                    timeout=120,
                )
                out = (res["stdout"] + "\n" + res["stderr"]).strip()
                sig_ok = res["ok"] and "Verified OK" in out
                detail = f"cosign verify-blob rc={res['returncode']}: {out[-300:]}"
            except Exception as exc:  # noqa: BLE001
                detail = f"bundle/cosign error: {exc}"
        else:
            detail = f"bundle not found: {self.bundle_path}"
        self.add("signature.manifest", sig_ok, detail)

        # ---- 4/5/6. images, SBOMs, descriptors ------------------------------
        images = m.get("images") or {}
        expected_roles = {s["role"] for s in rl.RELEASE_IMAGES}
        if set(images.keys()) != expected_roles:
            self.add("images.set", False, f"roles {sorted(images.keys())} != expected {sorted(expected_roles)}")
        else:
            self.add("images.set", True, f"roles={sorted(images.keys())}")

        for role in sorted(images.keys()):
            e = images[role]
            self._check_image(role, e)

        # ---- 7. source / evidence / provenance ------------------------------
        self._check_trees(m)
        self._check_provenance(m)

        # ---- 8. optional docker ---------------------------------------------
        if self.args.check_docker:
            for role, e in sorted(images.items()):
                insp = rl.docker_inspect_image(e.get("tag", ""))
                if not insp:
                    self.add(f"image.{role}.docker", False, f"docker image inspect failed for {e.get('tag')}")
                else:
                    ok = insp["id"] == e.get("docker_image_id")
                    self.add(
                        f"image.{role}.docker",
                        ok,
                        f"docker inspect {e.get('tag')} id={insp['id']} signed={e.get('docker_image_id')}",
                    )

    def _inside(self, p: Path) -> bool:
        try:
            p.resolve().relative_to(self.root.resolve())
            return True
        except ValueError:
            return False

    def _check_image(self, role, e):
        tar_path = self.root / e["tar"]["path"]
        sbom_path = self.root / e["sbom"]["path"]
        tar = cdx = None

        # --- tar hash + bytes ---
        try:
            if not tar_path.is_file():
                raise FileNotFoundError(str(tar_path))
            actual_sha = rl.sha256_file(tar_path)
            actual_bytes = tar_path.stat().st_size
            ok = actual_sha == e["tar"]["sha256"] and actual_bytes == e["tar"]["bytes"]
            self.add(
                f"image.{role}.tar",
                ok,
                f"{e['tar']['path']} sha256={actual_sha} bytes={actual_bytes} (signed sha256={e['tar']['sha256']} bytes={e['tar']['bytes']})",
            )
            tar = rl.inspect_tar(tar_path)
        except Exception as exc:  # noqa: BLE001
            self.add(f"image.{role}.tar", False, f"{e['tar']['path']}: {exc}")
            self.add(f"image.{role}.tar.binding", False, "tar unavailable")
            tar = None

        if tar is not None:
            problems = []
            for field in (
                "docker_image_id",
                "oci_config_digest",
                "oci_config_created",
                "platform",
                "layer_count",
                "docker_save_manifest_sha256",
                "repo_tags",
            ):
                if tar.get(field) != e.get(field):
                    problems.append(f"{field}: tar={tar.get(field)!r} signed={e.get(field)!r}")
            if tar.get("tag") != e.get("tag"):
                problems.append(f"tag: tar={tar.get('tag')!r} signed={e.get('tag')!r}")
            if not tar.get("oci_config_path_matches_digest"):
                problems.append("tar config blob path does not match its content digest")
            if e.get("docker_inspect_id_matches_tar") is False:
                problems.append("manifest records docker_inspect_id_matches_tar=false")
            self.add(
                f"image.{role}.tar.binding",
                not problems,
                "tar image ID/config digest/tag match signed manifest"
                if not problems
                else "; ".join(problems),
            )

        # --- SBOM hash + binding ---
        try:
            if not sbom_path.is_file():
                raise FileNotFoundError(str(sbom_path))
            actual_sha = rl.sha256_file(sbom_path)
            actual_bytes = sbom_path.stat().st_size
            s = e["sbom"]
            ok = actual_sha == s["sha256"] and actual_bytes == s["bytes"]
            self.add(
                f"image.{role}.sbom",
                ok,
                f"{s['path']} sha256={actual_sha} bytes={actual_bytes} (signed sha256={s['sha256']} bytes={s['bytes']})",
            )
            cdx = rl.inspect_cdx(sbom_path)
        except Exception as exc:  # noqa: BLE001
            self.add(f"image.{role}.sbom", False, f"{e['sbom'].get('path')}: {exc}")
            self.add(f"image.{role}.sbom.binding", False, "SBOM unavailable")
            cdx = None

        if cdx is not None:
            s = e["sbom"]
            tar_digest = (tar or {}).get("oci_config_digest") or e.get("oci_config_digest")
            problems = []
            for field in (
                "format",
                "spec_version",
                "component_count",
                "serial_number",
                "metadata_timestamp",
                "root_component_name",
                "trivy_image_id",
                "trivy_repo_tag",
                "tool",
                "tool_version",
                "canonical_sha256",
            ):
                if cdx.get(field) != s.get(field):
                    problems.append(f"{field}: sbom={cdx.get(field)!r} signed={s.get(field)!r}")
            if cdx.get("trivy_image_id") != tar_digest:
                problems.append(f"SBOM ImageID {cdx.get('trivy_image_id')} != image OCI config digest {tar_digest}")
            if cdx.get("trivy_image_id") != e.get("oci_config_digest"):
                problems.append(f"SBOM ImageID {cdx.get('trivy_image_id')} != signed manifest OCI config digest {e.get('oci_config_digest')}")
            if cdx.get("trivy_image_id") != (tar or {}).get("oci_config_digest"):
                problems.append("SBOM ImageID does not match tar OCI config digest")
            if cdx.get("trivy_repo_tag") != e.get("tag"):
                problems.append(f"SBOM RepoTag {cdx.get('trivy_repo_tag')} != signed tag {e.get('tag')}")
            if cdx.get("canonical_sha256") != rl.cdx_canonical_sha256(rl.load_json(sbom_path)):
                problems.append("canonical SBOM hash mismatch")
            self.add(
                f"image.{role}.sbom.binding",
                not problems,
                f"SBOM ImageID==OCI config digest {tar_digest}; RepoTag=={e.get('tag')}; {cdx.get('component_count')} components; canonical={cdx.get('canonical_sha256')[:16]}…"
                if not problems
                else "; ".join(problems),
            )

        # --- per-image descriptor + signature ---
        signing = self.manifest.get("signing") or {}
        if signing.get("image_descriptors"):
            dpath = self.release_dir / "descriptors" / f"{role}.descriptor.json"
            bpath = dpath.with_name(dpath.name + ".sigstore.json")
            try:
                actual = rl.load_json(dpath)
                expected = {
                    "schema": rl.IMAGE_DESCRIPTOR_SCHEMA,
                    "product": self.manifest["product"],
                    "release": self.manifest["release"],
                    "release_date": self.manifest["release_date"],
                    "role": role,
                    "release_manifest_sha256": self.manifest_sha,
                    "image": e,
                }
                content_ok = rl.compact_json_bytes(actual) == rl.compact_json_bytes(expected)
                self.add(
                    f"image.{role}.descriptor",
                    content_ok,
                    f"{dpath.name} {'equals' if content_ok else 'DIFFERS from'} signed manifest images[{role}] + manifest sha",
                )
                # signature over the descriptor
                sig_ok = False
                sig_detail = ""
                if bpath.is_file():
                    b = json.loads(bpath.read_text(encoding="utf-8"))
                    vm = b.get("verificationMaterial") or {}
                    ms = b.get("messageSignature") or {}
                    tlog = len(vm.get("tlogEntries") or [])
                    tsa = len((vm.get("timestampVerificationData") or {}).get("rfc3161Timestamps") or [])
                    want_digest = base64.b64encode(hashlib.sha256(dpath.read_bytes()).digest()).decode("ascii")
                    offline = tlog == 0 and tsa == 0 and "certificate" not in vm and vm.get("publicKey") is not None
                    digest_ok = (ms.get("messageDigest") or {}).get("digest") == want_digest
                    res = rl.run_cosign(
                        [
                            "verify-blob",
                            "--key",
                            rl.cosign_arg_path(self.pubkey_path, self.root, self.cosign_cmd),
                            "--rekor-threshold=0",
                            "--bundle",
                            rl.cosign_arg_path(bpath, self.root, self.cosign_cmd),
                            rl.cosign_arg_path(dpath, self.root, self.cosign_cmd),
                        ],
                        self.root,
                        cmd=self.cosign_cmd,
                        timeout=120,
                    )
                    out = (res["stdout"] + "\n" + res["stderr"]).strip()
                    sig_ok = res["ok"] and "Verified OK" in out and offline and digest_ok
                    sig_detail = f"rc={res['returncode']} offline={offline} digestMatches={digest_ok}: {out[-260:]}"
                else:
                    sig_detail = f"descriptor bundle not found: {bpath}"
                self.add(f"image.{role}.descriptor.signature", sig_ok, sig_detail)
            except Exception as exc:  # noqa: BLE001
                self.add(f"image.{role}.descriptor", False, f"descriptor check error: {exc}")

    def _check_trees(self, m):
        src_root = Path(self.args.source_root).resolve() if self.args.source_root else self.root
        ev_root = Path(self.args.evidence_root).resolve() if self.args.evidence_root else self.root

        if self.args.check_source:
            try:
                summary, problems = rl.verify_tree_hash(
                    src_root,
                    m["source"]["scope"],
                    m["source"]["file_count"],
                    m["source"]["tree_sha256"],
                )
                self.add(
                    "source.tree",
                    not problems,
                    f"source_root={src_root} files={summary['file_count']} sha256={summary['tree_sha256']}"
                    + ("" if not problems else " — " + "; ".join(problems)),
                )
            except Exception as exc:  # noqa: BLE001
                self.add("source.tree", False, f"source tree hash error: {exc}")
        else:
            self.add("source.tree", True, "skipped by --no-check-source", skipped=True)

        if self.args.check_evidence:
            try:
                ev = m.get("evidence") or {}
                summary, problems = rl.verify_tree_hash(
                    ev_root,
                    ev["scope"],
                    ev["file_count"],
                    ev["tree_sha256"],
                )
                self.add(
                    "evidence.tree",
                    not problems,
                    f"evidence_root={ev_root} files={summary['file_count']} sha256={summary['tree_sha256']}"
                    + ("" if not problems else " — " + "; ".join(problems)),
                )
                em = ev.get("evidence_manifest") or {}
                emp = ev_root / em.get("path", "reports/v0.1.1/EVIDENCE_MANIFEST.sha256")
                if emp.is_file():
                    actual = rl.sha256_file(emp)
                    n = sum(
                        1
                        for line in emp.read_text(encoding="utf-8", errors="replace").splitlines()
                        if len(line.split()) >= 2 and len(line.split()[0]) == 64 and not line.startswith("#")
                    )
                    ok = actual == em.get("sha256") and n == em.get("entries")
                    self.add("evidence.manifest", ok, f"{em.get('path')} sha256={actual} entries={n} (signed {em.get('sha256')} entries={em.get('entries')})")
                else:
                    self.add("evidence.manifest", False, f"missing {emp}")
            except Exception as exc:  # noqa: BLE001
                self.add("evidence.tree", False, f"evidence tree hash error: {exc}")
        else:
            self.add("evidence.tree", True, "skipped by --no-check-evidence", skipped=True)

    def _check_provenance(self, m):
        prov = m.get("provenance") or {}
        # Dockerfiles + compose
        problems = []
        for df in prov.get("build", {}).get("dockerfiles") or []:
            fp = self.root / df["path"]
            if not fp.is_file():
                problems.append(f"{df['path']} missing")
            elif rl.sha256_file(fp) != df["sha256"]:
                problems.append(f"{df['path']} hash != signed")
        comp = prov.get("build", {}).get("compose") or {}
        cpath = self.root / comp.get("path", "docker-compose.yml")
        if not cpath.is_file() or rl.sha256_file(cpath) != comp.get("sha256"):
            problems.append("docker-compose.yml hash != signed")
        self.add("provenance.dockerfiles", not problems, "Dockerfile + compose hashes match signed manifest" if not problems else "; ".join(problems))

        # base images: refs derived from current Dockerfiles must equal signed list
        try:
            disc = rl.discover_base_images(self.root)
            want = {(b["slug"], b["ref"]) for b in prov.get("build", {}).get("base_images") or []}
            got = {(b["slug"], b["ref"]) for b in disc}
            ok = want == got
            self.add("provenance.base_refs", ok, f"Dockerfile FROM refs {sorted(r[1] for r in got)}" + ("" if ok else f" != signed {sorted(r[1] for r in want)}"))
        except Exception as exc:  # noqa: BLE001
            self.add("provenance.base_refs", False, f"base image discovery error: {exc}")

        bproblems = []
        for b in prov.get("build", {}).get("base_images") or []:
            s = b.get("sbom")
            if not s:
                continue
            bp = self.root / s["path"]
            if not bp.is_file():
                bproblems.append(f"{b['slug']}: missing {s['path']}")
                continue
            try:
                actual = rl.inspect_cdx(bp)
            except Exception as exc:  # noqa: BLE001
                bproblems.append(f"{b['slug']}: {exc}")
                continue
            if actual["sha256"] != s["sha256"] or actual["bytes"] != s["bytes"]:
                bproblems.append(f"{b['slug']}: SBOM sha256/size mismatch")
            if b.get("oci_config_digest") and actual["trivy_image_id"] != b["oci_config_digest"]:
                bproblems.append(f"{b['slug']}: SBOM ImageID {actual['trivy_image_id']} != base config digest {b['oci_config_digest']}")
            if actual["canonical_sha256"] != s["canonical_sha256"]:
                bproblems.append(f"{b['slug']}: canonical hash mismatch")
            if b.get("repo_tags") and actual["trivy_repo_tag"] not in b["repo_tags"]:
                bproblems.append(f"{b['slug']}: SBOM RepoTag {actual['trivy_repo_tag']} not in tar RepoTags {b['repo_tags']}")
        self.add("provenance.base_sboms", not bproblems, "base-image SBOM hashes and ImageID bindings match" if not bproblems else "; ".join(bproblems))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=str(HERE.parents[2]))
    ap.add_argument("--manifest", default=f"{rl.ARTIFACT_REL}/release/release-manifest.json")
    ap.add_argument("--public-key", default=rl.DEFAULT_PUBLIC_KEY)
    ap.add_argument("--bundle", default=None)
    ap.add_argument("--detached-sig", default=None)
    ap.add_argument("--expected-public-key-sha256", default=None, help="optional out-of-band pin (PEM or SPKI SHA-256)")
    ap.add_argument("--expected-release", default=rl.RELEASE)
    ap.add_argument("--source-root", default=None)
    ap.add_argument("--evidence-root", default=None)
    ap.add_argument("--check-docker", action="store_true")
    ap.add_argument("--no-check-source", dest="check_source", action="store_false")
    ap.add_argument("--no-check-evidence", dest="check_evidence", action="store_false")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.set_defaults(check_source=True, check_evidence=True)
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    v = Verifier(args, root)
    try:
        v.run()
    except Exception as exc:  # noqa: BLE001
        v.add("verifier.internal", False, f"unexpected verifier error: {type(exc).__name__}: {exc}")

    passed = not v.failures
    result = {
        "schema": "opensmith-release-verification/1",
        "verified_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "result": "PASS" if passed else "FAIL",
        "release_gate": "PASS — publish allowed" if passed else "FAIL — REFUSE PUBLISH",
        "repo_root": str(root),
        "manifest": str(v.manifest_path),
        "manifest_sha256": v.manifest_sha,
        "public_key_sha256": (v.keyinfo or {}).get("public_key_pem_sha256") if getattr(v, "keyinfo", None) else None,
        "public_key_fingerprint": (v.keyinfo or {}).get("public_key_fingerprint") if getattr(v, "keyinfo", None) else None,
        "checks_total": len(v.checks),
        "checks_failed": len(v.failures),
        "checks": v.checks,
        "failures": v.failures,
    }
    if args.json_out:
        rl.write_json(Path(args.json_out), result)
    if not args.quiet:
        for c in v.checks:
            mark = "SKIP" if c.get("skipped") else ("PASS" if c["ok"] else "FAIL")
            print(f"[{mark:4}] {c['id']}: {c['detail']}")
        print(f"\nRESULT: {result['result']}  ({len(v.checks) - len(v.failures)}/{len(v.checks)} checks ok)")
        print(f"RELEASE GATE: {result['release_gate']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
