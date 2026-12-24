#!/usr/bin/env bash
# Record dependency-vulnerability audit evidence for the shipped and dev/test
# dependency sets. Findings are NOT hidden: raw outputs are written under
# artifacts/v0.1.1/supply-chain/{pip-audit,npm-audit}/ and the policy decision
# is made by scripts/supply-chain/audit-gate.py.
#
# Requires on PATH: python (3.12), pip-audit, npm; Node >= 20; network access
# to PyPI / OSV (via pip-audit) and registry.npmjs.org (npm audit).
# npm audit's advisory endpoint is NOT implemented by registry.npmmirror.com,
# so we pass --registry=https://registry.npmjs.org explicitly.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
OUT="${AUDIT_OUT:-artifacts/v0.1.1/supply-chain}"
PY="${PYTHON:-python3}"
NPX_REG="${NPM_AUDIT_REGISTRY:-https://registry.npmjs.org}"
mkdir -p "$OUT/pip-audit" "$OUT/npm-audit" .tmp

echo "== pip-audit backend runtime"
"$PY" -m pip_audit -r backend/requirements.txt --strict --progress-spinner off --format json -o "$OUT/pip-audit/backend-runtime.json" 2> "$OUT/pip-audit/backend-runtime.stderr.txt" || true
echo "== pip-audit backend dev/test"
"$PY" -m pip_audit -r backend/requirements-dev.txt --strict --progress-spinner off --format json -o "$OUT/pip-audit/backend-dev.json" 2> "$OUT/pip-audit/backend-dev.stderr.txt" || true

# Python SDK: audit the installed closure in isolated venvs; the local
# opensmith-sdk package is not on PyPI, so exclude it and audit its pinned
# dependency closure (pip freeze output) instead.
SRC=".tmp/sc-audit-sdk-src"
rm -rf "$SRC"
cp -R sdks/python "$SRC"
for kind in runtime dev; do
  VENV=".tmp/sc-audit-sdk-$kind"
  rm -rf "$VENV"
  "$PY" -m venv "$VENV"
  if [ "$kind" = "runtime" ]; then
    "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check "$SRC"
  else
    "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check "$SRC[dev]"
  fi
  "$VENV/bin/python" -m pip freeze | grep -v '^opensmith-sdk' > ".tmp/python-sdk-$kind-req.txt"
  cp ".tmp/python-sdk-$kind-req.txt" "$OUT/pip-audit/python-sdk-$kind.freeze.txt"
  "$PY" -m pip_audit -r ".tmp/python-sdk-$kind-req.txt" --strict --progress-spinner off --format json -o "$OUT/pip-audit/python-sdk-$kind.json" 2> "$OUT/pip-audit/python-sdk-$kind.stderr.txt" || true
done

# npm: full audit + production-only audit for the two projects that ship
# dependencies. examples/typescript and tests/e2e are dev/tooling only.
for d in frontend sdks/typescript examples/typescript tests/e2e; do
  name="${d//\//-}"
  ( cd "$d" && npm audit --json --registry="$NPX_REG" > "$ROOT/$OUT/npm-audit/$name.json" 2> "$ROOT/$OUT/npm-audit/$name.stderr.txt" ) || true
  case "$d" in
    frontend|sdks/typescript)
      ( cd "$d" && npm audit --json --omit=dev --registry="$NPX_REG" > "$ROOT/$OUT/npm-audit/$name-prod.json" 2> "$ROOT/$OUT/npm-audit/$name-prod.stderr.txt" ) || true
      ;;
  esac
done

echo "raw audit outputs written to $OUT"
