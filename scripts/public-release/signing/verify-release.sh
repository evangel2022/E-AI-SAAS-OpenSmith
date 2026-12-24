#!/usr/bin/env bash
# OpenSmith v0.1.1 release verification gate (POSIX wrapper).
#
# Usage:
#   scripts/public-release/signing/verify-release.sh
#   OPENSMITH_COSIGN_CMD=cosign scripts/public-release/signing/verify-release.sh
#   scripts/public-release/signing/verify-release.sh --check-docker
#
# Exit 0 = PASS (publish allowed); non-zero = FAIL (REFUSE PUBLISH).
# The release public-key SHA-256 is pinned below on purpose; update it on key
# rotation (deploy/release-keys/release-key.json -> public_key_pem_sha256).
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
PY="${PYTHON:-python3}"
[ -x "$ROOT/.tmp/sc-tools/Scripts/python.exe" ] && PY="$ROOT/.tmp/sc-tools/Scripts/python.exe"
[ -x "$ROOT/.tmp/sc-tools/bin/python" ] && PY="$ROOT/.tmp/sc-tools/bin/python"
MANIFEST="${OPENSMITH_MANIFEST:-artifacts/public-release-hardening/signing/release/release-manifest.json}"
PUBKEY="${OPENSMITH_PUBLIC_KEY:-deploy/release-keys/opensmith-release-v0.1.1.pub.pem}"
EXPECTED_PIN="${OPENSMITH_EXPECTED_KEY_SHA256:-bfa7a2477cc3e25a9d95ead5774d827758e1db1a6d00ff15cdf2061fd7bbbae2}"
JSON_OUT="${OPENSMITH_VERIFY_JSON:-artifacts/public-release-hardening/signing/release/verification-result.json}"

"$PY" "$ROOT/scripts/public-release/signing/verify_release.py" \
  --repo-root "$ROOT" \
  --manifest "$MANIFEST" \
  --public-key "$PUBKEY" \
  --expected-public-key-sha256 "$EXPECTED_PIN" \
  --json-out "$JSON_OUT" "$@"
code=$?
if [ "$code" -eq 0 ]; then
  echo "RELEASE GATE: PASS - publish allowed."
else
  echo "RELEASE GATE: FAIL (exit $code) - REFUSE PUBLISH." >&2
fi
exit "$code"
