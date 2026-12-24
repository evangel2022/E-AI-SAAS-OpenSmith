#!/usr/bin/env bash
# OpenSmith — HTTPS edge operations helper (production; bash on the Docker host).
#
# Run from anywhere:  bash deploy/https/ops.sh <command>
#
# Commands:
#   validate   render the production Compose overlay + `caddy validate` the
#              Caddyfile with the env resolved from the repo root .env
#   ps         show stack status
#   status     stack status + public edge health (https://<OPENSMITH_SITE_ADDRESS>/_edge/healthz)
#   logs       follow Caddy logs (ACME issuance/renewal, TLS errors)
#   reload     apply a changed Caddyfile WITHOUT recreating the container
#              (env/.env changes still need `recreate`)
#   recreate   force-recreate Caddy (picks up .env changes, e.g. ACME CA switch)
#   backup     archive Caddy /data + /config volumes to backups/caddy/ (mode 600;
#              contains ACME account key + certificate private keys — secret!)
#   verify     run the public real-domain verification script (needs admin creds
#              in OPENSMITH_ADMIN_EMAIL / OPENSMITH_ADMIN_PASSWORD or flags)
#
# This helper never prints private keys or .env secrets, never publishes the
# Caddy admin API, and never purchases/changes DNS or certificates itself —
# ACME issuance/renewal is done in-process by Caddy.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
COMPOSE=(docker compose -f docker-compose.yml -f deploy/https/docker-compose.https.yml)
PY="${OPENSMITH_PYTHON:-python3}"

env_get() {
  # read KEY from environment or the root .env without executing it; last match wins
  local key="$1" val="${!1:-}"
  if [ -z "$val" ] && [ -f .env ]; then
    val="$(grep -E "^[[:space:]]*${key}=" .env | tail -n 1 | cut -d= -f2- || true)"
    val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
  fi
  printf '%s' "$val"
}

cmd="${1:-}"; shift || true
case "$cmd" in
  validate)
    echo "[ops] docker compose config --quiet"
    "${COMPOSE[@]}" config --quiet
    echo "[ops] caddy validate (Caddyfile with .env-resolved domain/ACME settings)"
    "${COMPOSE[@]}" run --rm --no-deps --entrypoint caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
    ;;
  ps)
    "${COMPOSE[@]}" ps
    ;;
  status)
    "${COMPOSE[@]}" ps
    domain="$(env_get OPENSMITH_SITE_ADDRESS)"; domain="${domain%%,*}"
    [ -n "$domain" ] || { echo "OPENSMITH_SITE_ADDRESS is not set in the environment or .env" >&2; exit 2; }
    echo "[ops] edge health: https://${domain}/_edge/healthz (system trust; no -k)"
    curl -fsS --max-time 15 "https://${domain}/_edge/healthz" && echo
    ;;
  logs)
    "${COMPOSE[@]}" logs -f --tail 200 caddy
    ;;
  reload)
    echo "[ops] caddy reload (config only; env/.env changes need: ops.sh recreate)"
    "${COMPOSE[@]}" exec -T caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
    ;;
  recreate)
    echo "[ops] force-recreate caddy (re-reads .env + bind-mounted Caddyfile)"
    "${COMPOSE[@]}" up -d --force-recreate caddy
    ;;
  backup)
    umask 077
    mkdir -p backups/caddy
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    data_vol="$(env_get OPENSMITH_CADDY_DATA_VOLUME)"; data_vol="${data_vol:-opensmith_caddy_data}"
    cfg_vol="$(env_get OPENSMITH_CADDY_CONFIG_VOLUME)"; cfg_vol="${cfg_vol:-opensmith_caddy_config}"
    out="backups/caddy/caddy-volumes-${stamp}.tgz"
    # Alpine is used only as a tar helper; the volumes are mounted read-only.
    docker run --rm -v "${data_vol}:/data:ro" -v "${cfg_vol}:/config:ro" -v "${ROOT}/backups/caddy:/backup" \
      alpine:3.20 sh -c "tar czf /backup/caddy-volumes-${stamp}.tgz -C / data config"
    chmod 600 "$out" 2>/dev/null || true
    echo "[ops] wrote $out (SECRET: ACME account key + certificate private keys; store encrypted/offline)"
    echo "[ops] restore (while Caddy is stopped): docker run --rm -v ${data_vol}:/data -v ${cfg_vol}:/config -v \"${ROOT}/backups/caddy:/backup:ro\" alpine:3.20 sh -c 'tar xzf /backup/$(basename "$out") -C /'"
    ;;
  verify)
    domain="$(env_get OPENSMITH_SITE_ADDRESS)"; domain="${domain%%,*}"
    [ -n "$domain" ] || { echo "OPENSMITH_SITE_ADDRESS is not set in the environment or .env" >&2; exit 2; }
    [ -n "${OPENSMITH_ADMIN_EMAIL:-}" ] && [ -n "${OPENSMITH_ADMIN_PASSWORD:-}" ] || {
      echo "Set OPENSMITH_ADMIN_EMAIL and OPENSMITH_ADMIN_PASSWORD (admin credentials) before: ops.sh verify" >&2; exit 2; }
    "$PY" tests/public-release/https/verify_https.py --mode public \
      --base-url "https://${domain}" --http-url "http://${domain}" \
      --admin-email "$OPENSMITH_ADMIN_EMAIL" --admin-password "$OPENSMITH_ADMIN_PASSWORD" \
      --expect-version 0.1.1 "$@"
    ;;
  ""|-h|--help|help)
    sed -n '2,30p' "$0"
    ;;
  *)
    echo "unknown command: $cmd (try: help)" >&2; exit 2;;
esac
