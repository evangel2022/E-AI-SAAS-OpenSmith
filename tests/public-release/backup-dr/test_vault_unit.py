#!/usr/bin/env python3
"""Self-contained tests for scripts/backup-vault/osmvault.py (no database, no stack).

Exercises the local key vault, passphrase-encrypted key backup/recovery,
wrong-passphrase and tamper rejection, key-file permission checks, offsite
manifest/checksum/retention/selection/tamper behaviour, key rotation
(decrypt+re-encrypt), and key-loss fail-closed handling.

Uses only synthetic data and a temporary directory on the native POSIX
filesystem (run this inside WSL/Linux, e.g.:
  wsl -d Ubuntu-20.04 -- python3 tests/public-release/backup-dr/test_vault_unit.py).

No key material, passphrase or secret is written to the evidence directory;
the results contain only key_id fingerprints, hashes and pass/fail checks.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
VAULT = ROOT / "scripts" / "backup-vault" / "osmvault.py"
ART = ROOT / "artifacts" / "public-release-hardening" / "backup-dr"
LOGS = ART / "logs"
LOG_PATH = LOGS / "vault-unit.log"

CHECKS = []
LOGLINES = []


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(text: str) -> None:
    LOGLINES.append(text)


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    log(("PASS " if ok else "FAIL ") + name + (" :: " + detail if detail else ""))
    return ok


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def mode_of(p: Path) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


def run(args, timeout: int = 180, env_extra=None):
    env = os.environ.copy()
    env.pop("OPENSMITH_VAULT_PASSPHRASE", None)
    if env_extra:
        env.update(env_extra)
    started = time.time()
    res = subprocess.run([sys.executable, str(VAULT)] + [str(a) for a in args],
                         capture_output=True, text=True, env=env, timeout=timeout)
    secs = round(time.time() - started, 2)
    log("$ osmvault.py %s  [exit %d, %.2fs]" % (" ".join(str(a) for a in args), res.returncode, secs))
    if res.stdout.strip():
        log("  stdout: " + res.stdout.strip().replace("\n", "\n          ")[:4000])
    if res.stderr.strip():
        log("  stderr: " + res.stderr.strip().replace("\n", "\n          ")[:2000])
    return res


def jrun(args, **kw):
    res = run(args, **kw)
    data = None
    if res.stdout.strip():
        try:
            data = json.loads(res.stdout)
        except ValueError:
            data = None
    return res, data


def write_private(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    os.chmod(p, 0o600)
    return p


def read_key(p: Path) -> str:
    return p.read_text(encoding="utf-8").strip()


def main() -> int:
    ART.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    started = utcnow()
    # Import the module for synthetic-envelope construction only. Test logic
    # still drives the CLI for every operation.
    spec = importlib.util.spec_from_file_location("osmvault", str(VAULT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    base = Path(tempfile.mkdtemp(prefix="osmvault-unit-", dir="/var/tmp"))
    os.chmod(base, 0o700)
    secrets_seen = []
    try:
        vault = base / "vault"
        escrow = base / "escrow"
        keys_work = base / "workkeys"
        for d in (escrow, keys_work):
            d.mkdir(mode=0o700)

        # ---- 1. key generation + fingerprint + no key material printed ----
        res, gen = jrun(["generate", "--vault", vault, "--label", "unit-A", "--json"])
        check("generate key A (exit 0, JSON)", res.returncode == 0 and bool(gen), (res.stderr or "").strip()[:200])
        keyA_path = Path(gen["key_file"])
        keyA = read_key(keyA_path)
        kidA = hashlib.sha256(bytes.fromhex(keyA)).hexdigest()[:16]
        secrets_seen.append(keyA)
        check("generated key is 256-bit (64 hex chars)", bool(mod.KEY_HEX_RE.match(keyA)), "length=%d" % len(keyA))
        check("generate output does not contain key material", keyA not in (res.stdout + res.stderr), "only key_id printed")
        check("key_id = SHA-256(raw key)[:16]", gen["key_id"] == kidA and gen.get("fingerprint") == kidA, kidA)
        check("key file mode 0600", mode_of(keyA_path) == 0o600, oct(mode_of(keyA_path)))
        check("vault dir mode 0700", mode_of(vault) == 0o700, oct(mode_of(vault)))
        check("key file is outside repo/artifacts", str(ROOT) not in str(keyA_path), str(keyA_path))

        res, chk = jrun(["check", "--vault", vault, "--json"])
        check("vault check passes for fresh vault", res.returncode == 0 and chk and chk.get("ok") is True,
              (res.stdout or res.stderr).strip()[:200])
        res, fp = jrun(["fingerprint", "--key-file", keyA_path, "--json"])
        check("fingerprint matches key_id", res.returncode == 0 and fp and fp["key_id"] == kidA, (res.stdout or "").strip())

        # permission checks must FAIL when relaxed
        os.chmod(keyA_path, 0o644)
        res, chk = jrun(["check", "--key-file", keyA_path, "--json"])
        check("check fails when key file is world-readable (0644)", res.returncode == 1 and chk and not chk["ok"],
              "; ".join(chk.get("issues", [])) if chk else "")
        res, chk = jrun(["check", "--vault", vault, "--json"])
        check("vault check fails when a key file is 0644", res.returncode == 1 and chk and not chk["ok"],
              "; ".join(chk.get("issues", [])) if chk else "")
        os.chmod(keyA_path, 0o600)
        os.chmod(vault, 0o755)
        res, chk = jrun(["check", "--vault", vault, "--json"])
        check("vault check fails when vault dir is 0755", res.returncode == 1 and chk and not chk["ok"],
              "; ".join(chk.get("issues", [])) if chk else "")
        os.chmod(vault, 0o700)
        res, chk = jrun(["check", "--vault", vault, "--json"])
        check("vault check passes again after restoring 0600/0700", res.returncode == 0 and chk and chk["ok"], "")

        # generate key B: previous active is retired; both files kept
        res, genB = jrun(["generate", "--vault", vault, "--label", "unit-B", "--json"])
        keyB_path = Path(genB["key_file"])
        keyB = read_key(keyB_path)
        kidB = hashlib.sha256(bytes.fromhex(keyB)).hexdigest()[:16]
        secrets_seen.append(keyB)
        check("generate key B distinct from A", res.returncode == 0 and kidB != kidA, "%s vs %s" % (kidA, kidB))
        res, lst = jrun(["list", "--vault", vault, "--json"])
        states = {k["key_id"]: k["state"] for k in (lst or {}).get("keys", [])}
        check("A retired and B active after generating B", states.get(kidA) == "retired" and states.get(kidB) == "active",
              str(states))
        check("both key files retained", keyA_path.is_file() and keyB_path.is_file(), "")

        # ---- 2. passphrase + encrypted key backup / recovery ----
        passphrase_file = base / "recovery-passphrase"
        res, pp = jrun(["new-passphrase", "--out", passphrase_file, "--json"])
        passphrase = passphrase_file.read_text(encoding="utf-8").strip()
        secrets_seen.append(passphrase)
        check("new-passphrase creates 0600 file without printing value",
              res.returncode == 0 and mode_of(passphrase_file) == 0o600 and passphrase not in res.stdout and len(passphrase) >= 32,
              "len=%d mode=%s" % (len(passphrase), oct(mode_of(passphrase_file))))
        wrong_passphrase_file = write_private(base / "wrong-passphrase", "definitely-not-the-right-passphrase-000")
        weak_passphrase_file = write_private(base / "weak-passphrase", "short")

        kb = escrow / "key-A.osmkey"
        res, bk = jrun(["backup-key", "--vault", vault, "--key-id", kidA, "--out", kb,
                        "--passphrase-file", passphrase_file, "--json"])
        check("backup-key A with passphrase (exit 0)", res.returncode == 0 and bk and bk["key_id"] == kidA,
              (res.stderr or "").strip()[:200])
        check("encrypted key backup is 0600 and does not contain key material",
              kb.is_file() and mode_of(kb) == 0o600 and keyA not in kb.read_text(encoding="utf-8", errors="replace"),
              "bytes=%s" % (kb.stat().st_size if kb.exists() else "?"))
        raw_kb = kb.read_bytes()
        check("key backup starts with its own magic (not the backup envelope magic)",
              raw_kb.startswith(b"OPENSMITH-KEY-BACKUP-V1\n"), raw_kb[:24].decode("ascii", "replace"))

        # weak passphrase rejected
        res = run(["backup-key", "--vault", vault, "--key-id", kidA, "--out", escrow / "weak.osmkey",
                   "--passphrase-file", weak_passphrase_file, "--json"])
        check("weak passphrase rejected (exit 2, no output file)",
              res.returncode == 2 and not (escrow / "weak.osmkey").exists(), (res.stderr or "").strip()[:160])

        # passphrase file with loose permissions rejected
        os.chmod(passphrase_file, 0o644)
        res = run(["recover-key", "--in", kb, "--out", keys_work / "x.key", "--passphrase-file", passphrase_file])
        check("loose passphrase-file permissions rejected (exit 2, no output)",
              res.returncode == 2 and not (keys_work / "x.key").exists(), (res.stderr or "").strip()[:160])
        os.chmod(passphrase_file, 0o600)

        # wrong passphrase -> rejected, no key output
        res = run(["recover-key", "--in", kb, "--out", keys_work / "wrong.key", "--passphrase-file", wrong_passphrase_file])
        check("wrong passphrase rejected (exit 3) and no key written",
              res.returncode == 3 and not (keys_work / "wrong.key").exists() and keyA not in (res.stdout + res.stderr),
              (res.stderr or "").strip()[:180])

        # tampered key backup -> rejected, no key output
        tampered_kb = escrow / "key-A.tampered.osmkey"
        blob = bytearray(raw_kb)
        blob[len(blob) - 40] ^= 0x01  # inside the ciphertext body, not the header
        tampered_kb.write_bytes(bytes(blob))
        os.chmod(tampered_kb, 0o600)
        res = run(["recover-key", "--in", tampered_kb, "--out", keys_work / "tampered.key", "--passphrase-file", passphrase_file])
        check("tampered key backup rejected (exit 3) and no key written",
              res.returncode == 3 and not (keys_work / "tampered.key").exists(), (res.stderr or "").strip()[:180])

        # correct recovery -> key material identical, 0600, no key printed
        recoveredA = keys_work / "recovered-A.key"
        res, rec = jrun(["recover-key", "--in", kb, "--out", recoveredA, "--passphrase-file", passphrase_file,
                         "--expect-key-id", kidA, "--json"])
        check("recover key A with correct passphrase (exit 0, fingerprint matches)",
              res.returncode == 0 and rec and rec["key_id"] == kidA and read_key(recoveredA) == keyA,
              (res.stderr or "").strip()[:200])
        check("recovered key file is 0600 and key material not printed",
              mode_of(recoveredA) == 0o600 and keyA not in (res.stdout + res.stderr), oct(mode_of(recoveredA)))
        res = run(["recover-key", "--in", kb, "--out", keys_work / "expect.key", "--passphrase-file", passphrase_file,
                   "--expect-key-id", kidB])
        check("recover with wrong --expect-key-id rejected (exit 3)",
              res.returncode == 3 and not (keys_work / "expect.key").exists(), (res.stderr or "").strip()[:160])
        res = run(["recover-key", "--in", kb, "--out", recoveredA, "--passphrase-file", passphrase_file])
        check("recover refuses to overwrite existing key file without --force (exit 1)", res.returncode == 1,
              (res.stderr or "").strip()[:160])

        # ---- 3. synthetic valid payload/envelope helpers ----
        def make_envelope(key_hex: str, tag: str, created: str = None) -> bytes:
            dump = b"PGDMP" + os.urandom(64) + tag.encode("ascii")
            manifest = {
                "format": "opensmith-backup-manifest", "manifest_version": 1,
                "created_utc": created or utcnow(), "app_version": "0.1.1", "tool": "unit-test",
                "source": {"compose_project": "unit", "database": "unit", "migration": "0002_security_hardening"},
                "dump": {"format": "pg_dump-custom", "bytes": len(dump), "sha256": hashlib.sha256(dump).hexdigest()},
                "tables": {"organizations": 1, "projects": 1, "traces": 1}, "total_rows": 3,
            }
            payload = mod.PAYLOAD_MAGIC.encode("ascii") + b"\n" + json.dumps(manifest, separators=(",", ":")).encode("utf-8") + b"\n" + dump
            blob, _header = mod.build_envelope(payload, key_hex, "0.1.1", created or utcnow())
            return blob

        src_dir = base / "synthetic-src"
        src_dir.mkdir(mode=0o700)
        envA1 = src_dir / "synthetic-A-1.osmbackup"
        envA1.write_bytes(make_envelope(keyA, "unit-offsite-1"))
        os.chmod(envA1, 0o600)

        # ---- 4. verify-backup (envelope integrity, no DB) ----
        res, vb = jrun(["verify-backup", "--file", envA1, "--key-file", keyA_path, "--json"])
        check("verify-backup succeeds with correct key", res.returncode == 0 and vb and vb.get("verified") is True,
              (res.stderr or "").strip()[:200])
        res = run(["verify-backup", "--file", envA1, "--key-file", keyB_path])
        check("verify-backup wrong key rejected (exit 3)", res.returncode == 3, (res.stderr or "").strip()[:160])
        tam = base / "synthetic-tampered.osmbackup"
        tb = bytearray(envA1.read_bytes())
        tb[len(tb) // 2] ^= 0x01
        tam.write_bytes(bytes(tb))
        os.chmod(tam, 0o600)
        res = run(["verify-backup", "--file", tam, "--key-file", keyA_path])
        check("verify-backup tampered ciphertext rejected (exit 4)", res.returncode == 4, (res.stderr or "").strip()[:160])

        # ---- 5. offsite: push, verify, list, select, tamper, plaintext refusal ----
        offsite = base / "offsite"
        res, push = jrun(["offsite-push", "--backup", envA1, "--offsite", offsite, "--keep", 3, "--json"])
        check("offsite-push encrypts? (replicates encrypted envelope only) and verifies (exit 0)",
              res.returncode == 0 and push and push["sha256"] == sha256_file(envA1) and push["key_id"] == kidA,
              (res.stderr or "").strip()[:200])
        check("offsite object is the same ciphertext (sha256 matches) and has 0600 mode",
              (offsite / push["object"]).is_file() and sha256_file(offsite / push["object"]) == sha256_file(envA1)
              and mode_of(offsite / push["object"]) == 0o600, push["object"])
        zero = envA1.read_bytes()[:12]
        check("offsite copy is encrypted at rest (no PGDMP/plaintext markers in object)",
              b"PGDMP" not in (offsite / push["object"]).read_bytes() and b"unit-offsite-1" not in (offsite / push["object"]).read_bytes(),
              "ciphertext only")
        res, ver = jrun(["offsite-verify", "--offsite", offsite, "--key-file", keyA_path, "--json"])
        check("offsite-verify with key passes (manifest + SHA256SUMS + decrypt + payload)",
              res.returncode == 0 and ver and ver["ok"] and ver["versions"][0].get("decrypt_ok") is True,
              (res.stderr or "").strip()[:200])
        res = run(["offsite-verify", "--offsite", offsite, "--key-file", keyB_path])
        check("offsite-verify with wrong key fails (exit 4)", res.returncode == 4, (res.stderr or "").strip()[:160])
        staged = base / "staging" / "selected.osmbackup"
        res, sel = jrun(["offsite-select", "--offsite", offsite, "--out", staged, "--key-file", keyA_path, "--json"])
        check("offsite-select stages latest version with matching sha256",
              res.returncode == 0 and sel and sel["sha256"] == sha256_file(envA1) and sha256_file(staged) == sha256_file(envA1)
              and mode_of(staged) == 0o600, (res.stderr or "").strip()[:200])

        # tamper on a copy: verification must fail and leave real offsite intact
        tampered_offsite = base / "offsite-tampered"
        shutil.copytree(offsite, tampered_offsite)
        obj_name = push["object"].split("/")[-1]
        tp = tampered_offsite / "objects" / obj_name
        b = bytearray(tp.read_bytes())
        b[len(b) // 2] ^= 0x02
        tp.write_bytes(bytes(b))
        res = run(["offsite-verify", "--offsite", tampered_offsite, "--key-file", keyA_path])
        check("offsite-verify detects a flipped ciphertext byte (exit 4)", res.returncode == 4,
              (res.stderr or "").strip()[:160])
        res, ver = jrun(["offsite-verify", "--offsite", offsite, "--key-file", keyA_path, "--json"])
        check("real offsite copy still verifies after the tamper test", res.returncode == 0 and ver and ver["ok"], "")

        # plaintext dump must be refused
        plain = src_dir / "plain.dump"
        plain.write_bytes(b"PGDMP" + b"not-encrypted" * 8)
        os.chmod(plain, 0o600)
        res = run(["offsite-push", "--backup", plain, "--offsite", base / "offsite-plain", "--keep", 2])
        check("offsite-push refuses plaintext pg_dump input (exit 4)", res.returncode == 4,
              (res.stderr or "").strip()[:160])

        # ---- 6. retention: keep N, prune, GC, selection of newest ----
        rent_src = base / "retention-src"
        rent_src.mkdir(mode=0o700)
        rent_files = []
        for i in range(1, 4):
            f = rent_src / ("synthetic-A-ret-%d.osmbackup" % i)
            f.write_bytes(make_envelope(keyA, "unit-retention-%d" % i))
            os.chmod(f, 0o600)
            rent_files.append(f)
        offsite_ret = base / "offsite-retention"
        shas = []
        for i, f in enumerate(rent_files):
            res, push_i = jrun(["offsite-push", "--backup", f, "--offsite", offsite_ret, "--keep", 2,
                                "--json"], timeout=180)
            shas.append(sha256_file(f))
            if i < 2:
                check("retention push %d/%d succeeds" % (i + 1, 3), res.returncode == 0 and push_i is not None,
                      (res.stderr or "").strip()[:160])
            else:
                check("retention push 3/3 succeeds and auto-prunes the oldest version (keep=2)",
                      res.returncode == 0 and push_i and len(push_i["pruned"]) == 1
                      and push_i["pruned"][0]["sha256"] == shas[0]
                      and len(push_i["versions_retained"]) == 2,
                      json.dumps(push_i.get("pruned") if push_i else None)[:200])
        res, lst = jrun(["offsite-list", "--offsite", offsite_ret, "--json"])
        retained_shas = [v["sha256"] for v in (lst or {}).get("versions", [])]
        check("retention kept the 2 newest versions, oldest pruned",
              res.returncode == 0 and retained_shas == shas[1:], str(retained_shas))
        old_obj = offsite_ret / "objects" / ("%s.osmbackup" % shas[0])
        check("object of the pruned version was garbage-collected", not old_obj.exists(), str(old_obj))
        res, ver = jrun(["offsite-verify", "--offsite", offsite_ret, "--json"])
        check("offsite-retention verifies after prune (manifest/SHA256SUMS/GC consistent)",
              res.returncode == 0 and ver and ver["ok"] and ver["pruned_count"] == 1, (res.stderr or "").strip()[:160])
        res, sel2 = jrun(["offsite-select", "--offsite", offsite_ret, "--out", base / "staging" / "ret-latest.osmbackup", "--json"])
        check("offsite-select picks newest retained version after prune",
              res.returncode == 0 and sel2 and sel2["sha256"] == shas[2], (res.stderr or "").strip()[:160])
        res, pr = jrun(["offsite-prune", "--offsite", offsite_ret, "--keep", "1", "--json"])
        res2, ver2 = jrun(["offsite-verify", "--offsite", offsite_ret, "--json"])
        check("manual offsite-prune --keep 1 keeps newest only and remains verifiable",
              res.returncode == 0 and res2.returncode == 0 and pr and len(pr["versions_retained"]) == 1
              and pr["versions_retained"][0] == sel2["selected_version"], str(pr.get("versions_retained") if pr else None))
        res = run(["offsite-select", "--offsite", offsite_ret, "--out", base / "staging" / "missing-version.osmbackup",
                   "--version", "v9999-does-not-exist"])
        check("offsite-select unknown version rejected (exit 2)", res.returncode == 2, (res.stderr or "").strip()[:160])

        # ---- 7. rotation: decrypt+re-encrypt A -> B, old key rejected ----
        rot_dir = base / "rotation"
        rot_dir.mkdir(mode=0o700)
        ra1 = rot_dir / "synthetic-A-1.osmbackup"
        ra2 = rot_dir / "synthetic-A-2.osmbackup"
        ra1.write_bytes(make_envelope(keyA, "unit-rotate-1"))
        ra2.write_bytes(make_envelope(keyA, "unit-rotate-2"))
        for f in (ra1, ra2):
            os.chmod(f, 0o600)
        origin_sha = {p.name: sha256_file(p) for p in (ra1, ra2)}
        origin_payload = {}
        for p in (ra1, ra2):
            tdir = Path(tempfile.mkdtemp(dir=str(base)))
            origin_payload[p.name] = mod.validate_payload(mod.decrypt_envelope(p.read_bytes(), keyA, tdir)[1])[0]["dump"]["sha256"]
            shutil.rmtree(tdir, ignore_errors=True)

        dr_vault = base / "dr-vault"
        res, imp = jrun(["import-key", "--vault", dr_vault, "--key-file", keyA_path, "--label", "imported-A", "--json"])
        check("import recovered A into fresh DR vault (becomes active)", res.returncode == 0 and imp and imp["key_id"] == kidA
              and imp["state"] == "active", (res.stderr or "").strip()[:160])
        res, genB2 = jrun(["generate", "--vault", dr_vault, "--label", "rotated-B", "--json"])
        keyB2_path = Path(genB2["key_file"])
        keyB2 = read_key(keyB2_path)
        kidB2 = genB2["key_id"]
        secrets_seen.append(keyB2)
        check("generate rotation key B in DR vault (A retired, B active)",
              res.returncode == 0 and kidB2 != kidA, "%s -> %s" % (kidA, kidB2))
        # A file already encrypted with the new key must be skipped by rotation and still verify.
        rb1 = rot_dir / "synthetic-B-1.osmbackup"
        rb1.write_bytes(make_envelope(keyB2, "unit-rotate-already-B"))
        os.chmod(rb1, 0o600)
        origin_sha[rb1.name] = sha256_file(rb1)
        tdir = Path(tempfile.mkdtemp(dir=str(base)))
        origin_payload[rb1.name] = mod.validate_payload(
            mod.decrypt_envelope(rb1.read_bytes(), keyB2, tdir)[1])[0]["dump"]["sha256"]
        shutil.rmtree(tdir, ignore_errors=True)
        # recovered A2 from key backup can be imported without the original vault; import recovered key too for parity
        res, imp2 = jrun(["import-key", "--vault", base / "dr-vault-2", "--key-file", recoveredA, "--json"])
        check("recovered key A file imports into a second vault and matches fingerprint",
              res.returncode == 0 and imp2 and imp2["key_id"] == kidA, (res.stderr or "").strip()[:160])

        res, rot = jrun(["rotate", "--vault", dr_vault, "--from-key-id", kidA, "--to-key-id", kidB2,
                         "--backup-dir", rot_dir, "--apply", "--keep-original", "--json"])
        check("rotate --backup-dir --apply succeeds for the 2 A-files (B-file skipped)",
              res.returncode == 0 and rot and len(rot["rotated"]) == 2, (res.stderr or "").strip()[:200])
        check("A-files changed ciphertext; already-B file untouched",
              sha256_file(ra1) != origin_sha[ra1.name] and sha256_file(ra2) != origin_sha[ra2.name]
              and sha256_file(rb1) == origin_sha[rb1.name], "")
        for p in (ra1, ra2, rb1):
            res, vb = jrun(["verify-backup", "--file", p, "--key-file", keyB2_path, "--json"])
            check("rotated %s verifies+decrypts with key B" % p.name,
                  res.returncode == 0 and vb and vb["verified"] and vb["dump_sha256"] == origin_payload[p.name],
                  (res.stderr or "").strip()[:160])
            res = run(["verify-backup", "--file", p, "--key-file", keyA_path])
            check("old key A no longer decrypts rotated %s (exit 3)" % p.name, res.returncode == 3,
                  (res.stderr or "").strip()[:140])
        check("rotated A-file headers identify re-encryption provenance and new key_id",
              b'"reencrypted_from_key_id":"%s"' % kidA.encode() in ra1.read_bytes()
              and b'"key_id":"%s"' % kidB2.encode() in ra1.read_bytes(),
              "envelope header only; HMAC still valid")
        old_copies = sorted(rot_dir.glob("*.old-key-%s.osmbackup" % kidA))
        check("--keep-original preserved old-key copies for rollback (2 files)",
              len(old_copies) == 2 and all(sha256_file(x) == origin_sha[x.name.replace(".old-key-%s" % kidA, "")] for x in old_copies),
              ", ".join(x.name for x in old_copies))
        rot_log = dr_vault / "rotation-log.jsonl"
        log_lines = [json.loads(x) for x in rot_log.read_text(encoding="utf-8").splitlines() if x.strip()] if rot_log.exists() else []
        check("rotation log has 2 records with before/after hashes (no key material)",
              len(log_lines) == 2 and all("after_sha256" in x and "old_key_id" in x for x in log_lines)
              and keyA not in rot_log.read_text() and keyB2 not in rot_log.read_text(), str(rot_log))
        res, lst = jrun(["list", "--vault", dr_vault, "--json"])
        st = {k["key_id"]: k["state"] for k in (lst or {}).get("keys", [])}
        check("DR vault metadata: A retired, B active after rotation", st.get(kidA) == "retired" and st.get(kidB2) == "active", str(st))

        # single-file copy rotation (non-destructive), then old key A still decrypts the ORIGINAL only
        clean = base / "clean-A.osmbackup"
        clean.write_bytes(make_envelope(keyA, "unit-rotate-clean"))
        os.chmod(clean, 0o600)
        clean_before = sha256_file(clean)
        outB = base / "rotated-copy-B.osmbackup"
        res, rot1 = jrun(["rotate", "--vault", dr_vault, "--from-key-id", kidA, "--to-key-id", kidB2,
                          "--file", clean, "--out", outB, "--json"])
        check("single-file rotate --file --out creates a B-encrypted copy; source untouched",
              res.returncode == 0 and sha256_file(clean) == clean_before and outB.is_file()
              and sha256_file(outB) != clean_before, (res.stderr or "").strip()[:160])
        res, vb = jrun(["verify-backup", "--file", outB, "--key-file", keyB2_path, "--json"])
        check("single-file rotated copy verifies with B", res.returncode == 0 and vb and vb["verified"], "")
        res = run(["verify-backup", "--file", outB, "--key-file", keyA_path])
        check("single-file rotated copy rejected with old key A (exit 3)", res.returncode == 3, "")

        # ---- 8. key-loss / break-glass: fail closed, nothing modified ----
        loss_dir = base / "keyloss"
        loss_dir.mkdir(mode=0o700)
        lost = loss_dir / "backup-under-A.osmbackup"
        shutil.copyfile(clean, lost)
        os.chmod(lost, 0o600)
        lost_before = sha256_file(lost)
        loss_vault = base / "loss-vault"
        res, imp = jrun(["import-key", "--vault", loss_vault, "--key-file", keyB2_path, "--label", "only-B", "--json"])
        res = run(["rotate", "--vault", loss_vault, "--from-key-id", kidA, "--to-key-id", kidB2,
                   "--backup-dir", loss_dir, "--apply"])
        check("key-loss: rotate with missing old key A fails closed (exit 2), file untouched, no output",
              res.returncode == 2 and sha256_file(lost) == lost_before and not (loss_dir / "backup-under-A.old-key-A.osmbackup").exists(),
              (res.stderr or "").strip()[:180])
        res = run(["verify-backup", "--file", lost, "--key-file", keyB2_path])
        check("key-loss: backup under lost key A cannot be decrypted with available key B (exit 3)",
              res.returncode == 3, (res.stderr or "").strip()[:140])
        res = run(["verify-backup", "--file", lost, "--key-file", keys_work / "no-such-key.key"])
        check("key-loss: missing key file fails closed (exit 2)", res.returncode == 2, (res.stderr or "").strip()[:140])

        # retire/destroy: A in DR vault is retired; destroy is gated by --confirm
        dr_keyA_file = dr_vault / "keys" / ("%s.key" % kidA)
        res = run(["retire-key", "--vault", dr_vault, "--key-id", kidA, "--destroy"])
        check("destroy key without --confirm rejected (exit 2), key retained",
              res.returncode == 2 and dr_keyA_file.is_file(), (res.stderr or "").strip()[:140])
        res, des = jrun(["retire-key", "--vault", dr_vault, "--key-id", kidA, "--destroy", "--confirm", "--json"])
        check("destroy retired key A with --confirm removes key file (break-glass/compromise revocation)",
              res.returncode == 0 and des and des["state"] == "destroyed" and not dr_keyA_file.is_file(),
              (res.stderr or "").strip()[:140])
        res = run(["verify-backup", "--file", clean, "--key-file", dr_keyA_file])
        check("after destroying A: backups under A no longer unlockable from vault (missing key exit 2)",
              res.returncode == 2, (res.stderr or "").strip()[:140])
        res = run(["rotate", "--vault", dr_vault, "--from-key-id", kidA, "--to-key-id", kidB2,
                   "--file", old_copies[0], "--out", base / "should-not-exist.osmbackup"])
        check("after destroying A: rotation of old-A backup fails closed, no output",
              res.returncode == 2 and not (base / "should-not-exist.osmbackup").exists(), (res.stderr or "").strip()[:140])

        # ---- 9. key material never appears in this script's console log ----
        blob = "\n".join(LOGLINES)
        leaked = [k for k in secrets_seen if k and k in blob]
        check("no key/passphrase material appears in the test console log", not leaked, "checked %d secrets" % len(secrets_seen))

    finally:
        shutil.rmtree(base, ignore_errors=True)

    passed = sum(1 for c in CHECKS if c["status"] == "PASS")
    failed = sum(1 for c in CHECKS if c["status"] == "FAIL")
    result = {
        "suite": "opensmith-backup-vault-unit",
        "started_utc": started,
        "finished_utc": utcnow(),
        "host": {"platform": sys.platform, "python": sys.version.split()[0]},
        "vault_cli": str(VAULT.relative_to(ROOT)),
        "checks": CHECKS,
        "summary": {"total": len(CHECKS), "passed": passed, "failed": failed, "status": "PASS" if failed == 0 else "FAIL"},
        "note": "synthetic envelopes only; no database, no API, no cloud; temporary key material was deleted",
    }
    ART.mkdir(parents=True, exist_ok=True)
    (ART / "vault-unit-results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    LOGS.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(LOGLINES) + "\n", encoding="utf-8")
    print("vault unit tests: %d/%d PASS, %d FAIL" % (passed, len(CHECKS), failed))
    for c in CHECKS:
        if c["status"] == "FAIL":
            print("  FAIL: %s :: %s" % (c["name"], c["detail"]))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
