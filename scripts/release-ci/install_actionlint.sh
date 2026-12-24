#!/usr/bin/env bash
# Install pinned rhysd/actionlint v1.7.12 (linux-amd64) for workflow linting.
# Binary verified against the official v1.7.12 checksums.
set -euo pipefail

ACTIONLINT_VERSION="${ACTIONLINT_VERSION:-1.7.12}"
ACTIONLINT_SHA256="${ACTIONLINT_SHA256:-8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8}"
asset="actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz"
url="https://github.com/rhysd/actionlint/releases/download/v${ACTIONLINT_VERSION}/${asset}"
bin_dir="${CI_TOOLS_DIR:-$HOME/.local/bin}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "Installing actionlint v${ACTIONLINT_VERSION} (${asset}) from ${url}"
curl --retry 3 --retry-delay 2 --retry-all-errors -fsSL -o "${tmp}/${asset}" "${url}"
echo "${ACTIONLINT_SHA256}  ${tmp}/${asset}" | sha256sum -c -
tar -xzf "${tmp}/${asset}" -C "${tmp}" actionlint
mkdir -p "${bin_dir}"
install -m 0755 "${tmp}/actionlint" "${bin_dir}/actionlint"
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "${bin_dir}" >> "${GITHUB_PATH}"
fi
"${bin_dir}/actionlint" -version
echo "actionlint installed: ${bin_dir}/actionlint sha256(tarball)=${ACTIONLINT_SHA256}"
