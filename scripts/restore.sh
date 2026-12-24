#!/usr/bin/env bash
# Restore an OpenSmith PostgreSQL backup. This REPLACES all data in the current
# Compose project (the project selected by COMPOSE_PROJECT_NAME / .env).
#
# Encrypted .osmbackup files (the v0.1.1 default) are auto-detected: the key is
# required, the HMAC-SHA256 tag and dump SHA-256 are verified BEFORE api/worker
# are stopped or the database is touched, and restored row counts are compared
# with the manifest inside the encrypted payload afterwards. Wrong key,
# tampering and row-count mismatches exit non-zero.
#
# Legacy raw pg_dump files (v0.1.0 backups, or v0.1.1 --plaintext opt-out
# files) are restored only with the explicit --legacy-plaintext flag; they
# carry no encryption and no integrity manifest.
#
# Exit codes: 0 ok; 1 general failure; 2 usage/config; 3 wrong backup key;
#             4 tampered/corrupt backup; 6 row-count mismatch or /ready failure
#             after restore.
#
# Requirements: docker (Compose v2), openssl, python3 (stdlib only), coreutils.
#
# Usage:
#   scripts/restore.sh <backup.osmbackup> [--key-file PATH] [--force]
#   scripts/restore.sh <backup.PLAINTEXT.dump> --legacy-plaintext [--force]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
HELPER="$ROOT/scripts/backup-payload.py"
# shellcheck source=scripts/backup-lib.sh
. "$ROOT/scripts/backup-lib.sh"

FILE=""
KEY_FILE_ARG=""
FORCE=0
LEGACY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --force|-f) FORCE=1 ;;
    --legacy-plaintext) LEGACY=1 ;;
    --key-file)
      shift
      [ $# -gt 0 ] || die "--key-file needs a path" 2
      KEY_FILE_ARG="$1" ;;
    --key-file=*) KEY_FILE_ARG="${1#--key-file=}" ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    --*) die "Unknown option: $1" 2 ;;
    *)
      if [ -z "$FILE" ]; then FILE="$1"; else die "Unexpected argument: $1" 2; fi ;;
  esac
  shift
done

if [ -z "$FILE" ]; then
  echo "Usage: scripts/restore.sh <backup> [--force] [--key-file PATH] [--legacy-plaintext]" >&2
  exit 2
fi
[ -f "$FILE" ] || die "Backup file not found: $FILE" 2
[ -s "$FILE" ] || die "Backup file is empty." 4
SRC="$(cd "$(dirname "$FILE")" && pwd)/$(basename "$FILE")"

command -v docker >/dev/null 2>&1 || die "Docker CLI was not found. Install Docker Engine/Desktop with the Compose plugin." 2
for tool in openssl python3 sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "Required tool not found on PATH: $tool" 2
done

TMPROOT="$ROOT/.tmp"
mkdir -p "$TMPROOT"
WORK="$TMPROOT/restore-$$-$(date +%s)"
( umask 077; mkdir -p "$WORK" )
chmod 700 "$WORK"
SERVICES_STOPPED=0

cleanup() {
  local rc=$?
  if [ "${SERVICES_STOPPED:-0}" -eq 1 ]; then
    echo "Restarting API and Worker..." >&2
    docker compose up -d api worker >/dev/null 2>&1 || true
  fi
  if [ -n "${WORK:-}" ] && [ -d "$WORK" ]; then rm -rf "$WORK" || true; fi
  exit "$rc"
}
trap cleanup EXIT

# ---- Auto-detect the backup format (binary-safe; touches no database) -------
HEAD32="$(head -c 32 "$SRC" | tr -d '\0')"
case "$HEAD32" in
  OPENSMITH-BACKUP-ENC-V1*) ENCRYPTED=1 ;;
  PGDMP*) ENCRYPTED=0 ;;
  *) die "Unrecognised backup file: not an encrypted OpenSmith backup and not a PostgreSQL custom-format dump. Nothing was changed." 4 ;;
esac

DUMP="$WORK/restore.dump"
MANIFEST=""

if [ "$ENCRYPTED" -eq 1 ]; then
  # ---- Authenticate + decrypt BEFORE stopping services / touching the DB ----
  if [ "$LEGACY" -eq 1 ]; then
    echo "NOTE: --legacy-plaintext is ignored for an encrypted .osmbackup file (auto-detected)." >&2
  fi
  resolve_backup_key "$KEY_FILE_ARG"
  PAYLOAD="$WORK/payload.bin"
  echo "Verifying backup key, integrity tag and decrypting (database not touched yet)..."
  decrypt_envelope "$SRC" "$PAYLOAD"
  python3 "$HELPER" unpack --payload "$PAYLOAD" --dump "$DUMP" --manifest-out "$WORK/manifest.json" \
    || die "Decrypted payload failed verification (manifest/dump hash mismatch). Database and services were NOT modified." 4
  MANIFEST="$WORK/manifest.json"
  python3 - "$MANIFEST" <<'PY'
import json
import sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
print(
    "Encrypted backup authenticated: app_version=%s created_utc=%s migration=%s tables=%d total_rows=%s"
    % (
        m.get("app_version"),
        m.get("created_utc"),
        (m.get("source") or {}).get("migration"),
        len(m.get("tables") or {}),
        m.get("total_rows"),
    )
)
PY
  echo "  key source: ${KEY_SOURCE}"
else
  # ---- Legacy plaintext path requires explicit opt-in -----------------------
  if [ "$LEGACY" -ne 1 ]; then
    die "Refusing to restore a plaintext backup without --legacy-plaintext. Plaintext dumps are unencrypted and carry no integrity manifest; pass --legacy-plaintext only for v0.1.0 legacy backups or explicit v0.1.1 --plaintext backups. Nothing was changed." 2
  fi
  if [ "$(head -c 5 "$SRC")" != "PGDMP" ]; then
    die "Legacy plaintext file is not a PostgreSQL custom-format dump (missing PGDMP magic). Nothing was changed." 4
  fi
  echo "WARNING: LEGACY PLAINTEXT RESTORE: the backup is unencrypted and has no manifest. Its integrity and row counts cannot be verified before/after restore." >&2
  cp "$SRC" "$DUMP" || die "Could not stage the plaintext backup." 1
fi

if [ "$FORCE" -ne 1 ]; then
  echo "WARNING: restore replaces all OpenSmith database data in the current Compose project with: $SRC" >&2
  answer=""
  read -r -p "Type RESTORE to continue: " answer || answer=""
  if [ "$answer" != "RESTORE" ]; then echo "Restore cancelled; nothing was changed." >&2; exit 1; fi
fi

pg_creds
TMP_NAME="opensmith-restore-$$.dump"

echo "Stopping API and Worker to release database connections..."
docker compose stop api worker >/dev/null || die "Could not stop api/worker." 1
SERVICES_STOPPED=1

if ! docker compose cp "$DUMP" "postgres:/tmp/${TMP_NAME}" >/dev/null; then
  die "Could not copy the backup into the PostgreSQL container." 1
fi

# Capture the dump TOC while it is in the container. Used to (a) cross-check the
# manifest table list for encrypted backups and (b) find tables that are not in
# the backup and must be dropped so the restored schema matches the backup.
TOC="$WORK/dump.toc"
if ! docker compose exec -T postgres pg_restore --list "/tmp/${TMP_NAME}" > "$TOC" 2>/dev/null; then
  docker compose exec -T postgres rm -f "/tmp/${TMP_NAME}" >/dev/null 2>&1 || true
  die "The dump archive could not be listed by pg_restore; the database was left unchanged." 1
fi
if [ -n "$MANIFEST" ]; then
  python3 "$HELPER" manifest-tables --manifest "$MANIFEST" > "$WORK/manifest.tables"
  python3 "$HELPER" toc-tables --toc "$TOC" > "$WORK/toc.tables"
  if ! cmp -s "$WORK/manifest.tables" "$WORK/toc.tables"; then
    docker compose exec -T postgres rm -f "/tmp/${TMP_NAME}" >/dev/null 2>&1 || true
    die "Backup manifest table list does not match the pg_dump archive (inconsistent/tampered backup). Database was left unchanged." 4
  fi
fi

# Remove live tables that are NOT part of the backup BEFORE pg_restore.
# pg_restore --clean only drops objects that exist in the dump; tables created
# by later migrations (e.g. 0002's audit_events / rate_limit_buckets when
# restoring a v0.1.0 dump) would linger AND their foreign keys would make
# `--clean` fail to drop the 0001 constraints. Restoring replaces all OpenSmith
# data, so dropping non-backup tables first makes the DB match the backup; the
# API entrypoint then upgrades an older backup to the current migration head.
table_counts "$WORK/counts.actual"
if ! python3 "$HELPER" extra-tables --toc "$TOC" --actual "$WORK/counts.actual" > "$WORK/extras.txt"; then
  docker compose exec -T postgres rm -f "/tmp/${TMP_NAME}" >/dev/null 2>&1 || true
  die "Could not compare live tables with the backup archive; database left unchanged." 6
fi
while IFS= read -r extra; do
  [ -n "$extra" ] || continue
  echo "Dropping table not present in the backup: public.${extra}"
  if ! docker compose exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c "DROP TABLE IF EXISTS public.\"${extra}\" CASCADE" >/dev/null; then
    docker compose exec -T postgres rm -f "/tmp/${TMP_NAME}" >/dev/null 2>&1 || true
    die "Could not drop extra table '${extra}' before restore; database left unchanged." 6
  fi
done < "$WORK/extras.txt"

echo "Restoring (single transaction, clean existing objects)..."
RESTORE_RC=0
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction /tmp/'"${TMP_NAME}" || RESTORE_RC=$?
docker compose exec -T postgres rm -f "/tmp/${TMP_NAME}" >/dev/null 2>&1 || true
if [ "$RESTORE_RC" -ne 0 ]; then
  die "pg_restore failed (exit ${RESTORE_RC}); the single transaction was rolled back. (Tables not present in the backup were already dropped; restarting the API re-applies migrations.)" 1
fi

echo "Restarting API and Worker..."
docker compose up -d api worker >/dev/null || die "Could not restart api/worker after restore." 1
SERVICES_STOPPED=0

# ---- Verify restored row counts against the manifest -----------------------
if [ -n "$MANIFEST" ]; then
  table_counts "$WORK/counts.actual"
  if ! python3 "$HELPER" compare --manifest "$MANIFEST" --counts "$WORK/counts.actual"; then
    die "Post-restore row-count verification FAILED against the backup manifest. The restore was applied and services were restarted, but the database does not match the backup manifest." 6
  fi
fi

# ---- Wait for /ready (database + migration head + worker heartbeat) --------
echo "Waiting for API readiness (/api/v1/ready: database, migrations, worker heartbeat)..."
READY=0
for _ in $(seq 1 75); do
  if docker compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=3)" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done
if [ "$READY" -ne 1 ]; then
  die "API/worker did not become ready after restore (GET /api/v1/ready was not 200). Inspect: docker compose logs --tail=100 api worker" 6
fi
echo "Restore complete; API /ready is ok."
