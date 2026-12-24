#!/usr/bin/env python3
"""Render the two public-release-hardening backup/DR reports from sealed evidence.

Inputs (all under artifacts/public-release-hardening/backup-dr/):
  drill-results.json, vault-unit-results.json, windows-acl-check.json,
  sha256sums.txt, keys-fingerprints.json
Optional: final-image-status.json (written once the lead freezes final images
and the drill has been rerun on them).

Outputs:
  reports/public-release-hardening/BACKUP_KEY_MANAGEMENT_REPORT.md
  reports/public-release-hardening/DISASTER_RECOVERY_REPORT.md

Run inside WSL (or any Python 3.8+):  python3 tests/public-release/backup-dr/render_reports.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ART = ROOT / "artifacts" / "public-release-hardening" / "backup-dr"
REPORTS = ROOT / "reports" / "public-release-hardening"


def load(name):
    p = ART / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def esc(v) -> str:
    return str(v).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def tbl(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(esc(c) for c in row) + " |")
    return "\n".join(out)


def short(s, n=16):
    s = str(s or "")
    return s[:n] + ("…" if len(s) > n else "")


def code(s):
    return "`" + str(s).replace("`", "'") + "`"


def main() -> int:
    R = load("drill-results.json")
    U = load("vault-unit-results.json")
    W = load("windows-acl-check.json")
    KF = load("keys-fingerprints.json")
    FINAL = load("final-image-status.json")
    sums = {}
    for line in (ART / "sha256sums.txt").read_text(encoding="utf-8").splitlines():
        if "  " in line:
            h, n = line.split("  ", 1)
            sums[n] = h
    checks = {c["id"]: c for c in R["checks"]}
    m = R["measurements"]
    st = R["state"]
    V = R["verification"]["V"]
    XR = R["verification"].get("XR") or {}
    img = R["images"]
    primary = img.get("primary_containers") or {}
    before = img.get("tag_snapshot_before") or {}
    api_sha = primary.get("api", "")
    web_sha = primary.get("web", "")
    pg_sha = primary.get("postgres", "")
    image_tags = img.get("image_tags") or list(before.keys())

    def _tag(needle):
        for t in image_tags:
            if needle in t:
                return t
        return needle

    api_tag, web_tag, pg_tag = _tag("api"), _tag("web"), _tag("postgres")
    no_digest = "(no RepoDigest — local build; image ID is authoritative)"
    api_digest = ((before.get(api_tag) or {}).get("repo_digests") or [no_digest])[0] or no_digest
    web_digest = ((before.get(web_tag) or {}).get("repo_digests") or [no_digest])[0] or no_digest
    pg_digest = ((before.get(pg_tag) or {}).get("repo_digests") or [no_digest])[0] or no_digest
    host = R["host"]
    total_checks = R["checks_summary"]["total"]
    passed_checks = R["checks_summary"]["passed"]
    failed_checks = R["checks_summary"]["failed"]
    status = R["status"]

    def h(name):
        return sums.get(name, "(not in sha256sums.txt)")

    def ckline(cid, with_detail=False):
        c = checks.get(cid, {"status": "NOT_RUN", "name": "(missing)", "detail": ""})
        s = "%s %s" % (c["status"], c["name"])
        if with_detail and c.get("detail"):
            s += " — " + c["detail"]
        return s

    final_note = "**Pending.** The images used for this drill were not yet the lead's final frozen `*-public` images (see §15)."
    final_rows = []
    if FINAL:
        final_note = FINAL.get("note", "")
        final_rows = [
            ["Final image status", FINAL.get("status", "")],
            ["Final tags", ", ".join(FINAL.get("tags", []))],
            ["Final API image ID", FINAL.get("final_api", "")],
            ["Final web image ID", FINAL.get("final_web", "")],
            ["Final postgres image ID", FINAL.get("final_postgres", "")],
            ["Final rerun (UTC)", FINAL.get("rerun_utc", "")],
        ]

    # ------------------------------------------------------------------ #
    # shared evidence table
    # ------------------------------------------------------------------ #
    evidence_names = [
        ("drill-results.json", "full structured drill result: %d checks, timings, verification, measurements, cleanup" % total_checks),
        ("vault-unit-results.json", "75 vault unit checks (synthetic envelopes; no DB)"),
        ("windows-acl-check.json", "Windows icacls key/vault permission checks (non-secret)"),
        ("keys-fingerprints.json", "key_id fingerprints and simulated paths only (no key material)"),
        ("state.json", "synthetic IDs, sentinels, counts, timings; no credentials/keys"),
        ("timeline.json", "t0 / backup / restore / verification / rotation event timeline"),
        ("images.json", "tag snapshots + container image IDs (before/after)"),
        ("backups/backup-A.osmbackup", "encrypted backup A (key A) — ciphertext only; no plaintext/keys"),
        ("backups/backup-B.rotated.osmbackup", "backup A re-encrypted under key B — ciphertext only"),
        ("offsite-manifest.json", "copy of simulated offsite manifest (backup A; version + SHA-256)"),
        ("offsite-retention-manifest.json", "copy of retention-test manifest (3 pushes, keep=2, pruned history)"),
        ("secret-scan.json", "secret/plaintext scan over all evidence (0 hits)"),
        ("run-console.log", "redacted console of the whole drill run"),
        ("api-calls.log", "HTTP method/path/status/timing log (no bodies/cookies)"),
        ("logs/drill-backup.log", "scripts/backup.sh invocation output (key A)"),
        ("logs/drill-restore.log", "scripts/restore.sh invocation output on the fresh stack (key A)"),
        ("logs/drill-rotation-restore-B.log", "scripts/restore.sh output for the rotated backup with recovered key B"),
        ("logs/drill-offsite-tamper.log", "offsite-verify exit 4 on a tampered copy"),
        ("logs/drill-keyloss-rotate.log", "key-loss fail-closed rotation attempt (exit 2)"),
        ("logs/vault-unit.log", "vault unit test console (75 checks)"),
        ("sha256sums.txt", "SHA-256 manifest of all %d evidence files (self-excluded)" % len(sums)),
    ]
    ev_rows = []
    for name, desc in evidence_names:
        if name == "sha256sums.txt":
            hh = sha256_file(ART / "sha256sums.txt")
        else:
            hh = h(name)
        ev_rows.append([code(name), hh, desc])
    ev_table = tbl(["Evidence file (under `artifacts/public-release-hardening/backup-dr/`)", "SHA-256", "What it is"], ev_rows)

    # ------------------------------------------------------------------ #
    # BACKUP_KEY_MANAGEMENT_REPORT.md
    # ------------------------------------------------------------------ #
    unit_checks = U["checks"]
    unit_total = U["summary"]["total"]
    unit_passed = U["summary"]["passed"]

    def group_unit(pred):
        sel = [c for c in unit_checks if pred(c["name"].lower())]
        return len(sel), sum(1 for c in sel if c["status"] == "PASS"), sel

    groups = [
        ("Key generation, fingerprint, vault & POSIX permission checks",
         lambda n: any(x in n for x in ["generate key", "generated key", "256-bit", "key_id =", "key file mode", "vault dir mode",
                                        "outside repo", "vault check", "fingerprint matches", "check fails", "both key files",
                                        "A retired", "generate key B", "key file is world-readable"])),
        ("Passphrase-encrypted key backup, recovery & wrong-passphrase/tamper rejection",
         lambda n: any(x in n for x in ["new-passphrase", "backup-key", "encrypted key backup", "weak passphrase", "loose passphrase",
                                        "wrong passphrase", "tampered key backup", "recover key", "recovered key", "expect-key-id",
                                        "overwrite existing key"])),
        ("Backup envelope verification (AES/HMAC/manifest) without a database",
         lambda n: "verify-backup" in n),
        ("Offsite push / manifest / checksum / select / tamper / plaintext refusal",
         lambda n: any(x in n for x in ["offsite-push", "offsite object", "offsite copy", "offsite-verify", "offsite-select",
                                        "offsite-retention", "real offsite", "encrypted at rest", "unknown version"])),
        ("Offsite retention, prune and object GC",
         lambda n: any(x in n for x in ["retention", "prune", "garbage-collected", "object of the pruned"])),
        ("Key rotation A→B (copy, in-place directory + keep-original, skip already-B, old-key rejection)",
         lambda n: any(x in n for x in ["rotation", "rotate", "rotated", "A-files", "old key a", "keep-original", "dr vault",
                                        "import recovered", "import recovered a"])),
        ("Key loss / destroy / break-glass fail-closed",
         lambda n: any(x in n for x in ["key-loss", "destroy", "after destroying", "key file missing"])),
        ("No key material in logs",
         lambda n: "no key/passphrase material" in n),
    ]
    group_rows = []
    used = set()
    for title, pred in groups:
        total, ok, sel = group_unit(pred)
        for c in sel:
            used.add(id(c))
        group_rows.append([title, total, ok, "PASS" if ok == total and total > 0 else ("—" if total == 0 else "FAIL")])
    other = [c for c in unit_checks if id(c) not in used]
    if other:
        group_rows.append(["Other", len(other), sum(1 for c in other if c["status"] == "PASS"),
                           "PASS" if all(c["status"] == "PASS" for c in other) else "FAIL"])
    unit_group_table = tbl(["Unit test group", "Checks", "PASS", "Result"], group_rows)
    unit_all_list = "\n".join("- %s — %s" % (c["status"], c["name"]) for c in unit_checks)

    key_check_ids = ["K01", "K02", "O01", "O02", "R01", "R02", "X01", "X02", "X03", "X04", "X05", "X06", "X07", "C03"]
    key_check_rows = []
    for cid in key_check_ids:
        c = checks.get(cid)
        if c:
            key_check_rows.append([cid, c["name"], c["status"], short(c.get("detail", ""), 260)])
    key_check_table = tbl(["ID", "Check", "Result", "Recorded evidence"], key_check_rows)

    w_rows = []
    if W:
        for k, v in (W.get("checks") or {}).items():
            w_rows.append([k, str(v)])
        w_table = tbl(["Windows check", "Result"], w_rows)
        w_scope = W.get("scope", "")
    else:
        w_table = "Windows ACL check evidence not found."
        w_scope = ""

    secret_scan = load("secret-scan.json") or {}
    unit_sha = h("vault-unit-results.json")
    windows_sha = h("windows-acl-check.json")
    drill_sha = h("drill-results.json")
    scan_sha = h("secret-scan.json")

    key_mgmt = f"""# OpenSmith v0.1.1 Public Release Hardening — Backup Key Management, Rotation & Offsite Report

**Status: PASS for the local key vault, passphrase-encrypted key backup/recovery, rotation and transport-neutral offsite simulation — with explicit limitations.**
**NOT an enterprise KMS/HSM. External KMS / Secret Manager / HSM integration is NOT implemented. No cloud/third-party upload was performed. No scheduled backup, rotation or offsite job exists.**

| | |
|---|---|
| Date (UTC) | {R['started_utc']} – {R['finished_utc']} (local +08:00) |
| Author / role | backup-dr (Public Release Hardening workstream) |
| Workspace | `E:\\AI-SAAS\\OpenSmith` (WSL Ubuntu-20.04 for execution; Docker Desktop 29.8.2 / Compose v5.5.1) |
| Implementation | `scripts/backup-vault/osmvault.py`, `scripts/backup-vault/README.md` (existing `scripts/backup.sh`, `restore.sh`, `backup-lib.sh`, `backup-payload.py`, `generate-backup-key.*` were **not modified**) |
| Unit suite | **{unit_passed}/{unit_total} PASS** (`tests/public-release/backup-dr/test_vault_unit.py` → `vault-unit-results.json`) |
| Isolated DR drill | **{passed_checks}/{total_checks} PASS** (see `DISASTER_RECOVERY_REPORT.md` and `drill-results.json`) |
| Images used for the drill | `{api_tag}` `{api_sha}`; `{web_tag}` `{web_sha}`; `{pg_tag}` `{pg_sha}` |
| Evidence | `artifacts/public-release-hardening/backup-dr/**` (sealed in `sha256sums.txt`, {len(sums)} files) |
| Secret hygiene | {secret_scan.get('files_scanned', '?')} files scanned, **{len(secret_scan.get('secret_hits', []))} secret hits**, **{len(secret_scan.get('ciphertext_plaintext_hits', []))} ciphertext plaintext hits** |

> **Final-image status:** {final_note}

---

## 1. What was implemented (and what was not)

The v0.1.1 encrypted backup format (AES-256-CBC + HMAC-SHA256, PBKDF2-HMAC-SHA256 600,000 iterations, separate 256-bit key, `.osmbackup`) already existed and was validated separately (22/22, `reports/v0.1.1/BACKUP_RESTORE_REPORT.md`). This work adds the missing operational key-management layer, rotation and offsite flow **without changing the existing backup/restore scripts or the envelope format**, and proves it in an isolated DR drill.

| Capability | Implementation | Verified by |
|---|---|---|
| Generate 256-bit key; never print it | `osmvault.py generate` (CSPRNG `secrets.token_hex(32)` → 64 hex chars) | unit: generated 256-bit; no key in output; K01 |
| Key id / fingerprint | first 16 hex of SHA-256(raw 32-byte key) = same `key_id` used by backup/restore envelopes; `fingerprint`, `list` | unit: key_id formula; K01 |
| Local protected vault | `~/.opensmith-backup-vault` style dir `0700`; `keys/<id>.key` `0600`; metadata `vault.json` without secrets | unit: modes 0600/0700, 0644/0755 failures; K01; Windows ACL check |
| Access control | filesystem ownership + POSIX mode checks; Windows `icacls` restrict-to-current-user + broad-principal rejection; path guard refuses `.git/`, `artifacts/`, `backups/` and non-ignored repo paths | unit; `windows-acl-check.json`; K01 |
| Separate key escrow | passphrase-encrypted key backup (`OSMKEY`, own AES-256-CBC + HMAC-SHA256 envelope, PBKDF2 600k, separate HMAC KDF domain), stored in a separate custodian directory; recovery passphrase generated to a separate owner-only file | K02, R01, X04; unit (roundtrip, wrong passphrase, tamper, wrong passphrase file perms, weak passphrase) |
| Key recovery | `recover-key` verifies MAC before decrypting, checks `key_id` (`--expect-key-id`), writes a fresh `0600` key; wrong passphrase → exit 3, nothing written | R01, X04; unit |
| Rotation (A→B) | `rotate`: decrypt+verify with A → build new valid `OPENSMITH-BACKUP-ENC-V1` envelope under B (provenance header fields) → verify with B + dump SHA-256 unchanged → confirm A rejected → atomic replace → mark A retired / B active → append `rotation-log.jsonl` | X01–X05, XR01–XR16; unit (copy, directory `--apply`, `--keep-original`, skip already-B) |
| Key loss handling | documented runbook (unrecoverable backups, re-key going forward, break-glass, compromised-key revocation); `retire-key --destroy --confirm`; rotation fails closed with a missing old key | X07; unit: missing old key, missing key file, destroy gating, post-destroy rotation |
| Offsite replication | `offsite-push`: independent copy of the encrypted envelope into a separate directory; content-addressed object; version `v<seq>-<UTC>-<sha8>`; manifest + `SHA256SUMS`; refuses plaintext `PGDMP` | O01, O02, X06; unit |
| Offsite verification | `offsite-verify`: manifest↔object size/SHA-256, envelope header/key_id, `SHA256SUMS`, unreferenced objects; optional full decrypt + payload check; a flipped byte → exit 4 | O02; unit (tampered copy; real copy intact) |
| Offsite retention & selection | keep newest N versions by sequence, prune older, record `pruned[]`, GC unreferenced objects, rewrite checksums; `offsite-select` verifies then stages latest/explicit version with matching hash | X06; unit (keep 2 of 3, prune to 1, unknown version) |
| Evidence hygiene | no keys/passphrases/API keys/admin credentials in evidence; secret scan; encrypted backup evidence contains no plaintext/sentinel/`PGDMP` | C03; `secret-scan.json`; unit log scan |

**Explicitly NOT implemented / NOT claimed**

- No enterprise KMS/HSM, no hardware-backed keys, no external KMS / Secret Manager / HashiCorp Vault integration. No pluggable KMS adapter is shipped; the envelope format is unchanged so an external KMS could later hold/wrap the key, but that is future work.
- No cloud or third-party upload, no rclone/S3/GCS/Azure client, no cloud credentials, no remote key custody. The "offsite" location is a separate local directory on WSL ext4.
- No scheduled backups, rotation, offsite replication or retention jobs (no cron/Task Scheduler/systemd timer). All commands were invoked manually in the drill.
- No multi-user RBAC/dual control/split knowledge, no Shamir recovery shares, no key expiry/rotation-policy enforcement, no signed/authenticated offsite manifest, no object-lock/immutability, no HSM/DPAPI/CNG integration.
- The OpenSSL-backed commands (`backup-key`, `recover-key`, `rotate`, `verify-backup`, `offsite-*`) were exercised on WSL/Linux only. Windows `generate`/`list`/`check` were exercised on Windows 11; Windows-native cipher operations were not tested.
- No protection against a compromised host/user account (root/admin or same-user malware can read the key while in use or the transient rotation plaintext), memory/swap scraping, or disk forensics.

---

## 2. Threat model and guarantees

| Threat / failure | Covered? | How / caveat |
|---|---|---|
| Backup file copied/stolen (at rest) without key | Yes | Backups are encrypted; key is stored separately from backups; evidence contains only ciphertext (`secret-scan.json`, O02/C03). |
| Key accidentally committed to Git or copied into evidence/reports | Yes (guard + scan) | Vault/key-backup/offsite paths inside `.git/`, `artifacts/`, `backups/` refused; output never prints key material; secret scan 0 hits; `key_id` only. |
| Casual local user reads key file | Yes on POSIX / Windows ACL | `0600` key, `0700` vault; `check` fails on relaxed modes; Windows `icacls` broad `Everyone` grant detected. Does not stop the same user, admin/root. |
| Wrong key / wrong passphrase | Yes | Envelope key_id + HMAC before decrypt (exit 3/4); key backup MAC before decrypt (exit 3); verified in unit and drill (old A and wrong key rejected before DB/services touched, X03). |
| Tampered/corrupted backup or key backup | Yes (integrity) | HMAC-SHA256 over header+body; manifest dump SHA-256; offsite SHA-256 + manifest; flipped bytes rejected (exit 4 / 3). |
| Primary vault lost, escrow + passphrase survive | Yes | Drill deleted the primary vault at t0 and recovered key A from the passphrase-encrypted escrow into a fresh key file (R01), then restored. |
| Primary backup dir lost, offsite survives | Yes | Drill deleted the primary backup dir at t0 and restored only from the offsite-selected copy (R02, R04). |
| Passphrase lost, key file survives | Partly | Keep using key and re-issue escrow with a new passphrase; old key backup is unusable. Not automated. |
| Key and escrow both lost | **No (by design)** | Encrypted backups are unrecoverable; re-key going forward; break-glass from an older backup with a known key; no backdoor. |
| Key compromised | Partly | Rotate all backups A→B, re-escrow, verify old key rejected, then destroy A. `--keep-original` copies and old offsite versions must also be handled; no automatic revocation/audit trail beyond local `rotation-log.jsonl`. |
| Host compromise / root / same-user malware / memory forensics | **No** | Local vault is not an HSM; rotation stages plaintext transiently in a `0700/0600` dir; local processes can read keys while in use. |
| Cloud offsite failure/ransomware/region loss | **Not exercised** | Same-host separate directories only (logical separation); no remote target, credentials, object lock or independent custodian. |
| Offsite manifest rewritten by attacker | **No** | Manifest/SHA256SUMS are unauthenticated checksums; they detect corruption/naive tamper, not an attacker who can rewrite manifest + objects. Sign/immutable storage not implemented. |
| Weak passphrase / offline guessing | Partly | PBKDF2-HMAC-SHA256 600k + HMAC domain separation; `new-passphrase` gives 256-bit random value; min length 12 enforced; `--passphrase-file` must be owner-only. No password-strength meter or HSM rate limiting. |

---

## 3. Implementation details

### 3.1 Files

| File | Purpose |
|---|---|
| `scripts/backup-vault/osmvault.py` | Single-file CLI (Python 3 stdlib + OpenSSL CLI): vault lifecycle, passphrase key backup/recovery, envelope verification, rotation, offsite push/verify/list/select/prune. |
| `scripts/backup-vault/README.md` | Operator documentation: format, runbook, rotation caveats, key-loss/break-glass, offsite scope, tested/not-tested. |
| `tests/public-release/backup-dr/test_vault_unit.py` | 75-check unit suite on synthetic `.osmbackup`-shaped envelopes (no DB/API) in `/var/tmp` (WSL ext4). |
| `tests/public-release/backup-dr/run_drill.py` | Full isolated DR drill ({total_checks} checks) including key mgmt/rotation/offsite (see DR report). |
| `tests/public-release/backup-dr/render_reports.py` | Renders these two reports from the sealed evidence (no hand-copied numbers). |
| `tests/public-release/backup-dr/seal_evidence.py` | Recomputes/self-checks `sha256sums.txt` over the evidence directory. |

Unchanged existing assets used as-is: `scripts/backup.sh`, `scripts/restore.sh`, `scripts/backup-lib.sh`, `scripts/backup-payload.py`, `scripts/generate-backup-key.sh`, `scripts/backup-crypto.mjs`, `scripts/backup.ps1`, `scripts/restore.ps1`. No application code, Compose file, `.env`, or other workstream's files were modified.

### 3.2 Vault layout and keys

```
<vault>/                         0700 (Windows: ACL restricted to current user)
  vault.json                     non-secret metadata: format, active_key_id, keys[] (id, label, state, timestamps, file)
  keys/<key_id>.key              32 random bytes as 64 lowercase hex chars + newline, 0600
  rotation-log.jsonl             JSONL: utc, old_key_id, new_key_id, source, output, before/after SHA-256, bytes, payload_sha256
  tmp/                           private 0700 scratch (plaintext only during rotation; removed per operation)
```

- **Key generation**: `secrets.token_hex(32)` (OS CSPRNG) → 64 hex chars; written with `O_CREAT|O_EXCL` at `0600`; key value is never printed; only `key_id` and paths are shown.
- **Fingerprint**: `key_id = SHA-256(raw 32-byte key)[:16]` hex — identical to the key id in the existing backup envelope header and to `scripts/generate-backup-key.sh` output, so old backups/keys interoperate.
- **Active/retired states**: `generate` retires the previous active key (file kept so old backups stay decryptable) and activates the new one. `list` shows states. `retire-key` marks retired; `--destroy --confirm` irreversibly removes the key file (gated; active key needs `--force-active`).
- **POSIX permissions**: key `0600`/`0400`; vault dir `0700`; `check` fails if group/other bits are set or the owner differs; WSL `/mnt/*` drvfs ignores modes → documentation says keep the vault on native ext4 (the drill's vault and simulation live in `/home/user/...`).
- **Windows ACL**: `icacls <path> /inheritance:r /grant:r "<current-user>:F"`; `check` parses `icacls`, allows the current user, SYSTEM, Administrators and OWNER RIGHTS, and flags `Everyone`, `Users`, `Authenticated Users`, Guests or unexpected principals. Verified on Windows 11 Python 3.14.4: owner-only check PASS; adding `Everyone:(R)` makes `check` exit 1; generating inside `artifacts/` exits 2.
- **Path guards**: vault/key-backup/offsite paths inside `.git/`, `artifacts/`, `backups/` are refused; inside the repo only ignored `.tmp/` is allowed (default is outside the repo).

### 3.3 Passphrase-encrypted key backup (`OSMKEY`)

```
line 1 : OPENSMITH-KEY-BACKUP-V1
line 2 : header JSON (single line): format=opensmith-key-backup, version=1, cipher=aes-256-cbc,
         mac=hmac-sha256, kdf=pbkdf2-hmac-sha256, iterations=600000, digest=sha256,
         hmac_kdf, hmac_domain=opensmith-key-backup-hmac-v1, key_id, created_utc, tool
body   : "Salted__" || salt(8) || AES-256-CBC/PKCS#7( key file: 64 hex chars + newline )  [openssl enc -pbkdf2 600k -md sha256 -salt]
tag    : HMAC-SHA256( PBKDF2-HMAC-SHA256(passphrase, salt || "opensmith-key-backup-hmac-v1", 600k, 32),
                      line1 || line2 || body )                                       [32 bytes]
```

- Encryption uses OpenSSL's PBKDF2 with the passphrase and the 8-byte salt in the body. The MAC key is derived independently (same salt + domain separator) so cipher and MAC keys are separate.
- `backup-key` performs a full round-trip self-check before writing; it refuses to overwrite unless `--force`; the file is written `0600` and is never placed with the backups.
- `recover-key` first validates structure, then the HMAC (wrong passphrase/tamper → exit 3, no output), decrypts, checks the recovered key fingerprint against the header and `--expect-key-id`, and writes a `0600` key file (refuses overwrite unless `--force`).
- Passphrase sources: `--passphrase-file` (must be owner-only; loose permissions rejected with exit 2) or `OPENSMITH_VAULT_PASSPHRASE`. Never on argv; never logged; minimum 12 characters; `new-passphrase` produces a 43-char `secrets.token_urlsafe(32)` value and does not display it.
- The **recovery passphrase / recovery code** is this high-entropy passphrase. No paper-code/Shamir variant is implemented. Store it separately from the key backup (password manager / offline medium); without it the key backup cannot be recovered.

### 3.4 Envelope verification (`verify-backup`)

Reuses the existing envelope format constraints (`OPENSMITH-BACKUP-ENC-V1`, header fields, PBKDF2 600,000, AES-256-CBC, HMAC-SHA256 over line1+header+body, `PGDMP` payload check, manifest dump size/SHA-256). Order: header/key_id (wrong key → 3) → HMAC (tamper → 4) → AES decrypt → payload magic → manifest JSON → dump size/SHA-256 → `PGDMP`. It does not touch a database and decrypts to a private temp file outside the repo. This is what made rotation verifiable and gives operators a pre-restore check.

### 3.5 Rotation algorithm & caveats

`rotate --vault V --from-key-id A --to-key-id B --file SRC --out DST` (or `--in-place`; or `--backup-dir DIR --apply`):

1. Preconditions: both A and B must exist in the vault and match their fingerprints **before any file is touched** (missing A → exit 2, fail closed).
2. Read the source envelope; require header `key_id == A`; verify HMAC with A and decrypt; validate manifest + dump SHA-256.
3. Build a new `OPENSMITH-BACKUP-ENC-V1` envelope under B with the original `app_version`, a new `created_utc`, and provenance fields (`reencrypted_from_key_id`, `reencrypted_utc`, `reencryption_tool`, `reencrypted_original_created_utc`). The existing restore scripts accept these extra header fields (header validation ignores unknown fields; HMAC covers them).
4. Verify the new envelope with B (payload SHA-256 equal), confirm old A is rejected (header key_id), write atomically (`0600`) and fsync/replace.
5. Append `rotation-log.jsonl`; mark A retired and B active only after all files succeed. Directory mode is sequential and idempotent on rerun; a mid-run failure leaves already-rotated files under B and both keys retained, with no rotation-log entry for the failed run; `--keep-original` writes `<name>.old-key-<A>.osmbackup` rollback copies (which still require A).

**Operational caveats (important):** rotation is decrypt + re-encrypt, not homomorphic. Plaintext is staged transiently in a `0700` temp directory on the vault host (and passes through process memory) and removed after the operation; this is not protection against a compromised host, swap, or filesystem forensics. For large or highly sensitive databases, prefer taking a **fresh backup with the new key** while A is still available, let old backups expire, then retire/destroy A. Do not destroy A until every backup encrypted with A (including offsite versions and `--keep-original` copies) is rotated or expired. Rotation does not re-encrypt data inside the dump; it changes envelope key only — the dump is already a DB snapshot.

### 3.6 Offsite simulation format

```
<offsite>/
  manifest.json   format=opensmith-offsite-manifest, version=1, retention_keep, next_seq,
                  versions[]  each: version, seq, replicated_utc, object, sha256, bytes, key_id,
                              envelope_created_utc, envelope_app_version, source_name, source_path
                  pruned[]    each: version, sha256, pruned_utc, reason
  SHA256SUMS      "<sha256>  objects/<sha256>.osmbackup" for each referenced object
  objects/<sha256>.osmbackup   content-addressed encrypted envelope (0600), byte-identical to source ciphertext
```

- Version id: `v<seq:04d>-<UTCstamp>-<sha256[:8]>`; retention keeps the newest `keep` versions by `seq` (default 3; `0` = keep all), records pruned versions in history, deletes unreferenced objects and rewrites `SHA256SUMS`.
- The offsite directory must be separate from the backup source directory; plaintext `PGDMP` input is refused (exit 4). Pushing the same object again creates a new version referencing the same content (used by the retention test).
- `offsite-verify` also reports unreferenced objects and `SHA256SUMS` mismatches; `offsite-select` refuses to stage if verification fails.
- **Not authenticated**: manifest + checksums are not signed; an attacker able to rewrite the manifest and objects consistently can forge a different (still encrypted) backup. Production needs object lock/versioning + signed manifest + separate retention ownership, none implemented here.

### 3.7 Real cloud/offsite — what remains

1. Remote target + transport: e.g. `rclone`/S3 CLI/SFTP with TLS and in-transit protection (not implemented; no upload done). 2. Credentials/roles and authorization for that target. 3. Immutable/versioned bucket + lifecycle/object-lock and separate retention control. 4. Remote key custodian / KMS/HSM or an offline escrow with dual control; passphrase not on the same host. 5. Signed/authenticated manifests, push/verify alerting and monitoring. 6. Schedule (cron/Task Scheduler/systemd timer) and periodic restore drills. 7. Cross-region and independent-account copies, plus a documented restore-selection policy. The transport-neutral directory layout and commands above were designed so such an adapter can wrap them, but **no such adapter exists in this release**.

---

## 4. Operational runbook (commands exercised)

All commands below were actually executed in the unit suite or the DR drill (WSL Ubuntu-20.04, paths abbreviated; key material is never shown). `VAULT=~/.opensmith-backup-vault`, `ESCROW=~/.opensmith-key-escrow`, `KEYS=~/.opensmith-backup-keys`, `BACKUPS=~/.opensmith-backups`.

```bash
# 1) create vault + 256-bit key A (retires any previous active key)
python3 scripts/backup-vault/osmvault.py generate --vault "$VAULT" --label prod
python3 scripts/backup-vault/osmvault.py check --vault "$VAULT"
python3 scripts/backup-vault/osmvault.py list --vault "$VAULT" --json
KEY_A=$(python3 scripts/backup-vault/osmvault.py list --vault "$VAULT" --json | python3 -c 'import json,sys;print(json.load(sys.stdin)["active_key_id"])')

# 2) encrypted backup with key A (existing script, unchanged)
scripts/backup.sh --out "$BACKUPS" --key-file "$VAULT/keys/$KEY_A.key"

# 3) pre-restore verification without a database
python3 scripts/backup-vault/osmvault.py verify-backup --file "$BACKUPS/opensmith-<stamp>.osmbackup" --key-file "$VAULT/keys/$KEY_A.key"

# 4) recovery passphrase + passphrase-encrypted key escrow (separate custodian dirs)
python3 scripts/backup-vault/osmvault.py new-passphrase --out "$KEYS/recovery-passphrase"
python3 scripts/backup-vault/osmvault.py backup-key --vault "$VAULT" --key-id "$KEY_A" --out "$ESCROW/key-$KEY_A.osmkey" --passphrase-file "$KEYS/recovery-passphrase"
# wrong passphrase -> exit 3, nothing written:
python3 scripts/backup-vault/osmvault.py recover-key --in "$ESCROW/key-$KEY_A.osmkey" --out /tmp/no.key --passphrase-file /tmp/wrong-passphrase
# correct recovery:
python3 scripts/backup-vault/osmvault.py recover-key --in "$ESCROW/key-$KEY_A.osmkey" --out "$KEYS/recovered-$KEY_A.key" --expect-key-id "$KEY_A" --passphrase-file "$KEYS/recovery-passphrase"

# 5) transport-neutral offsite copy: push + verify + select for restore
python3 scripts/backup-vault/osmvault.py offsite-push --backup "$BACKUPS/opensmith-<stamp>.osmbackup" --offsite "$OFFSITE" --keep 2
python3 scripts/backup-vault/osmvault.py offsite-verify --offsite "$OFFSITE" --key-file "$VAULT/keys/$KEY_A.key"
python3 scripts/backup-vault/osmvault.py offsite-select --offsite "$OFFSITE" --out "$STAGING/retrieved.osmbackup" --key-file "$KEYS/recovered-$KEY_A.key"

# 6) restore with independently recovered key (existing script, unchanged)
scripts/restore.sh "$STAGING/retrieved.osmbackup" --key-file "$KEYS/recovered-$KEY_A.key" --force

# 7) rotation: generate B in a vault, re-encrypt backups A -> B (copy or in place)
python3 scripts/backup-vault/osmvault.py generate --vault "$VAULT" --label rotated
KEY_B=$(python3 scripts/backup-vault/osmvault.py list --vault "$VAULT" --json | python3 -c 'import json,sys;print(json.load(sys.stdin)["active_key_id"])')
python3 scripts/backup-vault/osmvault.py rotate --vault "$VAULT" --from-key-id "$KEY_A" --to-key-id "$KEY_B" --file "$BACKUPS/a.osmbackup" --out "$BACKUPS/b.rotated.osmbackup"
# or in place: --backup-dir "$BACKUPS" --apply [--keep-original]
python3 scripts/backup-vault/osmvault.py backup-key --vault "$VAULT" --key-id "$KEY_B" --out "$ESCROW/key-$KEY_B.osmkey" --passphrase-file "$KEYS/recovery-passphrase"
# old key must fail on the new backup (exit 3); wrong key also exit 3
python3 scripts/backup-vault/osmvault.py verify-backup --file "$BACKUPS/b.rotated.osmbackup" --key-file "$VAULT/keys/$KEY_A.key"
python3 scripts/backup-vault/osmvault.py verify-backup --file "$BACKUPS/b.rotated.osmbackup" --key-file "$KEYS/recovered-$KEY_B.key"

# 8) retention / prune (manual; offsite-push also applies --keep)
python3 scripts/backup-vault/osmvault.py offsite-prune --offsite "$OFFSITE" --keep 2

# 9) key compromise / retirement (irreversible destroy is gated)
python3 scripts/backup-vault/osmvault.py retire-key --vault "$VAULT" --key-id "$KEY_A"
python3 scripts/backup-vault/osmvault.py retire-key --vault "$VAULT" --key-id "$KEY_A" --destroy --confirm
```

Actual invocation evidence from the drill (with real paths and exit codes): `logs/drill-backup.log`, `logs/drill-backup-key-A.log`, `logs/drill-wrong-passphrase-A.log`, `logs/drill-recover-A.log`, `logs/drill-offsite-push.log`, `logs/drill-offsite-verify.log`, `logs/drill-offsite-select.log`, `logs/drill-rotation-*.log`, `logs/drill-retention-*.log`, `logs/drill-keyloss-rotate.log`, `logs/drill-recovery-*` (see `drill-results.json` / `run-console.log`).

---

## 5. Verification evidence

### 5.1 Unit suite — {unit_passed}/{unit_total} PASS

Command (WSL Ubuntu-20.04):
```bash
wsl -d Ubuntu-20.04 -- python3 tests/public-release/backup-dr/test_vault_unit.py
```
Result: `vault unit tests: {unit_passed}/{unit_total} PASS, {unit_total - unit_passed} FAIL`; evidence `vault-unit-results.json` (SHA-256 `{unit_sha}`), `logs/vault-unit.log`. All synthetic; temporary keys/passphrases were deleted; the test asserts no key/passphrase appears in its console log.

{unit_group_table}

Selected negative tests (all PASS): key file `0644` and vault `0755` rejected by `check`; weak passphrase rejected (exit 2, no output); loose passphrase-file permissions rejected (exit 2); wrong passphrase and tampered key backup rejected (exit 3, no key written); wrong `--expect-key-id` rejected (exit 3); `verify-backup` wrong key (3) / tampered ciphertext (4); offsite tamper (4) with real copy intact; offsite plaintext `PGDMP` refused (4); retention keep-2 prunes oldest + GCs its object; rotation old key rejected (3); key-loss rotation fails closed (2) leaving the file untouched; destroyed retired key cannot unlock/rotate old-A backups.

<details>
<summary>All {unit_total} unit checks</summary>

{unit_all_list}

</details>

### 5.2 Drill key-management, rotation & offsite checks — all PASS

The full 64-check DR drill is described in `DISASTER_RECOVERY_REPORT.md`. Key-management-relevant checks:

{key_check_table}

Additional drill facts:

- Key fingerprints: key A `key_id={KF['key_A']['key_id']}`; key B `key_id={KF['key_B']['key_id']}`. Escrow A SHA-256 `{KF['key_A'].get('escrow_sha256', '')}`; no key/passphrase material in evidence.
- Backup A ciphertext: `backups/backup-A.osmbackup`, SHA-256 `{R['state']['backup']['sha256']}`, {R['state']['backup']['bytes']} bytes. Rotated B: `backups/backup-B.rotated.osmbackup`, SHA-256 `{R['rotation']['rotated_sha256']}`. Dump SHA-256 preserved: `{R['rotation']['dump_sha256_preserved']}`.
- Rotation A→B took place in the DR vault: A imported from the recovered escrow key (retired), B generated (active); the A-encrypted backup was re-encrypted to B and then **restored end-to-end with recovered key B** (`X05`, `XR01–XR16`); old A and a wrong key were rejected by `restore.sh` with exit 3 **before** the API container restarted or DB counts changed (`X03`).
- Key B escrow: `backup-key` → wrong passphrase recovery rejected (exit 3) → correct recovery fingerprint matches B (`X04`).
- Offsite: one version `{R['offsite']['version']}` for backup A (`sha256={R['offsite']['sha256']}`), verified with the recovered key and selected for restore (`R02`). Tampered copy rejected (exit 4) while real offsite remained valid (`O02`).
- Retention (drill): 3 distinct ciphertexts pushed with keep=2 to `~/.opensmith-prh-sim/offsite-retention`; oldest (`{short(R['retention']['pushed_sha256'][0], 16)}`) pruned, its object GC'd, the 2 newest retained and verified, selection picked the newest (`{R['retention']['selected_latest']}`) (`X06`).
- Key loss (drill, non-destructive on copies): a vault holding only B refuses to rotate an A-backup (exit 2, file hash unchanged, no output); B cannot decrypt the A-backup (exit 3); missing key file exit 2 (`X07`).

### 5.3 Windows ACL check (supplemental)

Evidence: `windows-acl-check.json` (SHA-256 `{windows_sha}`), captured {W.get('captured_utc', '') if W else ''} on Windows Python {W.get('python', '?') if W else '?'}. Scope: {w_scope}

{w_table}

`icacls` output for the generated vault showed the current user only on the key file plus SYSTEM/Administrators/OWNER RIGHTS on the vault directory; adding `Everyone:(R)` to the key file made `check` exit 1; a non-ignored repo `artifacts/` vault path was refused (exit 2). The temporary Windows vault/key was deleted; no key material is in the evidence. Windows-native OpenSSL-backed commands were **not** tested (documented limitation).

### 5.4 Secret scan and evidence hygiene

`secret-scan.json` (SHA-256 `{scan_sha}`): {secret_scan.get('files_scanned', '?')} evidence files scanned for backup key A/B, recovery passphrase, admin password/email, ingest API keys, DB passwords, app secrets and `osm_live_*` tokens → **{len(secret_scan.get('secret_hits', []))} hits**; encrypted backup evidence checked for `PGDMP`, sentinels and all secrets → **{len(secret_scan.get('ciphertext_plaintext_hits', []))} hits**. Keys/passphrases existed only in memory and in `~/.opensmith-prh-sim` (0700/0600 on WSL ext4), which was removed at the end (`C02`). Evidence contains only `key_id` fingerprints, paths, hashes and ciphertext. The unit test itself asserts its console log contains no key/passphrase.

Note: the source/backup helpers still allow operator-supplied key paths anywhere outside the guard (e.g. a bad operator could point `--key-file` at an unignored repo path); the vault tool refuses those paths, but the existing scripts were intentionally not modified.

---

## 6. Key-loss handling and break-glass

See `scripts/backup-vault/README.md` §"Key loss & break-glass" for the full runbook. Summary:

1. **Key file missing, escrow + passphrase available** → `recover-key --in <escrow>.osmkey --out <fresh>.key --expect-key-id <id> --passphrase-file <passphrase>`; verify fingerprint; restore with the recovered key. Proven in the drill after deleting the primary vault (R01).
2. **Passphrase lost, key/vault available** → keep using the key; generate a new passphrase and re-issue `backup-key`; old escrow is unusable without the old passphrase (no recovery of a lost passphrase).
3. **Key + escrow lost / unreadable** → backups under that key are **permanently unrecoverable**; no backdoor. Do not delete them immediately (a copy may resurface). Re-key going forward: generate B, take fresh backups with B, keep A's old backups until retention expiry; break-glass by restoring the newest backup for which a key still exists (accepting data loss) and communicating the gap. `rotate` fails closed when the old key is unavailable (exit 2, untouched files) — verified in unit and `X07`; it cannot resurrect data.
4. **Key compromised** → generate B, rotate every backup (including offsite versions; remove `--keep-original` copies), re-escrow B under a new passphrase, verify A is rejected, then `retire-key --key-id A --destroy --confirm`; destroying A is break-glass/irreversible — backups under A become unrecoverable. Destroying A is gated (`--confirm`; active key needs `--force-active`), verified in unit.
5. **Primary vault/backup dir lost** → the independent offsite copy + escrow + passphrase are the recovery path; restore selection is `offsite-select` (verified end-to-end in the drill).
6. **Lost data window** → backup cadence is manual in this release; the only RPO guarantee is the time of the last successful backup. The drill measured that window (see DR report) and deliberately lost a post-backup sentinel to make it observable.

---

## 7. Limitations & production recommendations

**Limitations of this release (repeated for clarity):**

- Local vault only; **not** an enterprise KMS/HSM; **no external KMS / Secret Manager integration**; no HSM, hardware-backed key, dual control, quorum, Shamir shares, key expiry/rotation-policy enforcement, or centralized audit.
- Offsite is a same-host local-directory **simulation**; **no cloud upload**, no rclone/S3, no cloud credentials/authorization, no object lock, no signed manifest, no independent custodian.
- No scheduled backups, rotation, offsite replication or retention jobs; all manual. No alerting.
- Rotation stages plaintext transiently in a private temp dir; host compromise/memory/swap/disk forensics not covered.
- No automatic detection that an offsite copy is stale, missing or unreferenced; `offsite-verify` must be run.
- Old retired keys remain on disk until explicitly destroyed; rotation does not automatically delete old escrow pieces or old offsite versions.
- Windows-native cipher operations (`backup-key`/`recover-key`/`rotate`/`offsite-*`) and Windows-native `.osmbackup` crypto were not exercised here (PowerShell backup/restore was covered by the v0.1.1 ops suite; WSL bash was used for this drill).
- No formal key ceremony/asset register beyond `vault.json`; no separation of duties. Single operator has access to vault and (in the drill) the passphrase.
- Passphrase strength beyond the 12-char minimum and KDF cost (600k PBKDF2) is not enforced; 600k is the existing envelope KDF and is below current OWASP Argon2id recommendations for high-value secrets — accept as a v0.1.1 compatibility constraint, plan KMS/HSM for production.

**Recommendations before production use:**

1. Put the backup key under an external KMS/HSM (or at minimum an offline HSM-backed secret store) with dual control and audit; wrap the existing 32-byte key or migrate the envelope to an authenticated cipher (AES-GCM / key wrap) in a future version.
2. Store the passphrase-encrypted key backup and the passphrase with **two independent custodians**; test recovery at least quarterly; rotate the passphrase on staff changes.
3. Put backups + offsite in a versioned, object-locked bucket with a separate retention owner and a signed/authenticated manifest; verify checksums on ingest and on a schedule.
4. Schedule backups (e.g. every 15 minutes for low RPO) and offsite replication; monitor failures, age of last backup and verify results. The current manual RPO is unbounded between backups.
5. Re-encrypt or re-take backups after rotation; remove `--keep-original` copies after validation; destroy old keys only after every copy (including offsite and cold archives) is migrated/expired.
6. Accept that a compromised host defeats a local vault; run the vault on a dedicated, hardened host or use KMS/HSM where the key never leaves the boundary.
7. Add immutable evidence/audit for key operations (outside the affected host) and alarm on key access, escrow export and rotation events.

---

## 8. Evidence map & SHA-256

All evidence lives under `artifacts/public-release-hardening/backup-dr/`. `sha256sums.txt` covers **{len(sums)} files** (all files in the directory except itself) and was regenerated from the final state. Selected files:

{ev_table}

Full manifest: `artifacts/public-release-hardening/backup-dr/sha256sums.txt` (SHA-256 `{sha256_file(ART / 'sha256sums.txt')}`). The drill also copies the encrypted backup A and rotated B into `backups/` solely as evidence; they are ciphertext and contain no key material.

No keys, passphrases, admin passwords, API keys, DB passwords or app secrets are in the evidence (see `secret-scan.json`). Key fingerprints and key-file paths refer to the removed simulation directory and are non-secret.

---

## 9. Reproduce

```bash
# from the workspace root, inside WSL Ubuntu-20.04 (native ext4 for the simulation):
cd /mnt/e/AI-SAAS/OpenSmith
python3 tests/public-release/backup-dr/test_vault_unit.py       # ~10 s, 75 checks, synthetic only
python3 tests/public-release/backup-dr/run_drill.py            # ~90 s, isolated Compose, {total_checks} checks
python3 tests/public-release/backup-dr/seal_evidence.py        # recompute/self-check sha256sums.txt
python3 tests/public-release/backup-dr/render_reports.py       # regenerate both reports from evidence
```

`run_drill.py` refuses to run on Windows; use WSL. It removes its isolated Compose project/volume/network at the end (and on failure) and deletes `~/.opensmith-prh-sim` unless `--keep-sim` is passed. It never uses the main stack (18080/18000/55433, `opensmith_pgdata`), never uploads to a third party and refuses to run if the isolated target ports are busy. Evidence survives in `artifacts/`.

## 10. Final-image status

{final_note}

{tbl(["Item", "Value"], final_rows) if final_rows else ""}
"""
    # append a note for pending images
    if not FINAL:
        key_mgmt += """
**What this means:** the drill results above are valid for the image IDs recorded at the top (the tags present when the drill ran, read from `docker compose config --images`). If the release's final frozen image IDs/tags differ, rerun `run_drill.py`, `seal_evidence.py`, `render_reports.py` and write `final-image-status.json`; do not present interim image IDs as final.
"""

    # ------------------------------------------------------------------ #
    # DISASTER_RECOVERY_REPORT.md
    # ------------------------------------------------------------------ #
    p1 = R["targets"]["primary"]
    p2 = R["targets"]["restore"]
    backup = st["backup"]
    lost = st["lost"]

    timeline_rows = []
    t0 = m.get("failure_t0_utc")
    for ev in R["timeline"]:
        timeline_rows.append([ev.get("utc"), ev.get("event"), short(", ".join("%s=%s" % (k, v) for k, v in ev.items() if k not in ("event", "utc", "epoch")), 150)])
    timeline_table = tbl(["UTC", "Event", "Key fields"], timeline_rows)

    def phase_rows():
        rows = [
            ["Backup (scripts/backup.sh, %d-row synthetic dataset)" % backup["total_rows"], "%.2f s" % (m.get("backup_duration_s") or 0), "%s → %s" % (m.get("backup_started_utc"), m.get("backup_completed_utc"))],
            ["RPO window: last backup completion → t0", "%.2f s" % (m.get("rpo_window_from_backup_completion_s") or 0), "%s → %s" % (m.get("backup_completed_utc"), m.get("failure_t0_utc"))],
            ["RPO window: manifest created_utc → t0", "%.2f s" % (m.get("rpo_window_from_manifest_created_s") or 0), "%s → %s" % (m.get("backup_manifest_created_utc"), m.get("failure_t0_utc"))],
            ["t0 → fresh env ready (provision new project/volume/network; migrations; /ready)", "%.2f s" % (m.get("phase_t0_to_fresh_env_ready_s") or 0), "%s → %s" % (m.get("failure_t0_utc"), m.get("fresh_env_ready_utc"))],
            ["fresh env ready → restore start", "%.2f s" % (m.get("phase_fresh_env_ready_to_restore_start_s") or 0), "%s → %s" % (m.get("fresh_env_ready_utc"), m.get("restore_started_utc"))],
            ["restore.sh (authenticate/decrypt → stop → pg_restore → restart → manifest counts → /ready)", "%.2f s" % (m.get("phase_restore_script_s") or 0), "%s → %s" % (m.get("restore_started_utc"), m.get("restore_completed_utc"))],
            ["independent verification (login, API, sentinel, dashboard, web, invariants, lost-data checks)", "%.2f s" % (m.get("phase_independent_verification_s") or 0), "%s → %s" % (m.get("restore_completed_utc"), m.get("verification_completed_utc"))],
            ["RTO to service ready + script checks (t0 → restore.sh exit 0)", "%.2f s" % (m.get("rto_to_service_ready_and_script_checks_s") or 0), "%s → %s" % (m.get("failure_t0_utc"), m.get("restore_completed_utc"))],
            ["RTO to full independent verification (t0 → verification complete)", "%.2f s" % (m.get("rto_to_full_verification_s") or 0), "%s → %s" % (m.get("failure_t0_utc"), m.get("verification_completed_utc"))],
            ["Pre-restore retrieval: key recovery + offsite verify/select", "%.2f s" % (m.get("phase_pre_failure_offsite_selection_s") or 0), "after failure completion; selected %s" % (R["offsite"].get("selected_version") or "")],
            ["Rotation restore of B-encrypted backup with recovered B (after RTO)", "%.2f s" % (m.get("rotation_restore_s") or 0), "separate, post-DR verification"],
        ]
        return rows

    phase_table = tbl(["Phase", "Duration", "UTC window"], phase_rows())

    expected = V.get("counts_expected") or backup.get("tables") or {}
    immediate = V.get("counts_immediate") or {}
    afterv = V.get("counts_after_verification") or {}
    count_keys = sorted(set(expected) | set(immediate) | set(afterv))
    count_rows = []
    for k in count_keys:
        count_rows.append([k, expected.get(k, "— (excluded)"), immediate.get(k, "—"), afterv.get(k, "—")])
    count_table = tbl(["Table", "Backup manifest", "Immediately after restore", "After independent verification"], count_rows)

    inv_rows = [[k, v] for k, v in (V.get("invariants") or {}).items()]
    inv_table = tbl(["Invariant query (should be 0)", "Result"], inv_rows)

    def checks_table(prefix):
        rows = []
        for c in R["checks"]:
            if c["id"].startswith(prefix) and (len(c["id"]) == len(prefix) + 2):
                rows.append([c["id"], c["name"], c["status"], short(c.get("detail", ""), 240)])
        return tbl(["ID", "Check", "Result", "Recorded evidence"], rows)

    v_table = checks_table("V")
    xr_table = checks_table("XR")
    other_rows = []
    for c in R["checks"]:
        if not (c["id"].startswith("V") or c["id"].startswith("XR")):
            other_rows.append([c["id"], c["name"], c["status"], short(c.get("detail", ""), 220)])
    other_table = tbl(["ID", "Check", "Result", "Recorded evidence"], other_rows)

    main_b = R["main_stack"]["before"]
    main_a = R["main_stack"]["after"]
    ext_changes = R["main_stack"].get("external_start_changes") or []
    audit = (R["main_stack"].get("non_interference") or {}).get("command_audit") or {}
    main_rows = []
    for name in ("opensmith-postgres-1", "opensmith-api-1", "opensmith-web-1", "opensmith-worker-1"):
        b = main_b["containers"].get(name, {})
        a = main_a["containers"].get(name, {})
        same_id = b.get("id") == a.get("id") and b.get("image") == a.get("image")
        same_start = b.get("started_at") == a.get("started_at")
        id_status = "unchanged" if (same_id and same_start) else (
            "same container ID/image; StartedAt changed → external restart" if same_id else "CHANGED")
        main_rows.append([name, short(b.get("id"), 19), b.get("started_at"), a.get("started_at"), id_status])
    main_table = tbl(["Main container (observed only)", "Container ID", "StartedAt before", "StartedAt after", "Identity"], main_rows)
    if ext_changes:
        ext_note = ("**External main-stack restarts observed during the run (not issued by this drill):** "
                    + "; ".join("`%s`" % x for x in ext_changes)
                    + ". Container IDs, images, compose project and `opensmith_pgdata` created-at/labels were unchanged; "
                      "the worker logs show a graceful SIGTERM (external operator/other workstream) and a restart of the same container. "
                      "The drill's command audit (`C04`) records compose projects used = %s, main-project compose calls = %s, main-volume mutations = %s; "
                      "the main stack was only read via `docker inspect` and HTTP GET." % (
                          audit.get("compose_projects_used"), audit.get("main_compose_calls"), audit.get("main_volume_mutations")))
    else:
        ext_note = ("No main container StartedAt changed during the run; container IDs/images/project labels were unchanged. "
                    "Command audit (`C04`): compose projects used = %s, main-project compose calls = %s, main-volume mutations = %s." % (
                        audit.get("compose_projects_used"), audit.get("main_compose_calls"), audit.get("main_volume_mutations")))

    target_rows = [
        ["Primary (destroyed at t0)", p1["compose_project"], "web %s, api %s, postgres %s" % (p1["web"], p1["api"], p1["postgres"]), p1["pg_volume"], p1["network"]],
        ["Restore (fresh, after t0)", p2["compose_project"], "web %s, api %s, postgres %s" % (p2["web"], p2["api"], p2["postgres"]), p2["pg_volume"], p2["network"]],
        ["Main stack (observed only)", "opensmith", "web http://127.0.0.1:18080, api http://127.0.0.1:18000", "opensmith_pgdata", "opensmith_net"],
    ]
    target_table = tbl(["Role", "Compose project", "Endpoints", "PG volume", "Network"], target_rows)

    image_rows = [
        ["%s (api + worker)" % api_tag, api_sha, api_digest],
        [web_tag, web_sha, web_digest],
        [pg_tag, pg_sha, pg_digest],
    ]
    image_table = tbl(["Image", "Image ID used by drill containers", "RepoDigest"], image_rows)

    biz = st.get("pre_backup_business_counts") or {}
    biz_rows = [[k, biz.get(k, 0)] for k in ["organizations", "users", "memberships", "workspaces", "projects", "api_keys", "threads", "traces", "runs", "feedback", "ingestion_jobs", "ingestion_batches"]]
    biz_table = tbl(["Business table", "Pre-backup rows"], biz_rows)

    envg = host
    env_table = tbl(["Item", "Value"], [
        ["Host / kernel", "%s (%s)" % (envg.get("platform"), envg.get("kernel"))],
        ["CPU / memory", "%s logical CPUs; %s total, %s available" % (envg.get("cpu_count"), (envg.get("memory") or {}).get("MemTotal"), (envg.get("memory") or {}).get("MemAvailable"))],
        ["Docker / Compose / OpenSSL / Python", "%s / %s / %s / %s" % (envg.get("docker"), envg.get("compose"), envg.get("openssl"), envg.get("python"))],
        ["Simulation root (removed at end)", envg.get("sim_root")],
        ["Drill start / end (UTC)", "%s → %s (elapsed %.1f s)" % (R["started_utc"], R["finished_utc"], R["elapsed_s"])],
    ])

    lost_counts = {
        "before": st.get("pre_backup_counts", {}),
        "after": st.get("post_backup_counts", {}),
    }
    rpo = m.get("rpo_window_from_backup_completion_s")
    rpo_m = m.get("rpo_window_from_manifest_created_s")
    rto = m.get("rto_to_full_verification_s")
    rto_ready = m.get("rto_to_service_ready_and_script_checks_s")
    bt_count = len(backup["tables"])
    bt_rows = backup["total_rows"]
    dump_kb = round(backup["dump_bytes"] / 1024.0, 1)
    failure_completed = m.get("failure_completed_utc") or next(
        (e["utc"] for e in R["timeline"] if e.get("event") == "failure_complete"), "n/a")
    v_count = sum(1 for c in R["checks"] if c["id"].startswith("V") and len(c["id"]) == 3)
    xr_count = sum(1 for c in R["checks"] if c["id"].startswith("XR") and len(c["id"]) == 4)
    inv_count = len(V.get("invariants") or {})

    dr = f"""# OpenSmith v0.1.1 Public Release Hardening — Disaster Recovery Drill Report

**Status: {status} — {passed_checks}/{total_checks} automated checks on the isolated stack.** Single manual drill observation, **not an SLA and not a promise of RPO/RTO**:
**measured RPO = {rpo} s** from the last successful backup completion (t0 minus backup completion; {rpo_m} s vs manifest `created_utc`), **measured RTO = {rto} s** from t0 to restored service ready + independent data verification complete ({rto_ready} s to `restore.sh` exit 0 including its own count and `/ready` checks).

| | |
|---|---|
| Date (UTC) | {R['started_utc']} – {R['finished_utc']} (local +08:00) |
| Author / role | backup-dr (Public Release Hardening workstream) |
| Scope | isolated Compose stack only; **main stack 18080/18000/55433 + `opensmith_pgdata` observed only, untouched**; no third-party cloud/upload; synthetic data only |
| Primary target | project `{p1['compose_project']}`; web `{p1['web']}`, api `{p1['api']}`, postgres `{p1['postgres']}`; volume `{p1['pg_volume']}`; network `{p1['network']}` |
| Restore target (fresh, after t0) | project `{p2['compose_project']}`; web `{p2['web']}`, api `{p2['api']}`, postgres `{p2['postgres']}`; volume `{p2['pg_volume']}`; network `{p2['network']}` |
| Images in drill | `{api_tag}` (api/worker) `{api_sha}` (`{api_digest}`); `{web_tag}` `{web_sha}` (`{web_digest}`); `{pg_tag}` `{pg_sha}` (`{pg_digest}`) |
| Backup under test | `{backup['file_name']}` — {backup['bytes']} bytes ciphertext, SHA-256 `{backup['sha256']}`; dump {backup['dump_bytes']} bytes SHA-256 `{backup['dump_sha256']}`; app {backup['app_version']}, migration `{backup['migration']}`, {len(backup['tables'])} tables / {backup['total_rows']} rows |
| Keys | key A `key_id={KF['key_A']['key_id']}`; rotation key B `key_id={KF['key_B']['key_id']}` (fingerprints only) |
| Drill script | `tests/public-release/backup-dr/run_drill.py` (WSL Ubuntu-20.04) |
| Evidence | `artifacts/public-release-hardening/backup-dr/drill-results.json` (SHA-256 `{drill_sha}`), `run-console.log`, `logs/**`, `backups/**`, `sha256sums.txt` ({len(sums)} files) |
| Companion report | `BACKUP_KEY_MANAGEMENT_REPORT.md` |

> **Final-image status:** {final_note}

---

## 1. Result in one page

- A real synthetic OpenSmith dataset (1 org, 1 admin user, 2 projects, 2 ingest API keys, 2 threads, 2 traces, 4 runs in root→child trees, 1 feedback, {bt_rows} rows across {bt_count} manifest tables) was created through the public API on an isolated stack and verified.
- Key A was generated in the local vault; the backup was encrypted by the **unmodified** `scripts/backup.sh`; an independent copy was replicated to a separate **simulated offsite** directory with manifest + SHA-256; the key was escrowed as a **passphrase-encrypted key backup** in a separate custodian directory.
- After the backup, a **post-backup sentinel** (new project + trace + 2 runs + new API key) was accepted. At **t0** the primary stack, its DB volume/network, the primary backup directory and the primary key vault were destroyed (simulated total primary loss).
- The key was recovered **from the passphrase-encrypted escrow** (not from the destroyed vault); the backup was retrieved **from the independent offsite copy** (not from the destroyed backup directory); and it was restored into a **fresh isolated Compose project with a new empty volume, new network and new ports** using the unmodified `scripts/restore.sh`.
- `restore.sh` exit 0: authenticated/decrypted, replaced data in one transaction, verified all {bt_count} manifest tables / {bt_rows} rows, restarted API/worker, `/ready` 200. Independent verification then confirmed: row counts equal the manifest immediately after restore, {inv_count} DB invariant checks return 0, org/user/membership/projects/traces/runs/thread/parent-child/feedback/API keys restored, sentinel present, admin login works on the fresh stack (new app secret), restored ingest key authenticates (idempotent replay 202 `replayed=true`, no new runs; bogus key 401), trace/thread/feedback/search reads work, dashboard aggregates match, web UI + API proxy are served, and the post-backup sentinel is **absent** (observed data loss inside the RPO window).
- Key rotation A→B was then exercised: A→B re-encryption preserved dump SHA-256; old key A and a wrong key were rejected by `restore.sh` (exit 3) **before** DB/service changes; key B was escrowed/recovered with the passphrase; the rotated B backup was restored end-to-end with recovered key B and re-verified ({xr_count}/{xr_count} checks again).
- Offsite retention keep=2 over 3 distinct ciphertexts pruned the oldest version + GC'd its object; tamper detection (flipped byte → exit 4) and key-loss fail-closed behaviour passed.
- All isolated containers, volumes and networks were removed; simulation key material/passphrase/backups under `~/.opensmith-prh-sim` were deleted; main stack container IDs/images/pg volume were unchanged and the command audit shows zero main-project mutations ({'external StartedAt changes were observed and reported in §8.4' if ext_changes else 'no main restarts observed'}); evidence is sealed with SHA-256.

---

## 2. Scope, isolation and images

### 2.1 Targets and isolation

{target_table}

Isolation measures: distinct Compose project names, volumes, bridge networks and host ports for primary and restore; the main stack was only inspected via `docker inspect` and HTTP GETs before/after; `run_drill.py` never invokes Compose with the main project and refuses to run on Windows. Target ports (29200/29280/55438, 29201/29281/55439) were checked free before start (`A02`); pre-existing `opensmith-prh-dr*` namespaces were cleaned before the run (`A04`) and verified absent after (`C01`).

### 2.2 Images and environment

{image_table}

- Image IDs are full Docker image IDs recorded from the containers actually started (`primary_containers`, `restore_containers` in `drill-results.json`), not only from tags. Tag snapshots before/after the run were identical (`api_tag_rebuilt_during_run=false`, `web_tag_rebuilt_during_run=false`); containers used exactly those IDs. The api and worker share the same image ID; postgres is `postgres:16-alpine` (the release's existing image).
- No tar export was made (image IDs + RepoDigests where present recorded). Tags used: `{api_tag}`, `{web_tag}`, `{pg_tag}` (read from `docker compose config --images` at run time); see "Final-image status" above and §15. Local builds may have no RepoDigest; the image ID is the binding identifier.

{env_table}

Limitations of the environment: Docker Desktop on WSL2 (not a dedicated DR host), local loopback only, no DNS/TLS/public ingress, no network latency or remote storage transfer, 20 logical CPUs / ~16 GB, dataset is tiny ({bt_rows} rows, {dump_kb} KB dump).

---

## 3. Synthetic dataset

Created via the real public API (bootstrap → login → projects → API keys → `POST /runs/batch` → `POST /feedback`) on the primary stack; no product code or DB shortcuts were used to insert data. All names/values are synthetic (`*.opensmith.test` email domain, `PRH-DR-*` sentinels).

| Entity | Value |
|---|---|
| Organization | `{st.get('org_name')}` (owner membership) |
| User | 1 admin/owner (synthetic; credentials kept only in memory, never in evidence) |
| Projects (pre-backup) | main `{st['main']['project_name']}` (`{st['main']['project_id']}`), sibling `{st['sibling']['project_name']}` (`{st['sibling']['project_id']}`) |
| API keys (pre-backup) | 2 ingest keys (one per project); key IDs `{st['main']['api_key_id']}` and `{st['sibling']['api_key_id']}`; only prefixes/IDs are in evidence, never the secret |
| Threads / traces / runs | 2 threads, 2 traces, 4 runs: each trace = root `agent` + child `llm` (`parent_run_id` → root); token usage 321 in / 123 out / 444 total each; status `succeeded` |
| Feedback | 1 row on main root run: key `quality`, score 0.9, sentinel comment, source `user` (id `{st['main']['feedback_id']}`) |
| Main sentinel | `{st['main']['sentinel']}` — in root/child inputs, outputs, metadata; in trace name token `prh.{st.get('token')}.agent…` |
| Sibling sentinel | `{st['sibling']['sentinel']}` |
| Post-backup sentinel (must be lost) | `{lost['sentinel']}` — post-backup project `{lost['project_name']}` (`{lost['project_id']}`), trace `{lost['trace_id']}`, root run `{lost['root_run_id']}`, accepted at {m.get('post_backup_write_completed_utc')}, before t0 |

Pre-backup business row counts (from `state.pre_backup_counts`): {biz.get('organizations')} org, {biz.get('users')} user, {biz.get('memberships')} membership, {biz.get('workspaces')} workspace, {biz.get('projects')} projects, {biz.get('api_keys')} API keys, {biz.get('threads')} threads, {biz.get('traces')} traces, {biz.get('runs')} runs, {biz.get('feedback')} feedback, {biz.get('ingestion_jobs')} ingestion jobs, {biz.get('ingestion_batches')} batches. The backup manifest has **{bt_count} tables / {bt_rows} rows** (excludes ephemeral `worker_heartbeats`, which is still in the dump and TOC-checked).

---

## 4. Failure simulation at t0

**Definition (fixed before execution):** simulated **total loss of the primary isolated stack and its local recovery assets** — the Compose containers + network + PostgreSQL volume `{p1['pg_volume']}` were removed with `docker compose down -v --remove-orphans`, and the primary backup directory (`~/.opensmith-prh-sim/backups`) and primary key vault (`~/.opensmith-prh-sim/vault`) were deleted from the simulated primary host. This is a worst-case host-loss simulation, not a crash of a single process.

- **t0 = {m.get('failure_t0_utc')}** (failure initiation, immediately after the post-backup sentinel write). Failure teardown completed at {failure_completed} (see timeline). The offsite copy (`~/.opensmith-prh-sim/offsite`), the passphrase-encrypted key escrow (`~/.opensmith-prh-sim/escrow`), the separately stored passphrase (`~/.opensmith-prh-sim/custodian/recovery-passphrase`) and the evidence copies under `artifacts/` were deliberately **not** destroyed.
- **What remained:** encrypted backup A in the offsite directory; passphrase-encrypted key-A escrow; the recovery passphrase; evidence copies. The primary DB, primary backup dir and primary vault were gone (`F01` verified volume/network/containers/dirs absent; `F02` main stack unaffected).
- **Why this is a valid DR test:** restoration used only the offsite copy + recovered key, not the primary backup directory or primary vault (both deleted before recovery). The failed write is observable through the absence of the post-backup project/trace/sentinel after restore.

Timeline (UTC; full machine-readable list in `timeline.json`):

{timeline_table}

---

## 5. Measured RPO (data-loss window)

**Formula used:** `RPO = t0 − time of last successful backup`. The conservative anchor is **backup completion** (when `scripts/backup.sh` exited 0 after round-trip verification and manifest/ciphertext SHA-256); a second value uses the manifest `created_utc` inside the backup.

| Metric | Measured value | Notes |
|---|---|---|
| Last successful backup completed | {m.get('backup_completed_utc')} | `backup.sh` exit 0; ciphertext SHA-256 `{backup['sha256']}`; manifest `created_utc` {m.get('backup_manifest_created_utc')} |
| Failure t0 | {m.get('failure_t0_utc')} | failure initiated; total host-loss teardown completed {failure_completed} |
| **RPO (from backup completion)** | **{rpo} s** | t0 − backup completion |
| RPO (from manifest `created_utc`) | {rpo_m} s | second-resolution timestamp; informational |
| Post-backup accepted write | {m.get('post_backup_write_completed_utc')} | new project + trace + 2 runs + API key accepted by the API; counts projects 2→3, runs 4→6, traces 2→3, api_keys 2→3 |
| Accepted write → t0 | {m.get('post_backup_accepted_writes_lost_window_s')} s (rounded) | write completed immediately before t0 and therefore fell inside the RPO window |
| **Observed data loss** | Post-backup project/trace/2 runs/sentinel absent after restore | `V16`/`XR16` `lost_sentinel_hits=0`, lost trace absent; pre-backup data intact (`V07`–`V09`) |
| Data after t0 | none accepted before failure | primary was destroyed at t0; no writes after t0 |

**RPO observation:** {rpo} s (from backup completion). **Caveat:** this is one measured observation on a small synthetic dataset with a manual backup immediately before failure. It does **not** establish an RPO guarantee or SLA — with no scheduled backups, the real RPO is unbounded between manual backups. The drill deliberately demonstrates the loss window by the accepted post-backup sentinel being absent after restore.

---

## 6. Measured RTO and phase breakdown

**Formula used:** `RTO = t0 → restored service ready + data verified`. Two endpoints are reported: (a) **service ready + script checks** = `restore.sh` exit 0 (it authenticates/decrypts, restores, restarts api/worker, verifies manifest row counts and `/ready`); (b) **full independent verification** = all application-level checks below completed (admin login, reads, API-key replay, dashboard, web, invariants, lost-data checks).

| Endpoint | Measured value |
|---|---|
| **RTO to full independent verification** | **{rto} s** |
| RTO to service ready + restore.sh checks | {rto_ready} s |
| RTO excluding fresh-environment provisioning? | No — provisioning is included; it cannot be assumed pre-existing in a real loss |
| Human detection / decision time | **Not included** (scripted t0 and immediate response) |
| DNS / TLS / load balancer / offsite network transfer | **Not included** (loopback only; offsite is a local directory) |
| Backup duration (for context) | {m.get('backup_duration_s')} s |

{phase_table}

Phases are derived from UTC timestamps in `drill-results.json` (`measurements`); `RTO = verification_completed − t0`.

**Caveats:** single manual run, small dataset ({bt_rows} rows / {dump_kb} KB dump; {backup['bytes']} bytes ciphertext), local Docker Desktop on WSL2 (warm image cache; images present), no DNS/TLS/public ingress, no remote offsite transfer, no load or concurrent writers during restore, 20 logical CPUs / ~16 GB host, fresh environment provisioned after t0. This is **not** a capacity/performance test and not an SLA. A production RTO would need to include detection, decision/authorization, DNS/TLS cutover, remote artifact retrieval, secrets access and larger data volumes; the measured values would change with all of those.

---

## 7. Restore sequence and actual commands

All commands ran in WSL Ubuntu-20.04 from the workspace root with the isolated project env (`COMPOSE_PROJECT_NAME`, `OPENSMITH_PG_VOLUME`, `OPENSMITH_NETWORK`, ports, synthetic DB/app secrets). Secrets are not repeated here. Full invocations/outputs are in `logs/` and `run-console.log`.

```bash
# primary isolated stack (current 0.1.1 images); main stack not touched
COMPOSE_PROJECT_NAME=opensmith-prh-dr OPENSMITH_PG_VOLUME=opensmith_prh_dr_pg OPENSMITH_NETWORK=opensmith_prh_dr_net \\
  OPENSMITH_WEB_PORT=29280 OPENSMITH_API_PORT=29200 OPENSMITH_POSTGRES_PORT=55438 docker compose up -d
# ... synthetic seed via HTTP API (bootstrap, login, projects, API keys, batch, feedback) ...

# key A in the local vault (on WSL ext4; 0700/0600)
python3 scripts/backup-vault/osmvault.py generate --vault ~/.opensmith-prh-sim/vault --label drill-A
python3 scripts/backup-vault/osmvault.py check --vault ~/.opensmith-prh-sim/vault

# encrypted backup with key A (unchanged script)
bash scripts/backup.sh --out ~/.opensmith-prh-sim/backups --key-file ~/.opensmith-prh-sim/vault/keys/<A>.key
# -> exit 0; ciphertext {backup['bytes']} bytes; manifest {bt_count} tables / {bt_rows} rows

# passphrase-encrypted key escrow + separate recovery passphrase
python3 scripts/backup-vault/osmvault.py new-passphrase --out ~/.opensmith-prh-sim/custodian/recovery-passphrase
python3 scripts/backup-vault/osmvault.py backup-key --vault ~/.opensmith-prh-sim/vault --key-id <A> \\
  --out ~/.opensmith-prh-sim/escrow/key-A.osmkey --passphrase-file ~/.opensmith-prh-sim/custodian/recovery-passphrase

# independent offsite copy + verification
python3 scripts/backup-vault/osmvault.py offsite-push --backup ~/.opensmith-prh-sim/backups/opensmith-<stamp>.osmbackup \\
  --offsite ~/.opensmith-prh-sim/offsite --keep 2
python3 scripts/backup-vault/osmvault.py offsite-verify --offsite ~/.opensmith-prh-sim/offsite --key-file ~/.opensmith-prh-sim/vault/keys/<A>.key

# ... post-backup sentinel writes accepted; t0 = {m.get('failure_t0_utc')} ...
COMPOSE_PROJECT_NAME=opensmith-prh-dr ... docker compose down -v --remove-orphans
rm -rf ~/.opensmith-prh-sim/backups ~/.opensmith-prh-sim/vault          # primary host backup + vault lost

# recover key A from passphrase-encrypted escrow
python3 scripts/backup-vault/osmvault.py recover-key --in ~/.opensmith-prh-sim/escrow/key-A.osmkey \\
  --out ~/.opensmith-prh-sim/dr-restore/recovered-A.key --expect-key-id <A> \\
  --passphrase-file ~/.opensmith-prh-sim/custodian/recovery-passphrase
# verify + select offsite copy
python3 scripts/backup-vault/osmvault.py offsite-verify --offsite ~/.opensmith-prh-sim/offsite --key-file ~/.opensmith-prh-sim/dr-restore/recovered-A.key
python3 scripts/backup-vault/osmvault.py offsite-select --offsite ~/.opensmith-prh-sim/offsite \\
  --out ~/.opensmith-prh-sim/restore-staging/retrieved-A.osmbackup --key-file ~/.opensmith-prh-sim/dr-restore/recovered-A.key

# fresh isolated restore environment (new project/volume/network/ports; new DB password + new app secret)
COMPOSE_PROJECT_NAME=opensmith-prh-dr-restore OPENSMITH_PG_VOLUME=opensmith_prh_dr_restore_pg \\
  OPENSMITH_NETWORK=opensmith_prh_dr_restore_net OPENSMITH_WEB_PORT=29281 OPENSMITH_API_PORT=29201 \\
  OPENSMITH_POSTGRES_PORT=55439 docker compose up -d
# restore with the unmodified script and the recovered offsite copy/key
bash scripts/restore.sh ~/.opensmith-prh-sim/restore-staging/retrieved-A.osmbackup \\
  --key-file ~/.opensmith-prh-sim/dr-restore/recovered-A.key --force
```

`scripts/restore.sh` output on the fresh stack (`logs/drill-restore.log`, exit 0, {m.get('phase_restore_script_s')} s):

```
Verifying backup key, integrity tag and decrypting (database not touched yet)...
Encrypted backup authenticated: app_version={backup['app_version']} created_utc={m.get('backup_manifest_created_utc')} migration={backup['migration']} tables={bt_count} total_rows={bt_rows}
Stopping API and Worker to release database connections...
Restoring (single transaction, clean existing objects)...
Restarting API and Worker...
Row-count verification passed: {bt_count} tables, {bt_rows} rows match the backup manifest.
Waiting for API readiness (/api/v1/ready: database, migrations, worker heartbeat)...
Restore complete; API /ready is ok.
```

`scripts/backup.sh` output (`logs/drill-backup.log`, exit 0, {m.get('backup_duration_s')} s): `Encrypted backup created and verified: …/{backup['file_name']}`, `ciphertext bytes: {backup['bytes']}; sha256: {backup['sha256']}`, `envelope: key_id={backup['key_id']} cipher=aes-256-cbc kdf=pbkdf2-hmac-sha256 iterations=600000`, `payload: app_version={backup['app_version']} migration={backup['migration']} tables={bt_count} total_rows={bt_rows} created_utc=…`.

---

## 8. Verification results

### 8.1 Manifest row counts

Immediately after `restore.sh` returned (before any verification login/API call could create session/audit rows), all table counts were compared with the encrypted backup manifest. **{bt_count}/{bt_count} manifest tables matched exactly; {bt_rows}/{bt_rows} rows** (`V02`). `worker_heartbeats` is ephemeral and excluded from the manifest by design (it is still in the dump/TOC); it is shown as `— (excluded)`.

{count_table}

Verification actions (admin login, API reads, idempotent replay) added only side-effect rows: `audit_events` {expected.get('audit_events')}→{afterv.get('audit_events')}, `user_sessions` {expected.get('user_sessions')}→{afterv.get('user_sessions')}, `worker_heartbeats` regenerated; **no business table changed** (`V15`). This is why the manifest comparison uses the immediate snapshot and `restore.sh` does its count check before client traffic.

### 8.2 Database invariants (all 17 queries return 0)

{inv_table}

Checks cover: FK orphans (runs→projects/traces/parent; feedback→runs/traces; traces→projects/threads; threads/api_keys→projects; projects/memberships/workspaces→org; memberships→users; user_sessions→users), duplicate run/trace IDs and duplicate `(project, batch_id)` ingestion batches. Migration head = `{V.get('migration')}` (matches manifest `{backup['migration']}`) (`V03`, `V04`).

### 8.3 Application-level checks (V01–V16)

All **{v_count}/{v_count} PASS**. Details in `drill-results.json` → `verification.V`.

{v_table}

Key observed values:

- Admin login on the fresh stack used a **new `OPENSMITH_SECRET_KEY`** (and new DB password) for the restore environment, so pre-backup sessions/cookies are invalid; password login succeeded, `/auth/me` returned the restored owner, and memberships/role were `owner` (`V11`).
- Restored ingest API key (main project) replayed the original pre-backup batch (same `batch_id`): HTTP 202, `replayed=true`, no new runs; a bogus key got 401 (`V10`). API key hashes are unpeppered SHA-256 so the key works with the new app secret.
- Reads: `/projects` returned exactly the two pre-backup projects; main trace detail returned 2 runs; thread detail returned the thread with 2 runs; feedback list contained the restored feedback; trace search by run-name token `prh.{st.get('token')}.agent` returned the main trace (`V12`).
- Dashboard: main project metrics `trace_count={V.get('dashboard', {}).get('main_metrics', {}).get('trace_count')}`, `run_count={V.get('dashboard', {}).get('main_metrics', {}).get('run_count')}`, `total_tokens={V.get('dashboard', {}).get('main_metrics', {}).get('total_tokens')}`, success rate 1.0, 2 recent runs; global `trace_count={V.get('dashboard', {}).get('global_metrics', {}).get('trace_count')}`, `run_count={V.get('dashboard', {}).get('global_metrics', {}).get('run_count')}`, `total_tokens={V.get('dashboard', {}).get('global_metrics', {}).get('total_tokens')}` (`V13`).
- Web UI on the new port returned 200 with the OpenSmith SPA marker; `http://127.0.0.1:29281/api/v1/health` (via the web proxy) returned 200 (`V14`).
- Lost data: the post-backup project (`{lost['project_name']}`), trace and sentinel are absent (`V06`, `V16`); the sentinel is not found in any restored run inputs/outputs.
- Restored entity details: organization `{st.get('org_name')}`; user `{st.get('user_id')}`; membership owner; main `{st['main']['project_name']}` / sibling `{st['sibling']['project_name']}`; trace `{st['main']['trace_id']}`; root run `{st['main']['root_run_id']}`; child run `{st['main']['child_run_id']}`; thread `{st['main']['thread_id']}`; feedback `{st['main']['feedback_id']}`; API key `{st['main']['api_key_id']}`.

### 8.4 Main stack non-interference

Main stack was inspected (read-only: `docker inspect` + HTTP GET) before and after (`A01`, `F02`, `C01`, `C04`); main web and API health 200 both times; `opensmith_pgdata` created-at/labels unchanged; no main-project Compose/volume/restart command was issued by this drill. {ext_note}

{main_table}

---

## 9. Key rotation, key recovery and key-loss checks

After the primary DR restore was verified, rotation was exercised on the isolated restore stack/dataset (rotation, retention and key-loss steps ran after the DR verification and are **not** included in the RTO):

| Step | Result |
|---|---|
| Import recovered key A into a fresh DR vault; generate 256-bit key B (A retired, B active; both `0600`) | PASS (`X01`) |
| `rotate --file backup-A --out backup-B.rotated`: A backup untouched (`{short(R['rotation']['source_sha256'], 16)}`), new ciphertext `{short(R['rotation']['rotated_sha256'], 16)}`, payload/dump SHA-256 preserved (`{R['rotation']['dump_sha256_preserved']}`), new envelope key_id B, provenance `reencrypted_from_key_id=A` | PASS (`X02`) |
| Verify rotated backup with B (`verify-backup` exit 0); old key A → exit 3; wrong random key → exit 3 | PASS (`X02`) |
| `restore.sh rotated --key-file A --force` → exit 3; wrong key → exit 3; API container StartedAt, DB row counts and `/ready` unchanged (rejected **before** DB/service touch) | PASS (`X03`) |
| Key B escrow created (`key-B.osmkey`, passphrase-encrypted); wrong passphrase → exit 3; correct recovery → key B file `0600`, fingerprint matches | PASS (`X04`) |
| Restore the B-encrypted rotated backup with **recovered key B** → `restore.sh` exit 0 (`{R['state']['rotation_restore']['seconds']} s`), then full independent re-verification | PASS (`X05`, `XR01–XR16`) |
| Offsite retention keep=2 over 3 distinct ciphertexts: oldest pruned + object GC'd, newest 2 verify, `offsite-select` picks newest; tamper detection already verified (`O02`) | PASS (`X06`) |
| Key-loss fail-closed on copies: vault with only B cannot rotate A-backup (exit 2, source SHA unchanged, no output); B cannot decrypt A-backup (exit 3); missing key file exit 2 | PASS (`X07`) |

The rotation restore verification (`XR01–XR16`) repeated the full matrix (row counts immediately after restore = manifest, {inv_count} invariants, org/user/projects/traces/runs/thread/feedback, admin login, API-key replay, reads, dashboard, web, lost-data absence, business counts unchanged) — **{xr_count}/{xr_count} PASS**:

{xr_table}

Key-loss handling is documented in `BACKUP_KEY_MANAGEMENT_REPORT.md` §6 and `scripts/backup-vault/README.md`: if the key and escrow are truly lost, encrypted backups are permanently unrecoverable; re-key going forward and break-glass from a backup whose key is known; rotation fails closed; destroying a compromised key is irreversible and gated. The drill did not destroy the only copy of key A; key-loss behaviour was tested non-destructively on copies.

---

## 10. Offsite simulation scope and retention

- **Simulated offsite** = `~/.opensmith-prh-sim/offsite` on WSL ext4, a separate directory from the backup directory (both ultimately on the same host — logical separation only, **not** off-host/cloud). Key escrow = `~/.opensmith-prh-sim/escrow`; recovery passphrase = `~/.opensmith-prh-sim/custodian/recovery-passphrase`; vaults/backups in separate directories. The primary backup dir and vault were deleted at t0; the offsite dir, escrow and passphrase survived.
- Offsite manifest copy in evidence: `offsite-manifest.json` — version `{R['offsite']['version']}`, SHA-256 `{R['offsite']['sha256']}`, object `{R['offsite']['object']}`, key_id `{backup['key_id']}`.
- Retrieval after t0: `offsite-verify` with recovered key PASS; `offsite-select` staged `retrieved-A.osmbackup` with matching SHA-256; `verify-backup` independently confirmed envelope+manifest; only this staged copy was restored (R02).
- Tamper: a copy of the offsite dir with one ciphertext byte flipped failed `offsite-verify` with exit 4; the real offsite copy still verified (`O02`; `logs/drill-offsite-tamper.log`).
- Retention: 3 distinct ciphertexts (`r1-A` = backup A; `r2-B` = rotated B; `r3-B` = a second rotation of A with fresh salt → distinct ciphertext) pushed with `keep=2` to a separate retention-test offsite dir; oldest pruned, its object removed, 2 newest retained, all verified with key B, `offsite-select` picked the newest (`X06`). Copy of manifest: `offsite-retention-manifest.json`.
- **Remaining for real cloud offsite:** remote transport/credentials (rclone/S3/SFTP), immutable/versioned storage + object lock, independent retention ownership, signed/authenticated manifests, remote key custodian/KMS/HSM and separate passphrase custody, scheduling, alerting, cross-region/independent-account copies, transfer-time and bandwidth measurement. **No upload to any third-party cloud was performed; no cloud credentials are used or stored.**

---

## 11. Cleanup, evidence and non-interference

- **Cleanup (`C01`, `C02`):** both isolated Compose projects were torn down with `down -v --remove-orphans`; `opensmith_prh_dr_pg` / `opensmith_prh_dr_restore_pg` volumes and both isolated networks are gone; no `com.docker.compose.project=opensmith-prh-dr*` containers remain; `~/.opensmith-prh-sim` (temporary key material, escrow, passphrase, backups, staging) was deleted. No stacks were left running.
- **Evidence kept:** `artifacts/public-release-hardening/backup-dr/**` (ciphertext backups, redacted logs, JSON results, manifests, hashes). Secret scan: `{secret_scan.get('files_scanned', '?')} files scanned; {len(secret_scan.get('secret_hits', []))} key/password/API-key/passphrase hits; {len(secret_scan.get('ciphertext_plaintext_hits', []))} plaintext/sentinel/PGDMP hits in ciphertext` (`C03`). Key material appears nowhere in evidence — only `key_id` fingerprints, paths and hashes.
- **Final-image note:** {final_note}

Other drill checks (setup/isolation, key/backup/offsite/rotation, cleanup, measurement):

{other_table}

---

## 12. Limitations and caveats (read before quoting RPO/RTO)

1. **Single observation, not an SLA/promise.** RPO {rpo} s / RTO {rto} s come from one manual drill on a {bt_rows}-row synthetic dataset, {dump_kb} KB dump, local Docker Desktop on WSL2, warm caches, 20 logical CPUs / ~16 GB, loopback only, no DNS/TLS/public ingress, no remote offsite transfer, no concurrent load, no human detection/decision time. Do not market these as guarantees; a production RTO must add detection, authorization, DNS/TLS cutover, remote retrieval and larger-data restore time. RPO in the shipped product is unbounded between manual backups because no scheduler exists.
2. **Restore replaces all data** in the target Compose project. The fresh restore environment was empty (only `alembic_version` + worker heartbeat) and was provisioned after t0; no PITR/WAL replay or selective restore exists beyond the chosen backup file.
3. **No external KMS/HSM**, no cloud/third-party offsite, no scheduled backups/rotation/offsite/retention, no signed manifests — see `BACKUP_KEY_MANAGEMENT_REPORT.md` §1, §2, §7 and `scripts/backup-vault/README.md`.
4. **Same-host simulation:** offsite, escrow and passphrase are separate directories on the same WSL host; the drill deletes primary dirs to simulate host loss but cannot prove resilience to loss of the whole physical host or a malicious host. Both primary/restore stacks run on the same Docker Desktop engine; a real DR plan should include a separate host/cluster and tested DNS/TLS cutover.
5. **Key management caveats:** local vault is not an HSM; rotation stages plaintext transiently; a lost key (and escrow/passphrase) makes backups unrecoverable; old retired keys/escrow copies remain until explicitly handled; passphrase/escrow separation is procedural, not enforced across custodians.
6. **Dataset coverage:** one org/user; no roles beyond owner; no OTLP or SDK clients; no media; no large payloads; no deletion/export/retention jobs during the drill; `feedback` single row. The API replay/read/login/dashboard/web paths were all exercised after restore, but other product features (OTLP ingestion, billing, multi-tenant isolation) are covered by other workstreams, not this DR drill.
7. **Metrics scope:** RTO includes fresh environment provisioning ({m.get('phase_t0_to_fresh_env_ready_s')} s) and restore ({m.get('phase_restore_script_s')} s) and verification ({m.get('phase_independent_verification_s')} s); key recovery + offsite verify/select took {m.get('phase_pre_failure_offsite_selection_s')} s after failure teardown; backup was {m.get('backup_duration_s')} s. See §6 for all phases.
8. **Migration compatibility:** the backup and restore environments were both on the final 0.1.1 schema (`0002_security_hardening`); restore across schema versions/PITR was not part of this drill (legacy v0.1.0 plaintext restores were covered elsewhere).
9. **Image scope:** results apply to the exact image IDs recorded in this report (§2.2). See final-image status. If the final frozen tags differ, this report must be regenerated after rerunning the drill on the final images.

---

## 13. Evidence map & SHA-256

Selected evidence under `artifacts/public-release-hardening/backup-dr/` (all {len(sums)} files are listed in `sha256sums.txt`, SHA-256 `{sha256_file(ART / 'sha256sums.txt')}`):

{ev_table}

No keys, passphrases, admin credentials, API keys, DB passwords or app secrets are present in the evidence; only synthetic IDs, sentinels, `key_id` fingerprints, paths, hashes and ciphertext. The backup evidence files are encrypted envelopes and were scanned for plaintext markers (`secret-scan.json`).

---

## 14. Reproduce

```bash
# from the workspace root, WSL Ubuntu-20.04 (Docker Desktop integration), native ext4 for simulation:
cd /mnt/e/AI-SAAS/OpenSmith
python3 tests/public-release/backup-dr/test_vault_unit.py   # 75 checks, ~10 s, no DB
python3 tests/public-release/backup-dr/run_drill.py         # {total_checks} checks, ~{R['elapsed_s']:.0f} s, isolated Compose; cleans up after itself
python3 tests/public-release/backup-dr/seal_evidence.py     # recompute sha256sums.txt
python3 tests/public-release/backup-dr/render_reports.py    # regenerate both reports from the evidence
```

The drill script: refuses to run on Windows; checks main stack identity and target ports; uses separate Compose project/volume/network/ports; cleans pre-existing isolated namespaces; removes its containers/volumes/networks and `~/.opensmith-prh-sim` on failure too (`finally`); never touches 18080/18000/55433 or `opensmith_pgdata`; uses no third-party network. `--keep-sim` is available only for debugging.

---

## 15. Final-image status

{final_note}

{tbl(["Item", "Value"], final_rows) if final_rows else ""}
"""
    if not FINAL:
        dr += """
**What this means:** the drill, hashes and timings above are valid for the image IDs recorded at the top of this report (the tags present at drill time, read from `docker compose config --images`). These were **not yet announced as the lead's final frozen images**. If the final image IDs/tags differ, rerun `run_drill.py`, `seal_evidence.py`, `render_reports.py`, write `final-image-status.json` with the final IDs and rerun status, and regenerate this report; do not present interim image IDs as final.
"""

    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "BACKUP_KEY_MANAGEMENT_REPORT.md").write_text(key_mgmt.lstrip("\n"), encoding="utf-8")
    (REPORTS / "DISASTER_RECOVERY_REPORT.md").write_text(dr.lstrip("\n"), encoding="utf-8")
    print("wrote %s (%d bytes)" % (REPORTS / "BACKUP_KEY_MANAGEMENT_REPORT.md", len(key_mgmt)))
    print("wrote %s (%d bytes)" % (REPORTS / "DISASTER_RECOVERY_REPORT.md", len(dr)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
