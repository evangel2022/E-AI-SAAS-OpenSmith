#!/usr/bin/env bash
# Generate a random 256-bit OpenSmith backup key (64 hex characters).
#
# The key is written to a user-selected path (default: <repo>/.tmp/backup-key,
# ignored by git) with mode 600. The key value is NEVER printed. Keys are
# refused inside backups/, artifacts/ or .git/, and inside the git working tree
# unless the target is ignored.
#
# Keep the key somewhere OTHER than the backup directory and back it up
# separately: losing the key makes encrypted backups unrecoverable; leaking it
# plus a backup exposes the data.
#
# Usage: scripts/generate-backup-key.sh [--out PATH] [--force]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

OUT="${OPENSMITH_BACKUP_KEY_FILE:-$ROOT/.tmp/backup-key}"
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) shift; [ $# -gt 0 ] || { echo "ERROR: --out needs a path" >&2; exit 2; }; OUT="$1" ;;
    --out=*) OUT="${1#--out=}" ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

# Resolve relative paths against the repository root.
case "$OUT" in
  /*) FULL="$OUT" ;;
  *) FULL="$ROOT/$OUT" ;;
esac

# Canonicalise the directory even if the file does not exist yet.
FULL_DIR="$(dirname "$FULL")"
if [ ! -d "$FULL_DIR" ]; then
  mkdir -p -m 700 "$FULL_DIR" || { echo "ERROR: cannot create key directory: $FULL_DIR" >&2; exit 1; }
fi
FULL="$(cd "$FULL_DIR" && pwd)/$(basename "$FULL")"

case "$FULL" in
  "$ROOT"/backups/*|"$ROOT"/artifacts/*|"$ROOT"/.git/*)
    echo "ERROR: refusing to write a backup key inside backups/, artifacts/ or .git/ (keys must be stored separately from backups and evidence). Choose a path outside the repository, or the default .tmp/backup-key." >&2
    exit 2 ;;
esac
case "$FULL" in
  "$ROOT"/*)
    case "$FULL" in
      "$ROOT"/.tmp/*) ;;
      *)
        if command -v git >/dev/null 2>&1 && git -C "$ROOT" check-ignore -q -- "$FULL" 2>/dev/null; then
          :
        else
          echo "ERROR: refusing to write a backup key inside the git working tree at a non-ignored path: $FULL. Use the ignored .tmp/ directory or a path outside the repository." >&2
          exit 2
        fi ;;
    esac ;;
esac

if [ -e "$FULL" ] && [ "$FORCE" -ne 1 ]; then
  echo "ERROR: backup key already exists: $FULL. Refusing to overwrite it (use --force only if you intend to rotate the key; old backups will then need the old key)." >&2
  exit 1
fi

umask 077
if command -v openssl >/dev/null 2>&1; then
  HEX="$(openssl rand -hex 32)"
else
  HEX="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
fi
if ! printf '%s' "$HEX" | grep -Eq '^[0-9a-f]{64}$'; then
  echo "ERROR: failed to generate random key material." >&2
  exit 1
fi
( umask 077; printf '%s\n' "$HEX" > "$FULL" )
chmod 600 "$FULL"
KEY_ID="$(python3 -c 'import hashlib,sys;print(hashlib.sha256(bytes.fromhex(sys.argv[1])).hexdigest()[:16])' "$HEX" 2>/dev/null || true)"

MODE="$(stat -c '%a' "$FULL" 2>/dev/null || echo '600')"
echo "Backup key generated: $FULL"
if [ -n "$KEY_ID" ]; then
  echo "  key_id: $KEY_ID (non-secret fingerprint; printed to help match backups to keys)"
fi
echo "  permissions: $MODE"
if [ "$MODE" != "600" ] && [ "$MODE" != "400" ]; then
  case "$FULL" in
    /mnt/*)
      echo "  WARNING: chmod 600 did not take effect (mode $MODE). This path is on a Windows filesystem mounted into WSL (drvfs), which ignores POSIX modes; the key is protected by the Windows ACL of the parent directory. For POSIX 0600 protection, store the key on the Linux filesystem, e.g. --out \$HOME/.opensmith-backup-keys/backup-key." >&2 ;;
    *)
      echo "  WARNING: could not enforce mode 600 (mode $MODE); move the key to a POSIX filesystem with owner-only permissions." >&2 ;;
  esac
fi
echo "  The key value was not printed and is not stored in the repository or any backup."
echo "  Store this key separately from your backups (e.g. a password manager / secrets vault). Losing it makes encrypted backups unrecoverable."
