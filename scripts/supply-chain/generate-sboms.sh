#!/usr/bin/env bash
# Generate RAW CycloneDX SBOMs for Python/Node dependency sets into
# .tmp/sbom-raw/ (container SBOMs are produced by scan-images.sh; final
# normalization/validation by finalize_sbom.py).
#
# Requires: python3.12+ with cyclonedx-bom[validation] (cyclonedx-py), venv,
# npm (Node 20+), and already-installed node_modules (`npm ci` in frontend and
# sdks/typescript). No network is needed if pip/npm caches are warm; pip install
# and npm sbom otherwise resolve from the lockfiles.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
RAW="${SBOM_RAW:-.tmp/sbom-raw}"
PY="${PYTHON:-python3}"
mkdir -p "$RAW"
"$PY" -m cyclonedx_py --version >/dev/null

echo "== clean Python venvs (runtime + dev/test) =="
for kind in runtime dev; do
  V=".tmp/sc-backend-$kind"
  rm -rf "$V"
  "$PY" -m venv "$V"
  if [ "$kind" = "runtime" ]; then
    "$V/bin/python" -m pip install --quiet --disable-pip-version-check -r backend/requirements.txt
  else
    "$V/bin/python" -m pip install --quiet --disable-pip-version-check -r backend/requirements-dev.txt
  fi
done

rm -rf .tmp/sc-sdk-src
cp -R sdks/python .tmp/sc-sdk-src
for kind in runtime dev; do
  V=".tmp/sc-sdk-$kind"
  rm -rf "$V"
  "$PY" -m venv "$V"
  if [ "$kind" = "runtime" ]; then
    "$V/bin/python" -m pip install --quiet --disable-pip-version-check .tmp/sc-sdk-src
  else
    "$V/bin/python" -m pip install --quiet --disable-pip-version-check ".tmp/sc-sdk-src[dev]"
  fi
done

echo "== cyclonedx-py environment SBOMs =="
"$PY" -m cyclonedx_py environment .tmp/sc-backend-runtime/bin/python --of JSON -o "$RAW/backend.cdx.json" --validate
"$PY" -m cyclonedx_py environment .tmp/sc-backend-dev/bin/python --of JSON -o "$RAW/backend-dev.cdx.json" --validate
"$PY" -m cyclonedx_py environment .tmp/sc-sdk-runtime/bin/python --pyproject .tmp/sc-sdk-src/pyproject.toml --of JSON -o "$RAW/python-sdk.cdx.json" --validate
"$PY" -m cyclonedx_py environment .tmp/sc-sdk-dev/bin/python --pyproject .tmp/sc-sdk-src/pyproject.toml --of JSON -o "$RAW/python-sdk-dev.cdx.json" --validate

echo "== npm sbom (full installed trees; runtime subsets derived by finalizer) =="
( cd frontend && npm sbom --sbom-format cyclonedx --sbom-type application ) > "$RAW/frontend.cdx.json"
( cd sdks/typescript && npm sbom --sbom-format cyclonedx --sbom-type library ) > "$RAW/typescript-sdk.cdx.json"
[ -s "$RAW/frontend.cdx.json" ] && [ -s "$RAW/typescript-sdk.cdx.json" ]

echo "raw dependency SBOMs written to $RAW"
