#!/usr/bin/env bash
# Generate local secrets (if needed), build and start the OpenSmith stack.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker CLI was not found. Install Docker Engine/Desktop with Compose v2." >&2
  exit 1
fi

if [ ! -f .env ]; then
  if [ ! -f .env.example ]; then
    echo ".env.example is missing." >&2
    exit 1
  fi
  SECRET="$(openssl rand -hex 32 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(32))')"
  DB_PASSWORD="$(openssl rand -hex 24 2>/dev/null || python3 -c 'import secrets; print(secrets.token_hex(24))')"
  sed \
    -e "s|^OPENSMITH_SECRET_KEY=.*|OPENSMITH_SECRET_KEY=${SECRET}|" \
    -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${DB_PASSWORD}|" \
    .env.example > .env
  echo "Created .env with freshly generated secrets."
fi

# Shell environment overrides the .env port (Compose interpolation precedence),
# so the printed URL must honour OPENSMITH_WEB_PORT too.
WEB_PORT="${OPENSMITH_WEB_PORT:-$(grep -E '^OPENSMITH_WEB_PORT=' .env | cut -d= -f2- || true)}"
WEB_PORT="${WEB_PORT:-8080}"

echo "Starting OpenSmith..."
docker compose up -d --build

echo "Waiting for the Web and Worker health checks..."
for _ in $(seq 1 80); do
  WEB_HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(docker compose ps -q web 2>/dev/null)" 2>/dev/null || true)"
  WORKER_HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(docker compose ps -q worker 2>/dev/null)" 2>/dev/null || true)"
  if [ "$WEB_HEALTH" = "healthy" ] && [ "$WORKER_HEALTH" = "healthy" ]; then
    break
  fi
  sleep 3
done

echo
echo "OpenSmith Web:  http://localhost:${WEB_PORT}"
echo "First run: open the Web URL and create the administrator account."
echo "Logs: docker compose logs -f api worker web postgres"

