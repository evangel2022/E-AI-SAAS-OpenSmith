#!/usr/bin/env bash
# Trivy vulnerability + CycloneDX SBOM scans for the release images and their
# base images. Assumes the images already exist locally (built/pulled by CI):
#   opensmith-api:0.1.1, opensmith-web:0.1.1,
#   postgres:16-alpine, nginx:1.27-alpine, python:3.12-slim, node:22-alpine
#
# Outputs:
#   artifacts/v0.1.1/supply-chain/trivy/<name>.vuln.json (+ .stderr.txt)
#   .tmp/sbom-raw/container-{api,web,postgres,nginx,python-base,node-base}.cdx.json
#   artifacts/v0.1.1/supply-chain/images/*.tar (+ sha256sums.txt)
#
# The tar archives bind scans to the exact image content; scans are run with
# `trivy image --input <tar>` so no Docker socket is exposed to Trivy.
# DB update is done by Trivy itself (default ghcr.io/aquasecurity/trivy-db:2).
# If that is slow, set TRIVY_DB_REPOSITORY=public.ecr.aws/aquasecurity/trivy-db:2.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
TRIVY_IMAGE="${TRIVY_IMAGE:-aquasec/trivy:0.77.0}"
RAW="${SBOM_RAW:-.tmp/sbom-raw}"
OUT="${TRIVY_OUT:-artifacts/v0.1.1/supply-chain/trivy}"
IMGDIR=".tmp/trivy-images"
CACHE=".tmp/trivy-cache"
ARCH="artifacts/v0.1.1/supply-chain/images"
mkdir -p "$RAW" "$OUT" "$IMGDIR" "$CACHE" "$ARCH"

DB_ARGS=()
if [ -n "${TRIVY_DB_REPOSITORY:-}" ]; then
  DB_ARGS=(--db-repository "$TRIVY_DB_REPOSITORY")
fi

# image tag -> tar basename | sbom raw basename | keep tar in artifacts?
IMAGES=(
  "opensmith-api:0.1.1|opensmith-api-0.1.1|container-api|yes"
  "opensmith-web:0.1.1|opensmith-web-0.1.1|container-web|yes"
  "postgres:16-alpine|postgres-16-alpine|container-postgres|no"
  "nginx:1.27-alpine|nginx-1.27-alpine|container-nginx|no"
  "python:3.12-slim|python-3.12-slim|container-python-base|no"
  "node:22-alpine|node-22-alpine|container-node-base|no"
)

for row in "${IMAGES[@]}"; do
  IFS='|' read -r img name cdx keep <<< "$row"
  echo "== $img"
  docker image inspect "$img" >/dev/null
  tar="$IMGDIR/$name.tar"
  docker save -o "$tar" "$img"
  tar_sha="$(sha256sum "$tar" | awk '{print $1}')"
  echo "   saved $tar sha256=$tar_sha"
  if [ "$keep" = "yes" ]; then
    cp "$tar" "$ARCH/$name.tar"
  fi
  echo "$tar_sha  $name.tar" >> "$OUT/sha256sums.txt"
  docker run --rm \
    -v "$ROOT/$IMGDIR:/images:ro" -v "$ROOT/$CACHE:/cache" \
    "$TRIVY_IMAGE" image --cache-dir /cache --input "/images/$name.tar" \
    --scanners vuln --format json --output /dev/stdout --no-progress \
    --skip-java-db-update --timeout 20m "${DB_ARGS[@]}" \
    > "$OUT/$name.vuln.json" 2> "$OUT/$name.vuln.stderr.txt"
  docker run --rm \
    -v "$ROOT/$IMGDIR:/images:ro" -v "$ROOT/$CACHE:/cache" \
    "$TRIVY_IMAGE" image --cache-dir /cache --input "/images/$name.tar" \
    --scanners vuln,license --format cyclonedx --output /dev/stdout --no-progress \
    --skip-java-db-update --timeout 20m "${DB_ARGS[@]}" \
    > "$RAW/$cdx.cdx.json" 2> "$OUT/$cdx.sbom.stderr.txt"
  echo "   vuln=$(wc -c < "$OUT/$name.vuln.json") bytes sbom=$(wc -c < "$RAW/$cdx.cdx.json") bytes"
done

echo "Trivy scans written to $OUT and $RAW"
