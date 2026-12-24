#!/usr/bin/env bash
# Generate a self-signed TLS certificate for LOCAL OpenSmith TLS validation.
#
# NOT FOR PRODUCTION: a self-signed certificate is only for local testing.
# For a real deployment, place a CA-issued certificate chain in fullchain.pem
# and its private key in privkey.pem (same directory) and restart the tls
# service. This script never prints private key material.
#
# Output (default: <repo>/.tmp/tls-certs, ignored by git):
#   fullchain.pem   self-signed certificate (mode 644)
#   privkey.pem     private key (mode 600)
#
# The key/cert are refused inside tracked repository paths and inside
# backups/ or artifacts/ -- keep private keys out of evidence and git.
#
# Requirements: openssl (OpenSSL 1.1.1+).
#
# Usage:
#   bash deploy/tls/generate-cert.sh [--out-dir DIR] [--days 30] [--cn localhost] [--force]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="${OPENSMITH_TLS_CERTS_DIR:-$ROOT/.tmp/tls-certs}"
DAYS=30
CN="localhost"
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out-dir) shift; [ $# -gt 0 ] || { echo "ERROR: --out-dir needs a path" >&2; exit 2; }; OUT_DIR="$1" ;;
    --out-dir=*) OUT_DIR="${1#--out-dir=}" ;;
    --days) shift; [ $# -gt 0 ] || { echo "ERROR: --days needs a number" >&2; exit 2; }; DAYS="$1" ;;
    --days=*) DAYS="${1#--days=}" ;;
    --cn) shift; [ $# -gt 0 ] || { echo "ERROR: --cn needs a name" >&2; exit 2; }; CN="$1" ;;
    --cn=*) CN="${1#--cn=}" ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "ERROR: unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v openssl >/dev/null 2>&1 || { echo "ERROR: openssl not found on PATH." >&2; exit 2; }
if ! printf '%s' "$CN" | grep -Eq '^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$'; then
  echo "ERROR: --cn must be a hostname-like value (letters, digits, dots, hyphens)." >&2
  exit 2
fi
if ! printf '%s' "$DAYS" | grep -Eq '^[0-9]+$' || [ "$DAYS" -lt 1 ] || [ "$DAYS" -gt 3650 ]; then
  echo "ERROR: --days must be an integer between 1 and 3650." >&2
  exit 2
fi

case "$OUT_DIR" in
  /*) FULL_DIR="$OUT_DIR" ;;
  *) FULL_DIR="$ROOT/$OUT_DIR" ;;
esac

# Resolve/verify the target directory. Refuse key material inside tracked repo
# paths, backups/ or artifacts/.
if [ ! -d "$FULL_DIR" ]; then
  mkdir -p -m 700 "$FULL_DIR" || { echo "ERROR: cannot create certificate directory: $FULL_DIR" >&2; exit 1; }
fi
FULL_DIR="$(cd "$FULL_DIR" && pwd)"
case "$FULL_DIR" in
  "$ROOT"/backups|"$ROOT"/backups/*|"$ROOT"/artifacts|"$ROOT"/artifacts/*|"$ROOT"/.git|"$ROOT"/.git/*)
    echo "ERROR: refusing to write TLS private keys inside backups/, artifacts/ or .git/. Use the ignored .tmp/ directory or a path outside the repository." >&2
    exit 2 ;;
esac
case "$FULL_DIR" in
  "$ROOT"|"$ROOT"/*)
    case "$FULL_DIR" in
      "$ROOT"/.tmp|"$ROOT"/.tmp/*) ;;
      *)
        if ! command -v git >/dev/null 2>&1 || ! git -C "$ROOT" check-ignore -q -- "$FULL_DIR/privkey.pem" 2>/dev/null; then
          echo "ERROR: refusing to write TLS private keys inside the repository outside the ignored .tmp/ directory: $FULL_DIR. Use .tmp/tls-certs (default) or a path outside the repository." >&2
          exit 2
        fi ;;
    esac ;;
esac

CERT="$FULL_DIR/fullchain.pem"
KEY="$FULL_DIR/privkey.pem"
if [ -e "$KEY" ] || [ -e "$CERT" ]; then
  if [ "$FORCE" -ne 1 ]; then
    echo "ERROR: certificate/key already exist in $FULL_DIR. Refusing to overwrite (use --force to regenerate)." >&2
    exit 1
  fi
  rm -f "$KEY" "$CERT"
fi

ERR_FILE="$FULL_DIR/.openssl-req.err"
( umask 077; openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days "$DAYS" \
    -subj "/CN=${CN}" \
    -addext "subjectAltName=DNS:localhost,DNS:${CN},IP:127.0.0.1" \
    -addext "keyUsage=digitalSignature,keyEncipherment,keyCertSign" \
    -addext "extendedKeyUsage=serverAuth" \
    -keyout "$KEY" -out "$CERT" 2>"$ERR_FILE" ) || {
  echo "ERROR: openssl failed to generate the self-signed certificate:" >&2
  sed -n '1,12p' "$ERR_FILE" >&2 || true
  rm -f "$ERR_FILE" "$KEY" "$CERT"
  exit 1
}
rm -f "$ERR_FILE"
chmod 600 "$KEY"
chmod 644 "$CERT"

# The certificate and private key must match.
CERT_MOD="$(openssl x509 -noout -modulus -in "$CERT" | openssl sha256 | awk '{print $NF}')"
KEY_MOD="$(openssl rsa -noout -modulus -in "$KEY" 2>/dev/null | openssl sha256 | awk '{print $NF}')"
if [ -z "$CERT_MOD" ] || [ "$CERT_MOD" != "$KEY_MOD" ]; then
  echo "ERROR: generated certificate and private key do not match." >&2
  exit 1
fi

echo "Self-signed TLS certificate generated for LOCAL testing:"
echo "  directory: $FULL_DIR"
echo "  certificate: $CERT (mode $(stat -c '%a' "$CERT" 2>/dev/null || echo '644'))"
echo "  private key: $KEY (mode $(stat -c '%a' "$KEY" 2>/dev/null || echo '600')) -- never commit or share this key"
openssl x509 -in "$CERT" -noout -subject -issuer -enddate -fingerprint -sha256 2>/dev/null | sed 's/^/  /'
openssl x509 -in "$CERT" -noout -ext subjectAltName 2>/dev/null | sed 's/^/  /'
echo "  self-signed: yes (NOT a publicly trusted certificate; browsers will warn until replaced)."
echo "  For production, replace fullchain.pem/privkey.pem with a CA-issued certificate and key, then restart the tls service."
