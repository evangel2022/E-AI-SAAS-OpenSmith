# OpenSmith local backup key vault, rotation & offsite tooling

`osmvault.py` is a small, dependency-light **local** key-management helper for the
OpenSmith encrypted backup key (`scripts/backup.sh` / `backup.ps1`,
`.osmbackup` = AES-256-CBC + HMAC-SHA256, PBKDF2-HMAC-SHA256 600k, separate
256-bit key). It also implements **key rotation** (decrypt + re-encrypt) and a
**transport-neutral offsite** copy flow (encrypted objects + manifest + retention).

> **This is NOT an enterprise KMS/HSM.** There is no network service, HSM,
> hardware-backed key, multi-person approval, external KMS / Secret Manager /
> Vault integration, key escrow service, or cloud upload. It is a single-operator
> local vault: POSIX `0600/0700` (or a Windows ACL restricted to the current
> user) plus an optional passphrase-encrypted key backup. See
> [Key loss & break-glass](#key-loss--break-glass) and the limitations below.
> Raw validation evidence and internal reports are not part of the public
> repository; this README summarizes what was tested and what was not.

## Requirements

* Python 3.8+ (stdlib only)
* OpenSSL CLI (1.1.1+ / 3.x) for passphrase-encrypted key backups, envelope
  verification and rotation. The tested path is Linux/WSL (Ubuntu-20.04,
  OpenSSL 1.1.1f, Python 3.8). Key generation / listing / permission checks also
  run on Windows Python; the OpenSSL-dependent commands are documented/tested
  for Linux/WSL only (running them on Windows requires an `openssl` on `PATH`).
* `docker` + Compose v2 only when you run `scripts/backup.sh` / `restore.sh`
  themselves; the vault itself does not call Docker.

## Quick start

Use a vault path **outside the repository** on a native POSIX filesystem
(e.g. `~/.opensmith-backup-vault` in WSL/Linux or a Windows user profile
directory), separate from the backup directory. The tool refuses vaults/key
backups inside `.git/`, `backups/`, reserved internal directories and
non-ignored repo paths.

```bash
# 1) create the vault and a 256-bit key (no key material is printed)
python3 scripts/backup-vault/osmvault.py generate --vault ~/.opensmith-backup-vault --label prod-2026

# 2) verify owner-only permissions and key format (exit 1 on a problem)
python3 scripts/backup-vault/osmvault.py check --vault ~/.opensmith-backup-vault

# 3) take an encrypted backup with that key (existing v0.1.1 script, unchanged)
KEY=$(python3 scripts/backup-vault/osmvault.py list --vault ~/.opensmith-backup-vault --json \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["active_key_id"])')
scripts/backup.sh --out ~/.opensmith-backups --key-file ~/.opensmith-backup-vault/keys/$KEY.key

# 4) create a recovery passphrase (stored separately!) and a passphrase-encrypted key backup
python3 scripts/backup-vault/osmvault.py new-passphrase --out ~/.opensmith-recovery/recovery-passphrase
python3 scripts/backup-vault/osmvault.py backup-key --vault ~/.opensmith-backup-vault \
    --key-id $KEY --out ~/.opensmith-key-escrow/key-$KEY.osmkey \
    --passphrase-file ~/.opensmith-recovery/recovery-passphrase

# 5) verify the backup envelope + manifest without touching a database
python3 scripts/backup-vault/osmvault.py verify-backup \
    --file ~/.opensmith-backups/opensmith-<stamp>.osmbackup \
    --key-file ~/.opensmith-backup-vault/keys/$KEY.key

# 6) recover the key (e.g. after the vault directory is lost)
python3 scripts/backup-vault/osmvault.py recover-key --in ~/.opensmith-key-escrow/key-$KEY.osmkey \
    --out ~/.opensmith-restore/recovered-key --passphrase-file ~/.opensmith-recovery/recovery-passphrase

# 7) restore with the existing restore script
scripts/restore.sh ~/.opensmith-backups/opensmith-<stamp>.osmbackup --key-file ~/.opensmith-restore/recovered-key --force
```

### Command reference

| Command | Purpose |
|---|---|
| `generate [--vault DIR] [--label NAME]` | Generate a new 32-byte random key; write `keys/<key_id>.key` (`0600`), mark it active, retire the previous active key (file kept). Prints only `key_id`. |
| `import-key --key-file PATH` | Import an existing key file (e.g. a recovered copy) into a vault. |
| `list` | List keys, states (`active`/`retired`/`destroyed`), fingerprints and paths. |
| `check [--vault DIR]` / `check --key-file PATH` | Validate key format, fingerprint, ownership and permissions (POSIX `0600`/`0700`; Windows `icacls` owner-only). Exit `1` on failure. |
| `fingerprint --key-file PATH` | Print the non-secret `key_id` = first 16 hex of `SHA-256(raw 32-byte key)` — identical to the key id in the backup envelope. |
| `new-passphrase --out FILE` | Generate a high-entropy recovery passphrase into an owner-only file; the value is not displayed. Store it separately from the key backup. |
| `backup-key --key-id ID --out FILE --passphrase-file F` | Write a passphrase-encrypted key backup (`OSMKEY` envelope, AES-256-CBC + HMAC-SHA256, PBKDF2 600k) and round-trip self-verify it. |
| `recover-key --in FILE --out FILE --passphrase-file F [--expect-key-id ID]` | Authenticate + decrypt a key backup; writes an owner-only key file. Wrong passphrase → exit `3`; nothing written. |
| `verify-backup --file X.osmbackup --key-file K [--json]` | Full envelope verify + decrypt + payload/manifest/dump SHA-256 validation **without a database**. Wrong key `3`, tamper/corrupt `4`. |
| `rotate --vault DIR --from-key-id A --to-key-id B (--file SRC --out DST \| --in-place \| --backup-dir DIR --apply)` | Re-encrypt backups from key A to key B (decrypt + verify + re-encrypt + verify). `--keep-original` keeps a rollback copy (directory mode). |
| `retire-key --key-id ID [--destroy --confirm]` | Mark a key retired, or irreversibly delete it (gated; active keys require `--force-active`). |
| `offsite-push --backup FILE --offsite DIR [--keep N]` | Copy an encrypted `.osmbackup` into a separate offsite directory as a content-addressed object, append a version to the manifest, write `SHA256SUMS`, apply retention `keep N` (default 3; `0` = keep all), verify. Refuses plaintext `PGDMP`. |
| `offsite-verify --offsite DIR [--key-file K]` | Verify manifest ↔ object size/SHA-256, envelope header/key_id, `SHA256SUMS`, unreferenced objects; with `--key-file` also decrypts and validates every payload. Exit `4` on any mismatch. |
| `offsite-list --offsite DIR` | List retained versions (and pruned history). |
| `offsite-select --offsite DIR --out FILE [--version V] [--key-file K]` | Verify the offsite copy, pick the latest (or explicit) version, stage a `0600` copy with matching SHA-256. |
| `offsite-prune --offsite DIR --keep N` | Apply retention manually, garbage-collect unreferenced objects, re-verify. |

All commands that emit data support `--json`; none prints key material or a
passphrase. Use `--help` for details.

## How keys are stored and protected

```
<vault>/                         0700 (Windows: ACL current user)
  vault.json                     non-secret metadata: key ids, labels, states, rotation timestamps
  keys/<key_id>.key              64 lowercase hex chars (32 random bytes) + newline, 0600
  rotation-log.jsonl             rotation audit: file names, old/new key ids, before/after SHA-256
  tmp/                           private 0700 scratch (plaintext during rotation); cleaned per operation
```

* `key_id` is a fingerprint, not secret material. It is deliberately the same id
  that the existing `backup.sh` / `backup.ps1` / `restore.sh` print and put in the
  envelope header, so a backup can be matched to a key without exposing the key.
* **POSIX**: key files must be owner-only (`0600`/`400`); the vault directory
  `0700`. `check` fails if group/other bits are set or the owner is not the
  current user. For WSL, keep the vault/key on the native ext4 filesystem
  (`~`), not under `/mnt/e` (drvfs ignores POSIX modes).
* **Windows**: `generate` restricts the vault and key file with `icacls
  /inheritance:r /grant:r "<current-user>:F"`; `check` parses `icacls` and
  fails on broad principals (`Everyone`, `Users`, `Authenticated Users`, …) or
  unexpected principals. This path was tested on Windows 11 (see
  "What was tested vs. not tested" below).
* Path guards: a vault, key backup or offsite copy can never be written inside
  the repository's `.git/`, `backups/` or reserved internal directories; inside
  the working tree only git-ignored scratch locations are allowed, and the
  default is outside the repo.
* **Passphrase handling**: read only from an owner-only `--passphrase-file` or
  `OPENSMITH_VAULT_PASSPHRASE`. Never accepted on argv, never written to
  metadata/logs/output. Minimum 12 characters (high-entropy values are generated
  by `new-passphrase`). The passphrase file itself must be owner-only.

### Passphrase-encrypted key backup format (`OSMKEY`)

```
line 1 : OPENSMITH-KEY-BACKUP-V1
line 2 : header JSON  {format, version, cipher: aes-256-cbc, mac: hmac-sha256,
                       kdf: pbkdf2-hmac-sha256, iterations: 600000, digest: sha256,
                       hmac_kdf, hmac_domain, key_id, created_utc, tool}
body   : "Salted__" || salt(8) || AES-256-CBC/PKCS#7( 64-char hex key + "\n" )   [openssl enc -pbkdf2 600k]
tag    : HMAC-SHA256( PBKDF2-HMAC-SHA256(passphrase, same salt || "opensmith-key-backup-hmac-v1", 600k, 32),
                      line1 || line2 || body )                                  [32 bytes]
```

The encryption key is derived by OpenSSL's PBKDF2 from the passphrase and the
8-byte salt in the body. The MAC key uses a separate PBKDF2 derivation with the
same salt plus a domain separator, so MAC and cipher keys are independent.
Decryption verifies the MAC first (wrong passphrase or tampering → exit `3`),
then decrypts and checks that the recovered key's `key_id` equals the header.
The key backup is never stored in the same directory as the backups; the
passphrase should live with a different custodian (password manager / offline
medium). **No key material or passphrase is written to evidence or reports.**

### Rotation (`rotate`)

Rotation re-encrypts existing `.osmbackup` files from key A to key B **without a
database**: with A it authenticates + decrypts the envelope (header, key_id,
HMAC, AES), validates the manifest and dump SHA-256; it then builds a new
`OPENSMITH-BACKUP-ENC-V1` envelope under B (same header fields; adds
`reencrypted_from_key_id`, `reencrypted_utc`, `reencryption_tool`,
`reencrypted_original_created_utc`), writes it atomically (`0600`), verifies the
new envelope with B, confirms the payload/dump SHA-256 is unchanged, and
confirms **old key A is rejected by the new envelope** before replacing the
target. Only after all files succeed does it mark A retired / B active and
append to `rotation-log.jsonl`.

Operational caveats:

* **Plaintext is staged transiently** in a private `0700` temp dir (files `0600`)
  on the vault host (under `<vault>/tmp/`) during re-encryption and removed
  afterwards. It is not protected from a host compromise, memory/swap or
  filesystem forensics while rotation runs. For very large or highly sensitive
  databases, prefer taking a **fresh backup with the new key** while the old
  key remains available, let old backups expire, and only then retire/destroy
  the old key. `rotate` is for re-keying backups already taken / for keeping
  old backups decryptable under a new key.
* Directory mode (`--backup-dir DIR --apply`) is sequential; a mid-run failure
  leaves already-rotated files under B and the rest under A. Both keys are kept,
  the rotation log is only written after full success, and rerunning the same
  command is safe (files already under B are skipped). `--keep-original` writes
  `<name>.old-key-<A>.osmbackup` copies for rollback — these still need A, so
  destroy A only after removing/rotating them.
* A backup encrypted with an unknown/lost old key **cannot** be rotated:
  `rotate` fails closed (exit `2`) and leaves every file untouched. See
  [Key loss & break-glass](#key-loss--break-glass).
* `retire-key --destroy --confirm` deletes the key file. Doing this before all
  backups under that key are rotated/destroyed makes those backups permanently
  unrecoverable. A retired key is kept by default.

## Offsite flow (transport-neutral simulation)

The offsite directory is just a directory: the operator (or a future adapter)
copies it to a real offsite target (e.g. encrypted object storage, a remote
backup server, offline media). This repository does **not** implement rclone/S3
upload, cloud credentials, object-lock, or remote key custody; the drill uses a
separate local directory on WSL ext4 and states that limitation explicitly.

```
<offsite>/
  manifest.json      format, retention_keep, next_seq, versions[] (version id, seq,
                     replicated_utc, object, sha256, bytes, key_id, envelope metadata,
                     source name/path), pruned[] history
  SHA256SUMS         "<sha256>  objects/<sha256>.osmbackup" for every referenced object
  objects/<sha256>.osmbackup    content-addressed, unchanged encrypted envelope, 0600
```

* Versions are named `v<seq>-<UTCstamp>-<sha256[:8]>`; the object is
  content-addressed (deduplicated), and retention keeps the newest `keep`
  versions by `seq`, records pruned versions, then garbage-collects unreferenced
  objects and rewrites `SHA256SUMS`.
* `offsite-push` is an **independent copy** from the backup directory; it
  refuses plaintext `PGDMP` input and requires the encrypted envelope magic +
  header; it verifies the copied SHA-256 and reads back manifest/objects.
* `offsite-verify` checks object size/SHA-256, envelope key id, `SHA256SUMS`,
  unreferenced objects, and (with `--key-file`) decrypts and validates every
  payload; a flipped ciphertext byte or missing/edited object fails (exit 4).
* `offsite-select` refuses to stage from an offsite copy that fails verification
  and copies the chosen version to a restore-staging path with a verified hash.
* **What is not protected**: `manifest.json` and `SHA256SUMS` are plain
  checksums, not an authenticated/signed manifest. They detect corruption and
  naive tampering, but an attacker who can rewrite both the manifest and the
  objects can present a different (still encrypted) backup. For real production
  offsite use, add an immutable/versioned bucket with object lock, a separate
  retention policy, and sign the manifest with a key held elsewhere (not
  implemented here). Also protect the offsite copy from deletion (the `prune`
  step can delete the only remote copy if retention is misconfigured).

### Real cloud/offsite: what remains

To turn this into production offsite/DR you still need: (1) a remote target and
transport (e.g. `rclone`/S3 CLI with TLS + server-side/in-transit encryption,
or a remote SFTP host), (2) credentials/roles with least privilege and
authorization to run it, (3) an immutable/versioned bucket + lifecycle/object
lock and separate retention ownership, (4) a remote key custodian or KMS/HSM for
the key-encryption key and passphrase, (5) authenticated/signed manifests and
alerting on backup/verification failures, (6) a schedule (cron/Task
Scheduler/systemd timer) and automatic restore drills. None of those are
implemented or claimed here.

## Key loss & break-glass

Encrypted backups are only as recoverable as the key. There is no backdoor.

1. **Key file missing but vault/escrow exists** — `recover-key` from the
   passphrase-encrypted key backup using the separately stored passphrase.
   `--expect-key-id` guards against using the wrong escrow piece.
2. **Passphrase lost but key file/vault exists** — keep using the key; generate
   a new passphrase and re-issue `backup-key` immediately. The old encrypted key
   backup is unusable without the old passphrase.
3. **Both key and key backup lost/unreadable** — backups encrypted with that key
   are **permanently unrecoverable**; do not delete them until business/legal
   retention says so, in case a copy of the key resurfaces. Rotate
   (generate key B, take fresh backups with B) going forward. Restore the most
   recent backup you still have a key for (break-glass), accepting the data-loss
   window; communicate the loss. `rotate` fails closed and cannot resurrect old
   data.
4. **Key compromised** — generate B, rotate all backups (`rotate --keep-original`
   if you need rollback), re-issue the key escrow under B with a new passphrase,
   verify old key A is rejected, then `retire-key --destroy --confirm` on A
   **only after** every backup under A is rotated or expired. Destroying A is
   break-glass/revocation: backups under A become unrecoverable.
5. **Key file/escrow/vault access control failure** — treat backups as exposed;
   rotate + destroy the exposed key, re-escrow, and review copies.

`tests/public-release/backup-dr/test_vault_unit.py` verifies the fail-closed
behaviour on copies (missing old key → rotation exit 2 with untouched file; backup
under a lost key is not decryptable with another key; destroying a retired key
removes it; missing key file exit 2). Destructive loss of the only key copy is
documented, not performed.

## What was tested vs. not tested

Tested by the project's backup/DR validation (raw evidence is not published):

* `test_vault_unit.py` — 75/75 checks: generation/fingerprint, POSIX 0600/0700
  and relaxed-permission failures, encrypted key backup roundtrip, wrong
  passphrase, tampered key backup, passphrase-file permission and weak-passphrase
  rejection, verify-backup wrong-key/tamper, offsite push/verify/select/tamper/
  plaintext refusal, retention keep-2 prune + GC, rotation (copy, in-place
  directory + keep-original, skip already-B), old-key rejection, key-loss
  fail-closed, destroy gating.
* `run_drill.py` — full isolated DR drill (64/64 checks): real encrypted backup
  + offsite copy + key escrow, simulated total primary loss, key recovery from
  escrow, restore into a fresh isolated stack, row counts/invariants/admin/API/
  dashboard/web verification, rotation A→B restored end-to-end with recovered B,
  old-key/wrong-key rejection before DB touch, offsite retention, key-loss
  fail-closed.
* Windows ACL checks (key generation/check; broad `Everyone` grant rejected;
  reserved internal path refused).

Not tested / not implemented: external KMS/HSM/Secret Manager/Vault; cloud or
remote offsite transport and credentials; scheduled backup/rotation/offsite
jobs; multi-user RBAC/dual control/split knowledge; Shamir/paper recovery codes;
key expiry/rotation policy enforcement; Windows-native run of the OpenSSL-backed
commands (`backup-key`/`recover-key`/`rotate`/`offsite-*`); hardware-backed keys;
signed/authenticated offsite manifests; protection against a compromised host
or same-user malware; Windows DPAPI/CNG integration; large (GB-scale) backups and
rotation throughput.
