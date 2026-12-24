#!/usr/bin/env bash
# Install pinned aquasecurity/trivy v0.77.0 (Linux 64-bit) for the CI Trivy
# vulnerability gate and SBOM generation.  Same Trivy version that produced the
# signed frozen SBOMs.  Binary verified against the official v0.77.0 checksums.
# CI expects network access for a FRESH vulnerability DB (do not pass
# --skip-db-update in CI); local/offline evidence runs may set SKIP_DB_UPDATE=1
# in the scan scripts.
set -euo pipefail

TRIVY_VERSION="${TRIVY_VERSION:-0.77.0}"
TRIVY_SHA256="${TRIVY_SHA256:-c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6}"
asset="trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz"
url="https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/${asset}"
bin_dir="${CI_TOOLS_DIR:-$HOME/.local/bin}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Installing trivy v${TRIVY_VERSION} (${asset}) from ${url}"
curl --retry 3 --retry-delay 2 --retry-all-errors -fsSL -o "${tmp}/${asset}" "${url}"
echo "${TRIVY_SHA256}  ${tmp}/${asset}" | sha256sum -c -
tar -xzf "${tmp}/${asset}" -C "${tmp}" trivy
mkdir -p "${bin_dir}"
install -m 0755 "${tmp}/trivy" "${bin_dir}/trivy"
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "${bin_dir}" >> "${GITHUB_PATH}"
fi
"${bin_dir}/trivy" --version
echo "trivy installed: ${bin_dir}/trivy sha256(tarball)=${TRIVY_SHA256}"
