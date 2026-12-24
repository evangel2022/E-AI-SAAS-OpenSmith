#!/usr/bin/env bash
# Create a PostgreSQL custom-format backup of the running Compose stack.
#
# DEFAULT (v0.1.1+): the dump and a JSON manifest (app version, migration, row
# counts, dump SHA-256) are encrypted and authenticated with AES-256-CBC +
# HMAC-SHA256 (PBKDF2-HMAC-SHA256, 600,000 iterations) and written as
# opensmith-<UTC timestamp>.osmbackup. The key is read from a separate key file
# (or OPENSMITH_BACKUP_KEY / OPENSMITH_BACKUP_KEY_FILE) and is never written
# into the backup or printed. The format is interchangeable with
# scripts/backup.ps1 (same envelope, same manifest, same key file).
#
# --plaintext writes a legacy raw pg_dump (opensmith-<stamp>.PLAINTEXT.dump)
# with NO encryption and NO manifest. It is an explicit opt-out and is loudly
# labelled; restores of plaintext files require --legacy-plaintext.
#
# Requirements: docker (Compose v2), openssl, python3 (stdlib only), coreutils.
#
# Usage:
#   scripts/backup.sh [OUT_DIR] [--key-file PATH]
#   scripts/backup.sh [OUT_DIR] --plaintext
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
HELPER="$ROOT/scripts/backup-payload.py"
# shellcheck source=scripts/backup-lib.sh
. "$ROOT/scripts/backup-lib.sh"

OUT_DIR=""
KEY_FILE_ARG=""
PLAINTEXT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --key-file)
      shift
      [ $# -gt 0 ] || die "--key-file needs a path" 2
      KEY_FILE_ARG="$1" ;;
    --key-file=*) KEY_FILE_ARG="${1#--key-file=}" ;;
    --plaintext) PLAINTEXT=1 ;;
    --out)
      shift
      [ $# -gt 0 ] || die "--out needs a directory" 2
      OUT_DIR="$1" ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    --*) die "Unknown option: $1" 2 ;;
    *)
      if [ -z "$OUT_DIR" ]; then OUT_DIR="$1"; else die "Unexpected argument: $1" 2; fi ;;
  esac
  shift
done
OUT_DIR="${OUT_DIR:-$ROOT/backups}"

command -v docker >/dev/null 2>&1 || die "Docker CLI was not found. Install Docker Engine/Desktop with the Compose plugin." 2
for tool in openssl python3 sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "Required tool not found on PATH: $tool" 2
done

mkdir -p "$OUT_DIR" || die "Could not create output directory: $OUT_DIR" 1
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TMPROOT="$ROOT/.tmp"
mkdir -p "$TMPROOT"
WORK="$TMPROOT/backup-$$-$(date +%s)"
( umask 077; mkdir -p "$WORK" )
chmod 700 "$WORK"

SERVICES_STOPPED=0
cleanup() {
  local rc=$?
  if [ -n "${WORK:-}" ] && [ -d "$WORK" ]; then rm -rf "$WORK" || true; fi
  exit "$rc"
}
trap cleanup EXIT

# ---- Resolve key material up front (before touching the database) ----------
if [ "$PLAINTEXT" -ne 1 ]; then
  resolve_backup_key "$KEY_FILE_ARG"
fi

pg_creds
DUMP="$WORK/dump.pgdump"
DUMP_NAME="opensmith-backup-$$.dump"

# ---- Take counts + dump; retry if the database changed mid-backup ----------
# pg_dump is a consistent snapshot; the manifest counts are read right after it.
# If a writer commits between the snapshot and the counts, the before/after
# counts differ and we retry, so a successful backup's manifest matches the dump.
STABLE=0
for attempt in 1 2 3; do
  table_counts "$WORK/counts.before"
  echo "Dumping PostgreSQL (custom format, attempt ${attempt})..."
  if ! docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/'"${DUMP_NAME}"; then
    docker compose exec -T postgres rm -f "/tmp/${DUMP_NAME}" >/dev/null 2>&1 || true
    die "pg_dump failed." 1
  fi
  if ! docker compose cp "postgres:/tmp/${DUMP_NAME}" "$DUMP" >/dev/null; then
    docker compose exec -T postgres rm -f "/tmp/${DUMP_NAME}" >/dev/null 2>&1 || true
    die "docker compose cp failed while copying the dump out of the postgres container." 1
  fi
  docker compose exec -T postgres rm -f "/tmp/${DUMP_NAME}" >/dev/null 2>&1 || true
  table_counts "$WORK/counts.after"
  if cmp -s "$WORK/counts.before" "$WORK/counts.after"; then
    cp "$WORK/counts.after" "$WORK/counts.txt"
    STABLE=1
    break
  fi
  echo "WARNING: database row counts changed while the dump was being taken (attempt ${attempt} of 3); retrying." >&2
done
if [ "$STABLE" -ne 1 ]; then
  die "Database was being modified during backup; no backup was written. Quiesce writes (or retry) and run the backup again." 1
fi

[ -s "$DUMP" ] || die "pg_dump produced an empty file." 1
if [ "$(head -c 5 "$DUMP")" != "PGDMP" ]; then
  die "pg_dump output does not start with the PostgreSQL custom-format magic (PGDMP)." 1
fi

# ---- Verify the archive can be listed by pg_restore ------------------------
echo "Verifying archive contains a readable PostgreSQL custom-format dump..."
if ! docker compose cp "$DUMP" "postgres:/tmp/verify-${DUMP_NAME}" >/dev/null; then
  die "Could not copy the dump into the postgres container for verification." 1
fi
if ! docker compose exec -T postgres pg_restore --list "/tmp/verify-${DUMP_NAME}" >/dev/null 2>&1; then
  docker compose exec -T postgres rm -f "/tmp/verify-${DUMP_NAME}" >/dev/null 2>&1 || true
  die "pg_restore --list failed: the dump archive is not readable." 1
fi
docker compose exec -T postgres rm -f "/tmp/verify-${DUMP_NAME}" >/dev/null 2>&1 || true

DUMP_BYTES="$(wc -c < "$DUMP" | tr -d ' ')"
DUMP_SHA="$(file_sha256 "$DUMP")"
# worker_heartbeats is ephemeral runtime state (restarted worker adds a row
# before post-restore verification); the manifest excludes it. The dump still
# contains it and the TOC cross-check still covers it.
TABLE_COUNT="$(grep -v '^worker_heartbeats|' "$WORK/counts.txt" | wc -l | tr -d ' ')"
TOTAL_ROWS="$(grep -v '^worker_heartbeats|' "$WORK/counts.txt" | awk -F'|' '{s+=$2} END{print s+0}')"

# ---- Explicit legacy plaintext opt-out -------------------------------------
if [ "$PLAINTEXT" -eq 1 ]; then
  DEST="$OUT_DIR/opensmith-${STAMP}.PLAINTEXT.dump"
  n=2
  while [ -e "$DEST" ]; do DEST="$OUT_DIR/opensmith-${STAMP}-${n}.PLAINTEXT.dump"; n=$((n + 1)); done
  cp "$DUMP" "$DEST" || die "Could not write plaintext backup: $DEST" 1
  chmod 600 "$DEST" || true
  echo "WARNING: PLAINTEXT BACKUP (explicit --plaintext opt-out): this file is NOT encrypted, contains all database data in clear text, and has NO integrity manifest. Store it accordingly; restores require --legacy-plaintext." >&2
  echo "Plaintext legacy backup created: $DEST (${DUMP_BYTES} bytes, sha256 ${DUMP_SHA})"
  echo "  tables: ${TABLE_COUNT}; total rows: ${TOTAL_ROWS}"
  exit 0
fi

# ---- Encrypted (default) ---------------------------------------------------
APP_VERSION="$(app_version)"
MIGRATION="$(migration_version)"
PROJECT="$(compose_project)"
CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
TOOL="opensmith-backup/0.1.1 (backup.sh)"

python3 "$HELPER" manifest \
  --counts "$WORK/counts.txt" --dump "$DUMP" --out "$WORK/manifest.json" \
  --created "$CREATED" --app-version "$APP_VERSION" --migration "$MIGRATION" \
  --project "$PROJECT" --database "$PG_DB" --tool "$TOOL" \
  || die "Could not build the backup manifest." 1
python3 "$HELPER" pack --manifest "$WORK/manifest.json" --dump "$DUMP" --out "$WORK/payload.bin" \
  || die "Could not build the encrypted payload." 1

DEST="$OUT_DIR/opensmith-${STAMP}.osmbackup"
n=2
while [ -e "$DEST" ]; do DEST="$OUT_DIR/opensmith-${STAMP}-${n}.osmbackup"; n=$((n + 1)); done
encrypt_envelope "$WORK/payload.bin" "$DEST" "$APP_VERSION" "$CREATED" > "$WORK/enc.info"
ENC_INFO="$(cat "$WORK/enc.info")"

# Round-trip verification: decrypt the written file and compare payloads.
decrypt_envelope "$DEST" "$WORK/verify.payload"
if ! cmp -s "$WORK/payload.bin" "$WORK/verify.payload"; then
  die "Written backup failed round-trip verification (decrypted payload differs)." 1
fi

if [ -n "${OPENSMITH_BACKUP_KEY:-}" ]; then
  echo "WARNING: key was supplied via OPENSMITH_BACKUP_KEY; prefer an owner-only key file (scripts/generate-backup-key.sh)." >&2
fi

CIPHER_BYTES="$(wc -c < "$DEST" | tr -d ' ')"
CIPHER_SHA="$(file_sha256 "$DEST")"
echo "Encrypted backup created and verified: $DEST"
echo "  ciphertext bytes: ${CIPHER_BYTES}; sha256: ${CIPHER_SHA}"
echo "  envelope: ${ENC_INFO}"
echo "  payload: app_version=${APP_VERSION} migration=${MIGRATION} tables=${TABLE_COUNT} total_rows=${TOTAL_ROWS} created_utc=${CREATED}"
echo "  key source: ${KEY_SOURCE} (key material is not printed or stored in the backup)"
