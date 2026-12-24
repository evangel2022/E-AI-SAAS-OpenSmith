#!/usr/bin/env bash
# Clean-checkout public release verification for OpenSmith v0.1.1.
# Usage: scripts/public-release/signing/verify-public-release.sh [--tars-dir DIR] [--check-docker]
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
py="${OPENSMITH_PYTHON:-python3}"
exec "$py" "$root/scripts/public-release/signing/verify_public_release.py" --repo-root "$root" "$@"
