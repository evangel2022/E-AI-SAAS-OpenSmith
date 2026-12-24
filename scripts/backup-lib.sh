#!/usr/bin/env bash
# Shared helpers for scripts/backup.sh, scripts/restore.sh and
# scripts/generate-backup-key.sh (Linux/WSL).  Sourced, not executed.
#
# Requires on PATH: docker (with Compose v2), openssl, python3, coreutils.
# The caller must set ROOT, HELPER, WORK before calling functions that use them.
#
# Envelope format (identical to scripts/backup-crypto.mjs / backup.ps1):
#   line 1 : OPENSMITH-BACKUP-ENC-V1
#   line 2 : header JSON (authenticated as AAD, not encrypted)
#   body   : "Salted__" || salt(8) || AES-256-CBC(PKCS#7, payload)
#   tag    : 32-byte HMAC-SHA256(raw key, line1 || line2 || body)
# KDF: PBKDF2-HMAC-SHA256(passphrase = 64 hex chars of the key, salt = body
# salt, 600000 iterations, dkLen 48 -> 32-byte AES-256 key + 16-byte IV), which
# is exactly `openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -salt`.
#
# Exit codes: 0 ok; 1 general; 2 usage/config; 3 wrong key; 4 tampered/corrupt;
#             5 (unused by this library); 6 row-count/readiness failure (restore.sh).

PBKDF2_ITERATIONS=600000

die() {
  local msg="$1"
  local code="${2:-1}"
  echo "ERROR: ${msg}" >&2
  exit "${code}"
}

# Resolve the backup key into KEY_HEX (64 lowercase hex chars), KEY_SOURCE and
# KEY_TMP (a private 0600 copy under $WORK used by openssl -pass file:).
# Precedence: explicit --key-file > OPENSMITH_BACKUP_KEY > OPENSMITH_BACKUP_KEY_FILE
# > <repo>/.tmp/backup-key. The key value is never printed or logged.
resolve_backup_key() {
  local explicit="${1:-}"
  local raw="" src="" mode=""
  if [ -n "$explicit" ]; then
    [ -f "$explicit" ] || die "Backup key file not found: ${explicit}. Generate one with scripts/generate-backup-key.sh (or --key-file)." 2
    src="$explicit"
    raw="$(cat "$explicit")"
  elif [ -n "${OPENSMITH_BACKUP_KEY:-}" ]; then
    raw="${OPENSMITH_BACKUP_KEY}"
    src="environment variable OPENSMITH_BACKUP_KEY"
  elif [ -n "${OPENSMITH_BACKUP_KEY_FILE:-}" ]; then
    src="${OPENSMITH_BACKUP_KEY_FILE}"
    [ -f "$src" ] || die "OPENSMITH_BACKUP_KEY_FILE points to a missing file: ${src}" 2
    raw="$(cat "$src")"
  else
    src="$ROOT/.tmp/backup-key"
    [ -f "$src" ] || die "No backup key found. Generate one with: scripts/generate-backup-key.sh (default .tmp/backup-key), or pass --key-file / set OPENSMITH_BACKUP_KEY_FILE / OPENSMITH_BACKUP_KEY." 2
    raw="$(cat "$src")"
  fi
  KEY_HEX="$(printf '%s' "$raw" | tr -d ' \t\r\n' | tr 'A-F' 'a-f')"
  if ! printf '%s' "$KEY_HEX" | grep -Eq '^[0-9a-f]{64}$'; then
    die "Backup key from ${src} is invalid: expected 32 random bytes as 64 hex characters." 2
  fi
  if [ "$src" != "environment variable OPENSMITH_BACKUP_KEY" ] && [ -f "$src" ]; then
    mode="$(stat -c '%a' "$src" 2>/dev/null || true)"
    case "$mode" in
      600|400) ;;
      *) [ -n "$mode" ] && echo "WARNING: backup key file ${src} has permissions ${mode} (recommended: 600)." >&2 ;;
    esac
  fi
  KEY_SOURCE="$src"
  KEY_TMP="$WORK/key"
  ( umask 077; printf '%s\n' "$KEY_HEX" > "$KEY_TMP" )
  chmod 600 "$KEY_TMP"
}

# Non-secret key identifier: first 16 hex chars of SHA-256(raw 32-byte key).
# Must match backup-crypto.mjs keyId() and backup.ps1/restore.ps1.
backup_key_id() {
  python3 -c 'import hashlib,sys;print(hashlib.sha256(bytes.fromhex(sys.argv[1])).hexdigest()[:16])' "$KEY_HEX"
}

# Encrypt $1 (payload file) into envelope $2. Sets ENVELOPE_KEY_ID.
# Uses KEY_HEX and KEY_TMP from resolve_backup_key.
encrypt_envelope() {
  local payload="$1" dest="$2" app_version="$3" created="$4"
  local key_id header="$WORK/enc.header.json" body="$WORK/enc.prefix"
  key_id="$(backup_key_id)"
  ENVELOPE_KEY_ID="$key_id"
  python3 "$HELPER" header --key-id "$key_id" --created "$created" --app-version "$app_version" --out "$header" \
    || die "Could not build the backup header." 1
  openssl enc -aes-256-cbc -pbkdf2 -iter "$PBKDF2_ITERATIONS" -md sha256 -salt \
    -pass file:"$KEY_TMP" -in "$payload" -out "$WORK/enc.body" \
    || die "AES-256-CBC encryption failed." 1
  {
    printf 'OPENSMITH-BACKUP-ENC-V1\n'
    cat "$header"
    cat "$WORK/enc.body"
  } > "$body" || die "Could not assemble the encrypted envelope." 1
  openssl dgst -sha256 -mac HMAC -macopt "hexkey:${KEY_HEX}" -binary "$body" > "$WORK/enc.tag" \
    || die "HMAC-SHA256 computation failed." 1
  { cat "$body"; cat "$WORK/enc.tag"; } > "${dest}.tmp" || die "Could not write the backup file." 1
  chmod 600 "${dest}.tmp"
  mv "${dest}.tmp" "$dest" || die "Could not move the backup file into place." 1
  printf 'key_id=%s cipher=aes-256-cbc kdf=pbkdf2-hmac-sha256 iterations=%s\n' "$key_id" "$PBKDF2_ITERATIONS"
}

# Verify + decrypt encrypted envelope $1 into payload file $2.  Checks, in
# order: magic, header, key id (exit 3 = wrong key), HMAC-SHA256 over the
# whole prefix+body (exit 4 = tampered/corrupt), then AES-256-CBC decrypt.
# Never touches the database; safe to call before stopping services.
# Uses KEY_HEX/KEY_TMP from resolve_backup_key.
decrypt_envelope() {
  local src="$1" out="$2"
  local total body_len body="$WORK/dec.body" tag="$WORK/dec.tag" calctag="$WORK/dec.calctag"
  local header="$WORK/dec.header.json" encbody="$WORK/dec.encbody" prefix_len="" file_key_id="" first=""
  first="$(head -c 24 "$src" | tr -d '\r\n\0')"
  [ "$first" = "OPENSMITH-BACKUP-ENC-V1" ] || die "Not an encrypted OpenSmith backup (bad magic)." 4
  total="$(wc -c < "$src" | tr -d ' ')"
  [ "$total" -gt 128 ] || die "Backup file is too short to be an encrypted OpenSmith backup." 4
  body_len=$((total - 32))
  head -c "$body_len" "$src" > "$body" || die "Could not read the encrypted backup." 1
  tail -c 32 "$src" > "$tag" || die "Could not read the backup authentication tag." 1
  head -n 2 "$body" | tail -n 1 | tr -d '\r' > "$header"
  [ -s "$header" ] || die "Encrypted backup header is missing or malformed." 4
  python3 "$HELPER" header-validate --file "$header" \
    || die "Encrypted backup header is unsupported or malformed (file tampered or incompatible version)." 4
  file_key_id="$(python3 "$HELPER" header-field --file "$header" --field key_id)"
  if [ "$file_key_id" != "$(backup_key_id)" ]; then
    die "Wrong backup key for this encrypted backup (key id does not match)." 3
  fi
  openssl dgst -sha256 -mac HMAC -macopt "hexkey:${KEY_HEX}" -binary "$body" > "$calctag" \
    || die "Could not compute the backup HMAC for verification." 1
  if ! cmp -s "$tag" "$calctag"; then
    die "Backup integrity check failed: HMAC-SHA256 mismatch (the file was tampered with or corrupted)." 4
  fi
  prefix_len="$(head -n 2 "$body" | wc -c | tr -d ' ')"
  tail -c +$((prefix_len + 1)) "$body" > "$encbody" || die "Could not extract the encrypted body." 1
  if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter "$PBKDF2_ITERATIONS" -md sha256 \
      -pass file:"$KEY_TMP" -in "$encbody" -out "$out" 2>"$WORK/dec.err"; then
    die "Decryption failed after successful integrity check (unexpected cipher error)." 4
  fi
  [ -s "$out" ] || die "Decrypted payload is empty." 4
}

# Read POSTGRES_USER / POSTGRES_DB from the postgres container -> PG_USER, PG_DB.
pg_creds() {
  local out=""
  out="$(docker compose exec -T postgres sh -c 'printf "%s\n%s\n" "$POSTGRES_USER" "$POSTGRES_DB"' | tr -d '\r')" \
    || die "Could not read PostgreSQL user/database from the postgres container." 1
  PG_USER="$(printf '%s\n' "$out" | sed -n '1p')"
  PG_DB="$(printf '%s\n' "$out" | sed -n '2p')"
  if [ -z "$PG_USER" ] || [ -z "$PG_DB" ]; then
    die "Unexpected output while reading PostgreSQL user/database." 1
  fi
}

# Count rows in every base table of schema public -> file $1 as "table|count".
table_counts() {
  local out="$1"
  local sql="SELECT c.relname || '|' || (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text::int FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname"
  docker compose exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -v ON_ERROR_STOP=1 -c "$sql" \
    | tr -d '\r' > "$out" || die "Failed to read table row counts from PostgreSQL." 1
  [ -s "$out" ] || die "No base tables found in schema public; refusing to treat this as an OpenSmith database." 1
}

app_version() {
  local out=""
  out="$(docker compose exec -T api python -c 'from app.config import APP_VERSION; print(APP_VERSION)' 2>/dev/null | tr -d '\r' | tail -n 1)" || out=""
  if [ -n "$out" ]; then printf '%s' "$out"; else printf 'unknown'; fi
}

migration_version() {
  local out=""
  out="$(docker compose exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -At -c 'SELECT version_num FROM alembic_version' 2>/dev/null | tr -d '\r' | tail -n 1)" || out=""
  if [ -n "$out" ]; then printf '%s' "$out"; else printf 'unknown'; fi
}

compose_project() {
  local cid="" project=""
  cid="$(docker compose ps -q postgres 2>/dev/null | head -n 1 | tr -d '\r')" || cid=""
  if [ -z "$cid" ]; then printf 'unknown'; return 0; fi
  project="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$cid" 2>/dev/null | tr -d '\r')" || project=""
  if [ -n "$project" ]; then printf '%s' "$project"; else printf 'unknown'; fi
}

file_sha256() {
  sha256sum "$1" | cut -d' ' -f1 | tr -d '\r'
}
