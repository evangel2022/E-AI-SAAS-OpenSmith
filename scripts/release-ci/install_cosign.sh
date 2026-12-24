#!/usr/bin/env bash
# Install pinned sigstore/cosign v3.1.7 (linux-amd64) for the signed release gate.
# The official release binary is verified against the SHA-256 pulled from the
# v3.1.7 cosign_checksums.txt (same checksum recorded in
# artifacts/public-release-hardening/signing/tools/cosign_checksums.txt).
# No registry login, no keyless/OIDC, no Rekor upload: cosign is only used by
# verify-release.sh to verify the offline detached release signature.
set -euo pipefail

COSIGN_VERSION="${COSIGN_VERSION:-3.1.7}"
COSIGN_SHA256="${COSIGN_SHA256:-51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe}"
asset="cosign-linux-amd64"
url="https://github.com/sigstore/cosign/releases/download/v${COSIGN_VERSION}/${asset}"
bin_dir="${CI_TOOLS_DIR:-$HOME/.local/bin}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Installing cosign v${COSIGN_VERSION} (${asset}) from ${url}"
curl --retry 3 --retry-delay 2 --retry-all-errors -fsSL -o "${tmp}/${asset}" "${url}"
echo "${COSIGN_SHA256}  ${tmp}/${asset}" | sha256sum -c -
mkdir -p "${bin_dir}"
install -m 0755 "${tmp}/${asset}" "${bin_dir}/cosign"
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "${bin_dir}" >> "${GITHUB_PATH}"
fi
"${bin_dir}/cosign" version
echo "cosign installed: ${bin_dir}/cosign sha256=${COSIGN_SHA256}"
