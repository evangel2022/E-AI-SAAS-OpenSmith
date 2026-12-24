# OpenSmith v0.1.1 — Deployment and Operations Guide

This is the operational runbook for a self-hosted OpenSmith v0.1.1 stack. It is
grounded in `docker-compose.yml`, `.env.example`, `scripts/*`, and the backend
implementation. The HTTP contract is in [API.md](API.md); the design is in
[ARCHITECTURE.md](ARCHITECTURE.md); security guidance is in
[SECURITY.md](../SECURITY.md).

**Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
pilot / private evaluation. Public-release GO is **NO_GO**: independent
third-party penetration testing, public CA/domain HTTPS, remote GitHub Actions
execution, and legal/trademark approval are not complete. Public verification
materials and the release status/limitations summary are in
[release/v0.1.1/README.md](../release/v0.1.1/README.md); raw internal
audit/test evidence is not part of the public repository.

The supported deployment is **one Docker Compose stack on one host**:
PostgreSQL 16, a FastAPI API, a Worker, and an nginx/React Web console. No
external model, LLM API key, Redis, Kafka, ClickHouse or cloud service is
required.

## 1. Supported environment and requirements

| Requirement | Notes |
|---|---|
| Docker Engine or Docker Desktop with **Compose v2** | Verify with `docker compose version`. The scripts call `docker compose`; `docker-compose` v1 is not supported. |
| bash + `openssl` or `python3` | For `scripts/quickstart.sh`, `scripts/backup.sh` and `scripts/restore.sh` on macOS/Linux. The quickstart falls back from `openssl` to `python3`. |
| PowerShell 7+ (`pwsh`) | For `scripts/quickstart.ps1`, `scripts/backup.ps1` and `scripts/restore.ps1`. Windows PowerShell 5.1 is not sufficient for the secret generator (`Convert.ToHexString`). If PowerShell 7 is unavailable, use the manual steps in §4.2 or run the bash scripts under WSL/Git Bash. |
| Free host ports | Defaults: `8080` (Web), `8000` (API, loopback), `5432` (PostgreSQL, loopback). All are overridable in `.env`; see §2. |
| A modern browser | For the Web console. |
| Outbound network during build | Only to pull base images and install dependencies; the running stack needs no outbound network. |

**What was actually tested** — the environment, image versions, commands and
results of the v0.1.1 acceptance run are summarized in this guide and
[release/v0.1.1/README.md](../release/v0.1.1/README.md); raw internal acceptance
reports and evidence are not published. This guide does not invent a support
matrix beyond those observations. In particular,
Kubernetes/Helm manifests, multi-host deployments, multiple API/Worker
replicas, managed PostgreSQL services and high availability are **not**
provided or validated in v0.1.1.

**One stack per host.** The Compose file fixes the project name (`opensmith`),
the named volume (`opensmith_pgdata`) and the network (`opensmith_net`), and
the default ports. A second checkout or test stack on the same host will
collide on those names/ports and, worse, could attach to the same database
volume. Use a separate host or VM (or deliberately edit Compose names/ports)
for a disposable test stack or a restore rehearsal.

## 2. Services, ports, volumes and startup order

| Service | Image | Role | Host binding (default) | Health check |
|---|---|---|---|---|
| `web` | `opensmith-web:0.1.1-public` (built from `./frontend`) | nginx: serves the SPA, reverse-proxies `/api/` to `api:8000`, adds security headers, 5 MiB request cap | `${OPENSMITH_WEB_BIND:-0.0.0.0}:${OPENSMITH_WEB_PORT:-8080}` → container `:80` | `wget -q -O /dev/null http://127.0.0.1/` every 15 s; start period 10 s |
| `api` | `opensmith-api:0.1.1-public` (built from `./backend`) | FastAPI: auth/CSRF, projects/keys, ingestion acceptance, queries, analytics, export/delete, OTLP receiver; runs migrations on start | `127.0.0.1:${OPENSMITH_API_PORT:-8000}` → `:8000` | `urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health')` every 10 s; start period 20 s |
| `worker` | `opensmith-api:0.1.1-public` (same image; entrypoint `python -m app.worker`) | Durable queue consumer: materializes runs/traces/threads, recomputes traces, timeouts, retention, heartbeat | none (internal only) | `python -m app.worker --check` every 10 s; start period 15 s; `stop_grace_period: 25s` |
| `postgres` | `opensmith-postgres:0.1.1-public` (built from `./deploy`, `postgres/Dockerfile`) | System of record + durable ingestion queue | `127.0.0.1:${OPENSMITH_POSTGRES_PORT:-5432}` → `:5432` | `pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"` every 5 s |

- **Startup order:** `postgres` healthy → `api` starts and migrates → `api`
  healthy → `worker` and `web` start. All services use `restart: unless-stopped`.
- **Web is the public entry point.** It carries the SPA, `/api/` and OTLP/HTTP.
  The API and PostgreSQL are bound to loopback only. Do not publish port 8000
  or 5432 directly.
- **Volume:** `opensmith_pgdata` (`name: opensmith_pgdata`), mounted at
  `/var/lib/postgresql/data` in the `postgres` container. The network is
  `opensmith_net` (bridge). There is no object store and no other persistent
  data volume; uploaded attachments are not stored (see README limitations).
- Find the physical volume location with `docker volume inspect opensmith_pgdata`.
  On Docker Desktop it lives inside the Docker VM's disk, not as a plain folder
  in your project. Do not copy files out of a live PostgreSQL data directory;
  use the backup scripts (§8).

Operations on data (backup/restore) must go through PostgreSQL tooling, not by
copying `.env` files or volumes. `docker compose down` stops containers but
**keeps** the volume; `docker compose down -v` **deletes the database volume**
and all data. Never run `down -v` unless you intend to erase the instance.

## 3. Configuration

`.env` in the repository root is read automatically by Docker Compose; copy
`.env.example` to `.env` and edit it. `.env` is git-ignored — never commit it.
Render the effective configuration with `docker compose config` (it prints
secrets; do not paste the output into issues or logs).

Three classes of settings exist:

1. **Compose/host settings** consumed by `docker-compose.yml` (ports, PostgreSQL
   credentials, image build inputs).
2. **Backend settings** passed into both `api` and `worker` by the
   `x-backend-env` anchor.
3. **Tooling-only variables** (`OPENSMITH_TEST_DATABASE_URL`, `VITE_API_PROXY_TARGET`,
   `OPENSMITH_WEB_URL`, `OPENSMITH_API_URL`, `OPENSMITH_BASE_URL`,
   `OPENSMITH_API_KEY`) that are read by tests, dev tooling or SDKs, not by the
   Compose services.

### 3.1 Host and port settings

| Variable | Default | Purpose / notes |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | `opensmith` | Compose project name. The file also sets top-level `name: opensmith`; `COMPOSE_PROJECT_NAME` overrides it. Fixed volume/network names remain `opensmith_pgdata` / `opensmith_net`. |
| `OPENSMITH_WEB_BIND` | `0.0.0.0` | Host bind address for the Web port. Set to `127.0.0.1` when a local TLS reverse proxy is in front, or firewall the port. |
| `OPENSMITH_WEB_PORT` | `8080` | Public Web origin port (SPA, `/api`, OTLP proxy). The acceptance environment uses `18080`; change this and use the new URL consistently. |
| `OPENSMITH_API_PORT` | `8000` | Host loopback port for direct API access. SDKs/OTLP should normally use the Web origin. |
| `OPENSMITH_POSTGRES_PORT` | `5432` | Host loopback port for PostgreSQL, for operations/backup tooling only. |

Changing host ports requires `docker compose up -d` to recreate the affected
containers. Data is unaffected.

### 3.2 PostgreSQL settings

| Variable | Default | Purpose / notes |
|---|---|---|
| `POSTGRES_USER` | `opensmith` | Database role used by PostgreSQL, the API/Worker and the backup/restore scripts (the scripts read `$POSTGRES_USER` inside the container). Changing it after the volume is initialized does not rename the existing role. |
| `POSTGRES_PASSWORD` | **required**, no default | Password for `POSTGRES_USER`. Compose requires it (`:?`); `.env.example` contains a placeholder. Use a **URL-safe** random value (hex is ideal) because it is interpolated unescaped into `OPENSMITH_DATABASE_URL`. Generate with `openssl rand -hex 24`. It is only applied when the PostgreSQL volume is first initialized — see §15. |
| `POSTGRES_DB` | `opensmith` | Database name. Used by the API/Worker and backup/restore scripts. |

> **Password changes on an existing volume.** The official `postgres` image
> runs `POSTGRES_PASSWORD` only during first-time database initialization.
> Editing `POSTGRES_PASSWORD` in `.env` later does **not** change the role's
> password; the API/Worker will then fail to authenticate. Either keep the
> original value, change the role password inside PostgreSQL and update `.env`
> at the same time, or restore/recreate the volume (destructive). Take a backup
> first. Full steps are in §15.

### 3.3 Application and security settings

| Variable | Default | Purpose / notes |
|---|---|---|
| `OPENSMITH_ENV` | `production` | Runtime environment label passed to API and Worker. Keep `production` for a real self-hosted stack. |
| `OPENSMITH_SECRET_KEY` | **required**, no default | At least 32 random characters (`.env.example` placeholder; quickstart generates 64 hex chars). Keys the HMAC-SHA256 hash of session tokens stored in `user_sessions`. Compose requires it (`:?`); the development default is rejected when `OPENSMITH_ENV=production`. Keep it secret and stable: **changing it invalidates existing login sessions**; users must log in again. Store a copy outside the repository so a disaster recovery does not lose it. |
| `OPENSMITH_COOKIE_SECURE` | `false` | Set to `true` whenever the browser reaches OpenSmith over HTTPS (recommended for any non-local deployment). With `true` over plain HTTP, the browser will not send the session cookie and login cannot stick. |
| `OPENSMITH_DATABASE_URL` | derived by Compose | Not read from `.env` in the Compose stack: `x-backend-env` builds `postgresql+psycopg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@postgres:5432/<POSTGRES_DB>`. Set it manually only when running the backend outside Compose. |

`OPENSMITH_ENV=production` is the default; the quickstart and manual paths do
not require changing it. See [SECURITY.md](../SECURITY.md) for secret handling.

### 3.4 Ingestion, Worker, limits and retention tuning

All values below are passed to **both** `api` and `worker` by Compose; change
them in `.env` and run `docker compose up -d` to apply.

| Variable | Default | Purpose / notes |
|---|---|---|
| `OPENSMITH_WORKER_CONCURRENCY` | `8` | Number of jobs the single Worker process may process concurrently. Raising it increases DB/CPU pressure; no benchmark is claimed. |
| `OPENSMITH_WORKER_POLL_INTERVAL` | `0.5` | Idle poll interval in seconds. Lower means faster pickup, more DB polling. |
| `OPENSMITH_JOB_LEASE_SECONDS` | `60` | Lease duration for a claimed (`processing`) job. Jobs stuck beyond this after a crash become reclaimable. Keep it comfortably above normal job processing time. |
| `OPENSMITH_JOB_MAX_ATTEMPTS` | `8` | Attempts before a retryable failure becomes `dead_letter`. |
| `OPENSMITH_RUN_TIMEOUT_SECONDS` | `86400` | Runs still non-terminal after this long (24 h) are marked `interrupted` by Worker maintenance with a `run_timeout` error. Do not set it shorter than your longest legitimate run. |
| `OPENSMITH_RETENTION_SCAN_SECONDS` | `300` | How often the Worker runs retention/timeout maintenance. |
| `OPENSMITH_JOB_RETENTION_HOURS` | `24` | Age after which **succeeded** jobs and all `ingestion_batches` replay records are pruned. This is also the effective window for batch/event replay deduplication. Dead letters have their own retention (see below). |
| `OPENSMITH_MAX_PAYLOAD_BYTES` | `262144` | Per-run sanitized payload cap (inputs, outputs, error, metadata, events, tags, tokens). Larger events are rejected (`payload_too_large` / OTLP partial success). |
| `OPENSMITH_MAX_BATCH_BYTES` | `1048576` | Request body limit for `POST /api/v1/runs/batch` (1 MiB). |
| `OPENSMITH_MAX_BATCH_EVENTS` | `500` | Maximum events per batch. More fails `too_many_events`. |
| `OPENSMITH_MAX_STRING_CHARS` | `65536` | Long strings are truncated with a visible `[truncated: N characters omitted]` marker. |
| `OPENSMITH_OTLP_MAX_BODY_BYTES` | `4194304` | OTLP request body limit (4 MiB). Nginx's fixed 5 MiB cap sits above this. |
| `OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS` | `30` | A Worker heartbeat older than this is considered stale by `/ready` and the worker health check. |
| `OPENSMITH_TRUST_PROXY_HEADERS` | `true` | Trust `X-Real-IP` / first `X-Forwarded-For` for login throttling + audit IP attribution. Safe behind the shipped nginx (which overwrites them); set `false` if the API is directly reachable without a header-sanitizing proxy, otherwise clients can spoof their IP. |
| `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` | `6000` | Shared per-API-key request limit per minute for single/batch/update/end run ingestion (including API-key feedback). |
| `OPENSMITH_RATE_LIMIT_OTLP_PER_MINUTE` | `1200` | Shared per-API-key OTLP/HTTP request limit per minute (separate from ingest). |
| `OPENSMITH_RATE_LIMIT_FEEDBACK_PER_MINUTE` | `600` | Shared per-identity feedback request limit per minute. |
| `OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` | `1200` | Per-Web-user request limit per minute for dashboard/traces/threads/feedback-list/audit reads. |
| `OPENSMITH_RATE_LIMIT_EXPORT_PER_MINUTE` | `60` | Per-Web-user NDJSON export request limit per minute. |
| `OPENSMITH_THREADPOOL_TOKENS` | `200` | AnyIO worker-thread tokens used by FastAPI sync dependencies/threadpool work. The default 200 supports the tested 100-concurrent-client SDK burst; with the old 40-token default, concurrent ingestion could deadlock between DB-pool waiters and thread-token waiters. DB concurrency remains bounded by the SQLAlchemy pool (10+20). |
| `OPENSMITH_REDACT_KEYS` | empty | Comma-separated extra key names to redact recursively, in addition to the built-in sensitive-key list. Example: `my_custom_secret,employee_id`. |
| `OPENSMITH_PRICES_PATH` | empty | Optional path **inside the API/Worker container** to a custom reference price table (JSON). Leave unset for the bundled table. Mount the file into both containers and set the same path for both. It must be a valid table (top-level `price_version`, `models[]` with `provider`, `model`, `input_price_per_million`, `output_price_per_million`); an unreadable/malformed file makes cost estimation fail, so affected Worker jobs retry and can dead-letter. Validate it on a test stack first. The table is re-read when its mtime changes. |

Fixed limits that are **not** configurable through `.env` in v0.1.1:

- nginx caps request bodies at **5 MiB** (`client_max_body_size` in the
  frontend nginx config); single-run create/patch bodies are capped at
  **512 KiB**, feedback at **64 KiB** (per-run payload limit still applies).
- `OPENSMITH_REDACT_KEYS` keys are additive; the built-in list cannot be
  disabled.
- There is no separate maintenance worker; the single Worker runs maintenance
  at startup and then every `OPENSMITH_RETENTION_SCAN_SECONDS`.

### 3.5 Backend settings not wired through the shipped Compose file

The backend (`backend/app/config.py`) accepts additional `OPENSMITH_*`
settings with the defaults below. The shipped `docker-compose.yml` does **not**
pass them into the `api`/`worker` containers (its `x-backend-env` anchor lists
only the variables in §3.3–3.4), and they are not in `.env.example`. They are
listed here for completeness and for running the backend directly; if you need
to change one in Compose, add it to a local Compose override file (merged
`environment` mappings) or to the anchor, then recreate the containers. Do not
assume setting them in `.env` alone has any effect.

| Variable | Default | Meaning |
|---|---|---|
| `OPENSMITH_SESSION_TTL_SECONDS` | `604800` (7 days) | Web session lifetime; minimum 60. |
| `OPENSMITH_LOGIN_MAX_ATTEMPTS` | `10` | Failed login attempts allowed per window before `429 login_throttled`. |
| `OPENSMITH_LOGIN_WINDOW_SECONDS` | `300` | Length of the login throttle fixed window, in seconds. Counters live in PostgreSQL `rate_limit_buckets` (shared, restart-surviving); default 10 attempts (`OPENSMITH_LOGIN_MAX_ATTEMPTS`). |
| `OPENSMITH_MAX_RUN_BODY_BYTES` | `524288` (512 KiB) | Request body cap for single-run create/patch endpoints. |
| `OPENSMITH_MAX_FEEDBACK_BODY_BYTES` | `65536` (64 KiB) | Request body cap for feedback endpoints. |
| `OPENSMITH_WORKER_HEARTBEAT_INTERVAL_SECONDS` | `5` | How often the Worker writes its heartbeat row. |
| `OPENSMITH_JOB_BACKOFF_BASE_SECONDS` | `0.5` | Base delay for exponential retry backoff. |
| `OPENSMITH_JOB_BACKOFF_MAX_SECONDS` | `30` | Cap for retry backoff. |
| `OPENSMITH_DEAD_LETTER_RETENTION_HOURS` | `720` (30 days) | Age after which dead-letter job rows are pruned. Independent of `OPENSMITH_JOB_RETENTION_HOURS`. |

The backend defaults `OPENSMITH_ENV=development` when run outside Compose; the
Compose stack sets `production`, which also rejects the built-in development
secret key. `OPENSMITH_DATABASE_URL` accepts `postgres://` or `postgresql://`
and normalizes them to the `postgresql+psycopg://` driver.

### 3.6 Tooling and test variables (not Compose settings)

| Variable | Used by | Notes |
|---|---|---|
| `TEST_DATABASE_URL` | backend `pytest` | PostgreSQL URL for the dedicated **test** database. Note: no `OPENSMITH_` prefix. The test suite drops and recreates the `public` schema of this database and applies migrations; it is configured (by `backend/tests/conftest.py`) to override `OPENSMITH_DATABASE_URL` for the test process. Default if unset: `postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test` (a dedicated test PostgreSQL on port 55432; not part of `docker-compose.yml`). Never point it at your real OpenSmith database. |
| `VITE_API_PROXY_TARGET` | Vite dev server | API target for `npm run dev`; defaults to `http://127.0.0.1:8000` (matching the default Compose API port). Set it to `http://127.0.0.1:18000` when developing against the acceptance stack, or to your overridden `OPENSMITH_API_PORT`. |
| `OPENSMITH_WEB_URL`, `OPENSMITH_API_URL` | Playwright tests in `tests/e2e` | Default to `http://127.0.0.1:18080` and `http://127.0.0.1:18000/api/v1`. Override to test another stack. |
| `OPENSMITH_BASE_URL`, `OPENSMITH_API_KEY` | Python/TypeScript SDKs | Web origin (optionally with `/api/v1`) and a project API key. See README and SDK READMEs. |

The Compose services read no other variables than those documented in §3.1–3.4
(plus the backend defaults in §3.5, which Compose does not pass through). Do
not assume any other variable has an effect.

## 4. Install and first start

### 4.1 One-click quickstart

**Windows (PowerShell 7+):**

```powershell
./scripts/quickstart.ps1
```

- If `.env` does not exist, generates a random 64-hex-character
  `OPENSMITH_SECRET_KEY` and 48-hex-character `POSTGRES_PASSWORD` from
  `.env.example`, writes `.env`, and prints `Created .env with freshly generated
  secrets.` An existing `.env` is reused untouched.
- Runs `docker compose up -d --build`, waits up to 4 minutes for the `web` and
  `worker` containers to report `healthy`, then prints the Web and API URLs. If
  they are not healthy in time it prints a warning instead of failing.
- `-NoBuild` starts existing images (`docker compose up -d`).
- `-Foreground` runs `docker compose up --build` attached to the console (no
  health wait and no URL summary).

**macOS / Linux:**

```bash
./scripts/quickstart.sh
# or, if the executable bit was lost: bash scripts/quickstart.sh
```

- Same `.env` generation via `openssl rand -hex ...`, falling back to
  `python3 -c 'import secrets; ...'`.
- Runs `docker compose up -d --build`, waits up to 240 seconds for `web` and
  `worker` health, then prints the Web URL. It does not fail the script if the
  wait times out — check `docker compose ps` and the logs in that case.
- The script takes no flags; for other behaviour run `docker compose` directly.

Then open **<http://localhost:8080>** (or your `OPENSMITH_WEB_PORT`) and complete
first-run bootstrap in the browser, or use curl as in §4.3.

Both scripts require the Docker CLI and network access for the initial image
build. They do not start a separate database: the Compose `postgres` service is
the database.

### 4.2 Manual start

```bash
cp .env.example .env
# Edit .env and replace the placeholders:
#   POSTGRES_PASSWORD      URL-safe random, e.g. openssl rand -hex 24
#   OPENSMITH_SECRET_KEY   at least 32 random chars, e.g. openssl rand -hex 32
#   OPENSMITH_COOKIE_SECURE=true   if serving over HTTPS
docker compose up -d --build
docker compose ps
```

`docker compose up -d --build` builds `opensmith-api:0.1.1-public`,
`opensmith-web:0.1.1-public` and `opensmith-postgres:0.1.1-public` locally and
starts the four services. First build can
take several minutes. If Docker reports that a required variable is missing,
`POSTGRES_PASSWORD` or `OPENSMITH_SECRET_KEY` is still unset/empty in `.env`.

To start without rebuilding (after the images exist), use
`docker compose up -d`. To follow startup output, use `docker compose logs -f`.

### 4.3 First-run administrator bootstrap

Open <http://localhost:8080>. While no user exists, the SPA redirects every
route to `/bootstrap` and asks for email, display name, password, organization
name. Submitting creates:

- the first user, flagged as instance administrator;
- one organization (you are its `owner`);
- a default workspace.

The **API endpoint** does not log you in: it returns the created user,
organization and workspace and no session cookie. The Web bootstrap page then
calls `POST /api/v1/auth/login` with the same credentials and signs you in
automatically. If you bootstrap through the API directly (below), call
`/auth/login` afterwards. Bootstrap is only available until the first user
exists (`GET /api/v1/meta` reports `bootstrap_required: false` afterwards) and
returns `409 bootstrap_completed` thereafter (`201` on success).

The same operation through the API (useful for automation):

```bash
curl -sS -X POST http://localhost:8080/api/v1/auth/bootstrap \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@example.com","name":"Admin","password":"choose-a-long-password","organization_name":"Acme"}'
```

Password rules: 10–200 characters. Do **not** leave a demo password in place.
There is no email verification or self-service password reset in v0.1.1 (see
§15 for the lockout implications). Further users are created by an instance
administrator through `POST /api/v1/admin/users` (see [API.md](API.md)); role
and membership management is intentionally limited in v0.1.1.

After bootstrap: log in, create a **Project** (required for ingestion), then
create an **API key** for it under **API Keys** and copy the key immediately —
the full key is shown once. For the demo, use the project key in
`OPENSMITH_API_KEY` and point the SDK at the Web origin.

### 4.4 Verify the stack

```bash
docker compose ps
curl -sS http://localhost:8080/api/v1/health
curl -sS http://localhost:8080/api/v1/ready
```

- `docker compose ps` should show `postgres`, `api`, `worker` and `web` as
  `running`/`healthy` (start periods mean health can take 20–40 s).
- `/health` is a liveness probe: the API process is up; it returns the version
  and time.
- `/ready` checks database connectivity, migration head and Worker heartbeat.
  It returns `503` when the database or migration check fails; if those pass
  but the Worker heartbeat is stale/missing it returns **HTTP 200 with
  `status: "degraded"`**. A just-started Worker can make `/ready` report
  `degraded` for a few seconds.

Then run the SDK demo (see README / `examples/`) or ingest a trace through the
API and confirm it appears in **Trace Explorer**. Ingestion is asynchronous:
allow a moment for the Worker to persist and refresh.

## 5. Health endpoints and container health

| Check | Where | Meaning |
|---|---|---|
| `GET /api/v1/health` | API, through Web (`/api/v1/health`) or directly on loopback `:8000` | Liveness only: API process is responding; returns `{"status":"ok","version":"0.1.1","time":…}` and does **not** touch the database. This is what the `api` container health check uses. Public. |
| `GET /api/v1/ready` | API | Readiness: database reachable, `alembic_version` at the migration head, and Worker heartbeat fresh. Returns `503` when the database or migration check fails; returns `200` with `status: "degraded"` when only the Worker heartbeat is stale or missing. Public, no secrets. |
| `python -m app.worker --check` | inside `worker` container | Worker container health check: exits 0 only when the Worker heartbeat is fresh; used by `docker compose ps` and restart policy. |
| `wget -q -O /dev/null http://127.0.0.1/` | inside `web` container | nginx is serving the SPA. |
| `pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"` | inside `postgres` container | PostgreSQL accepts connections. |

Useful commands:

```bash
docker compose ps
docker compose ps --format json          # script-friendly
docker inspect --format '{{.State.Health.Status}}' "$(docker compose ps -q worker)"
docker compose exec worker python -m app.worker --check
docker compose exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/ready', timeout=3).read().decode())"
```

`/ready` response shape (HTTP 200 when `status` is `ok` or `degraded`; 503 with
an `error` object when the database or migration check fails):

```json
{
  "status": "degraded",
  "version": "0.1.1",
  "checks": {
    "database": "ok",
    "migrations": "ok",
    "worker": {"status": "stale", "last_seen_at": "2026-12-24T12:00:00Z"}
  },
  "time": "2026-12-24T12:05:00Z"
}
```

`checks.worker.status` is `ok`, `stale` or `unknown`; `migrations` compares
`alembic_version` with the migration head on disk. A Worker that has just
started, or a Worker that just stopped gracefully and removed its heartbeat row,
shows as `unknown`; one silent for longer than
`OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS` shows as `stale`.

**Interpreting them.** `/health` can be OK while `/ready` is 503 (DB down,
migration mismatch) or `degraded` (Worker dead/stale) and while the Web is
reachable. Docker's `restart: unless-stopped` policy acts on container **exit**,
not on an `unhealthy` health status: an unhealthy-but-running container stays
running and is only reported by `docker compose ps` (and by `/ready` for the
Worker). Investigate logs (§7) rather than assuming "unhealthy" means a crash —
and do not rely on Docker to restart a hung Worker.

If `web` is healthy but shows a "Cannot reach the OpenSmith API" screen, the
API/Worker side is the problem: check `/ready` and `docker compose logs api
worker`.

## 6. Database migrations

- **Automatic on API start.** The API container applies Alembic migrations to
  `head` before serving traffic; `worker` and `web` wait for the API to become
  healthy, so the Worker never runs against an unmigrated schema in the normal
  Compose startup. Do not start `worker` manually before the API has migrated.
- **Check the current revision:**

  ```bash
  docker compose exec api alembic current
  docker compose exec api alembic heads
  docker compose exec api alembic history --verbose
  ```

- **Manual upgrade** (for example after changing the migration or when the API
  did not start):

  ```bash
  docker compose stop worker web
  docker compose exec api alembic upgrade head
  docker compose up -d worker web
  ```

  Use this only when you understand the version you are moving between. Take a
  backup first (§8).
- **Downgrade is not a rollback plan.** `docker compose exec api alembic
  downgrade -1` (or to a specific revision) runs the migration's downgrade path
  and can drop columns/tables and lose data. Migrations are written and tested
  for forward upgrades; the supported way to return to a previous release is to
  restore the pre-upgrade backup with the previous image/code (§11). If you
  must run a downgrade, stop `worker` and `web` first, take a backup, and read
  the migration first.
- **Never edit an applied migration.** Add a new revision instead.
- **v0.1.1 head is `0002_security_hardening`** (revises `0001_initial`). It adds
  only `rate_limit_buckets` and `audit_events` (plus indexes/constraints); no
  existing rows are changed. Fresh installs and in-place `0001 → 0002` upgrades
  (old data retained) are covered by backend tests; do not skip 0001. The
  release image runs the upgrade automatically on API start.
- **Schema/version mismatches after restore.** `pg_restore` restores the schema
  that was in the dump. If that is older than the running API's expected head,
  the API will attempt migrations on its next start; if it is newer than the
  image, the API/Worker may fail. Restore backups into the matching release.

Migrations run with the same `OPENSMITH_DATABASE_URL` as the API; no separate
migration credentials are configured. The `postgres` role used is
`POSTGRES_USER` (database owner and, by default of the official image, a
superuser). For stricter separation you would need to manage roles outside this
Compose file; that is not automated in v0.1.1.

## 7. Logs

```bash
docker compose logs -f api worker web postgres       # follow all
docker compose logs --tail=200 api worker            # recent API + Worker
docker compose logs --since=30m api                   # last 30 minutes
docker compose logs -t worker                         # timestamps
```

- Application logs go to the container's stdout/stderr and are visible only
  through Docker (not to a file inside the repo by default).
- API logs cover requests/errors; Worker logs cover job outcomes/failures,
  maintenance and heartbeat issues. Use the job ID from logs in the SQL queries
  in §10.
- Logs are designed not to include full API keys, session tokens, passwords or
  raw trace payloads. They can still contain identifiers, error messages and
  operational metadata; treat them as sensitive.
- The Compose file does **not** configure log rotation. The default Docker
  `json-file` driver can grow without bound. Configure Docker daemon log
  limits (e.g. `max-size`/`max-file`) or an external log driver for a
  long-running instance. The same applies to the backups directory and exports.

## 8. Backup and restore

### 8.1 What a backup contains

`scripts/backup.ps1` / `scripts/backup.sh` run `pg_dump -Fc` against the
`postgres` service and write either a v0.1.1 encrypted `.osmbackup` envelope
(default) or, only with explicit `-Plaintext` / `--plaintext`, a legacy raw
`.PLAINTEXT.dump`. A backup contains the whole OpenSmith database:
organizations, workspaces, projects, users and password hashes, memberships,
sessions, API-key metadata/hashes, traces, runs, threads, feedback,
queued/finished jobs and batches, plus (v0.1.1) `audit_events` and
`rate_limit_buckets`. A v0.1.1 envelope also carries a JSON manifest: app
version, Alembic revision, per-table row counts and dump SHA-256. It does
**not** contain:

- `.env`, `OPENSMITH_SECRET_KEY` or the backup key (store all separately);
- Docker images or source code (redeploy the same release);
- anything outside PostgreSQL (there is no object store in v0.1.1).

Treat backups as **highly sensitive**: even encrypted, they contain user
emails, password hashes, API-key hashes and trace payloads (redacted/truncated
as configured). v0.1.0 backups were **unencrypted**; v0.1.1 makes encryption
the default and access permissions are not a substitute for encryption.

`pg_dump` takes a consistent snapshot while API and Worker remain running; you
do not need to stop the stack to take a backup. `restore`, by contrast, stops
API and Worker.

### 8.2 Create an encrypted backup (v0.1.1 default)

Requirements: Docker Compose, `pg_dump`/`pg_restore` via the postgres image;
PowerShell 7 + Node.js for `backup.ps1`/`restore.ps1` (the crypto helper is
`scripts/backup-crypto.mjs`); or bash + OpenSSL + Python 3 (stdlib only) for
`backup.sh`/`restore.sh` under Linux/WSL. Both produce the same
`OPENSMITH-BACKUP-ENC-V1` envelope and are interchangeable in either direction
(tested Windows→WSL and WSL→Windows).

1. **Create a key once** (never printed; never put it in the backup, repo or a
   report):

   ```powershell
   ./scripts/generate-backup-key.ps1 -OutFile "$env:USERPROFILE\opensmith-secrets\backup-key"
   ```

   ```bash
   ./scripts/generate-backup-key.sh --out "$HOME/.opensmith-backup-keys/backup-key"   # mode 600; native Linux fs strongly recommended
   ```

   Choose a protected path **outside the repository**. The generator's default
   output is a git-ignored scratch path inside the repository — convenient for a
   throwaway local test, not for production custody. Key generation refuses
   paths inside `backups/`, reserved internal directories, `.git/` or any
   non-ignored Git working-tree path. Store a separate copy in a password
   manager/secret store; **losing the key makes encrypted backups
   unrecoverable**.

2. **Back up** (Windows default: `backups/opensmith-<UTC>.osmbackup`):

   ```powershell
   ./scripts/backup.ps1 -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"
   ./scripts/backup.ps1 -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key" -OutDir D:\opensmith-backups
   ```

   ```bash
   ./scripts/backup.sh --key-file "$HOME/.opensmith-backup-keys/backup-key"
   ./scripts/backup.sh /var/backups/opensmith --key-file "$HOME/.opensmith-backup-keys/backup-key"
   ```

   If `-KeyFile`/`--key-file` is omitted, the key is read from
   `OPENSMITH_BACKUP_KEY_FILE`, else `OPENSMITH_BACKUP_KEY`; the key value is
   never written to the backup or logged. Both scripts:

   1. validate the key file (64 hex-chars / 256-bit) and refuse unsafe output;
   2. `pg_dump -Fc` inside the `postgres` container, copy the dump out;
   3. collect a manifest (app version, migration revision, row counts, dump
      SHA-256) and encrypt dump + manifest with **AES-256-CBC + HMAC-SHA256**
      using PBKDF2-HMAC-SHA256 (600,000 iterations, random salt/IV);
   4. verify the envelope/archive before reporting the output path and size.

   There is no retention/rotation of backup files; manage that yourself and
   keep at least one copy off the host. For local testing only, `-Plaintext` /
   `--plaintext` writes `opensmith-<UTC>.PLAINTEXT.dump` with a loud warning and
   no manifest/encryption.

### 8.3 Restore (destructive)

> **Warning.** Restore **replaces all OpenSmith database data** with the
> contents of the backup. That includes users, sessions, projects, API keys,
> traces, runs and queued jobs created after the backup. Take a fresh backup
> first and test on a disposable stack.

```powershell
# Encrypted (auto-detected; prompts "Type RESTORE to continue"; -Force skips)
./scripts/restore.ps1 -File .\backups\opensmith-20261224T120000Z.osmbackup -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"
# Legacy plaintext requires explicit opt-in
./scripts/restore.ps1 -File .\backups\opensmith-20261224T120000Z.dump -LegacyPlaintext [-Force]
```

```bash
./scripts/restore.sh ./backups/opensmith-20261224T120000Z.osmbackup --key-file "$HOME/.opensmith-backup-keys/backup-key" [--force]
./scripts/restore.sh ./backups/opensmith-20261224T120000Z.dump --legacy-plaintext [--force]
```

What the scripts do:

1. Validate the file and detect encrypted vs plaintext. A plaintext file without
   the explicit legacy flag is refused (exit 2) without touching the DB.
2. For `.osmbackup`: require the key, verify header/HMAC/dump SHA-256 **before**
   stopping API/Worker or touching the database. Wrong key exits **3**;
   tampered/truncated file exits **4**.
3. Read the manifest, then `docker compose stop api worker`; run
   `pg_restore --clean --if-exists --no-owner --single-transaction`; on error
   the single transaction rolls back and the script fails.
4. Restart `api worker`; wait for `/ready`, then compare restored table row
   counts with the manifest. A mismatch or failed `/ready` exits **6**.
5. API migrations run on startup as usual (§6).

Notes and caveats:

- The `postgres` container must be running and healthy (`docker compose up -d
  postgres` first if recovering after volume loss). `web` keeps running and may
  return 502 while the API is stopped; nginx recovers automatically after the
  API restarts (dynamic DNS resolver, 10 s TTL).
- **Same-version restore is the supported path.** Encrypted v0.1.1 backups
  include the 0002 tables and restore cleanly. A legacy **v0.1.0** plaintext
  dump does not contain `audit_events`/`rate_limit_buckets`, and those tables
  have FKs into v0.1.1 tables. The legacy path therefore pre-drops tables that
  exist live but are absent from the backup's TOC (e.g. those two, `CASCADE`)
  before `pg_restore`, then the API migrates `0001_initial →
  0002_security_hardening`. This means **v0.1.1 audit and rate-limit rows are
  not preserved when restoring a v0.1.0 backup** (expected; they did not exist
  then). Same-version encrypted restores have no extra tables to drop and are
  unchanged. Manifest row counts exclude ephemeral `worker_heartbeats` (the
  table is dumped and TOC-checked, but heartbeat rows change on Worker
  restart). A backup from a newer schema than the running image may fail; do
  not restore forward/backward across releases without rehearsal.
- The restore replaces database content, not `.env`. `OPENSMITH_SECRET_KEY` is
  not in the dump: keep the existing value to preserve sessions, or set a new
  random value and expect everyone to log in again. If the only administrator
  password is also lost, see §15.
- Restore is **not** a selective merge: there is no per-project restore. To
  import project trace data without replacing the instance, use a fresh
  instance and re-ingest via SDK/OTLP (or the NDJSON export as a reference;
  bulk import is not provided).
- `--single-transaction` protects against a half-applied restore, but not from
  restoring a valid wrong/older dump. Verify the manifest/version and take a
  pre-restore backup.

### 8.4 Verify and rehearse

After a restore, verify from the outside:

```bash
docker compose ps
curl -sS http://localhost:8080/api/v1/ready
curl -sS http://localhost:8080/api/v1/health
docker compose logs --tail=100 api worker
```

Encrypted restores already compare per-table counts with the manifest and fail
on mismatch. Then in the browser: log in (sessions from the backup may require
a fresh login), confirm projects/API keys are present, open a known trace and
dashboard, check a thread and feedback, and try an export.

**Test-restore procedure** (recommended before relying on backups, and after
upgrades):

1. On a healthy stack, create an encrypted backup and copy the key separately.
2. Record a known trace ID/run count, project list, feedback entry and total
   trace count; optionally ingest one extra test trace after the backup.
3. On a **disposable isolated stack**, restore with `-Force`/`--force`, wait for
   `/ready`; encrypted restore checks the manifest counts automatically.
4. Confirm the post-backup test trace is gone and the known data is back; log
   in and read/export.
5. Also rehearse wrong key, tampered ciphertext and legacy plaintext-refusal on
   the disposable stack. Raw backup/restore test evidence is not published;
   test these failure paths yourself before relying on backups.

**Disposable isolated stack (v0.1.1):** `docker-compose.yml` now honours
`COMPOSE_PROJECT_NAME`, `OPENSMITH_PG_VOLUME`, `OPENSMITH_NETWORK`,
`OPENSMITH_WEB_PORT`, `OPENSMITH_API_PORT` and `OPENSMITH_POSTGRES_PORT` (shell
env overrides `.env`). Example: `COMPOSE_PROJECT_NAME=opensmith-restore-test
OPENSMITH_PG_VOLUME=opensmith_restore_pg OPENSMITH_NETWORK=opensmith_restore_net
OPENSMITH_WEB_PORT=28080 OPENSMITH_API_PORT=28000 OPENSMITH_POSTGRES_PORT=55434`.
Use isolated names/ports so a rehearsal cannot attach to or overwrite the main
`opensmith_pgdata` volume.

### 8.5 Recovery from a lost volume or host

1. Recreate the host/checkout and `.env`. You can keep the same database
   credentials or choose new ones for a fresh volume — the dump does not depend
   on the role password. Keep the same `OPENSMITH_SECRET_KEY` if you want
   existing browser sessions (and the current `.env`) to remain valid; otherwise
   generate a new one and expect to log in again.
2. `docker compose up -d postgres` and wait for it to become healthy. This
   initializes an empty database with `POSTGRES_PASSWORD`.
3. Run `scripts/restore.*` with the backup. Do not run `bootstrap` first —
   the dump already contains the original users, and bootstrap only works when
   no user exists.
4. Start the rest (`docker compose up -d`), verify `/ready` and the UI.

If you have lost `.env` and the database password, there is no recovery
shortcut: the old volume's role password is unknown. Restore into a **new**
volume with a new password from the dump (dump contents are independent of the
role password) and keep the new `.env` safe.

## 9. Export, delete and retention

### 9.1 Export project data (NDJSON)

Members can export a project's trace data from the Web console (project/settings
export control) or directly:

```bash
# Log in with cookies, then download. The export is a GET, so no CSRF header is needed.
curl -sS -c cookies.txt -X POST http://localhost:8080/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@example.com","password":"your-password"}'
curl -sS -b cookies.txt -o opensmith-export.ndjson \
  "http://localhost:8080/api/v1/projects/<project-id>/export"
```

The stream is `application/x-ndjson`, served with `Cache-Control: no-store`: a
first `export_meta` record (format/version, export time, the project record and
row counts), then all `trace` summaries, then `run`, `thread` and `feedback`
records in deterministic order, with a `Content-Disposition` filename like
`opensmith-<slug>-<UTC>.ndjson`. It excludes password hashes, API-key hashes and
session tokens. It includes trace payloads (after redaction/truncation),
feedback and the project record. Export is **not** a full-instance backup: it
omits user accounts, memberships, organizations/workspaces, API-key metadata
and queued jobs — use `pg_dump` for those. The Web exposes the same export under
**Settings → Data & danger zone** (any member; the button is available to all
roles that can view the project).

Export runs in a dedicated database session and streams rows; very large
projects can take a while and produce large files. The UI downloads the file
through a blob in the browser, so memory use there is proportional to the
export size.

### 9.2 Delete project trace data

Owner/admin can delete a project's trace data from **Settings → Data & danger
zone** (type the project slug to confirm) or via the API:

```bash
# Cookie session + CSRF header is required for DELETE. Read the CSRF cookie
# value from cookies.txt and pass it in X-CSRF-Token.
curl -sS -b cookies.txt -X DELETE \
  -H "X-CSRF-Token: <opensmith_csrf cookie value>" \
  "http://localhost:8080/api/v1/projects/<project-id>/data?confirm=<project-slug>"
```

- `confirm` must equal the project's `slug`; a missing or mismatched value is
  rejected with `400 validation_error`. The operation requires the session
  cookie and `X-CSRF-Token` (or use the UI).
- Scope: all of the project's `ingestion_jobs` and `ingestion_batches` are
  deleted first, then feedback, runs, traces and threads. The response reports
  `deleted: {traces, runs, threads, feedback, jobs, batches}`. The project
  itself, its API keys, users and the rest of the instance remain.
- Concurrency: the endpoint takes `FOR UPDATE` on the project row. New
  ingestion requests take a shared lock on the same row, so they wait for the
  deletion transaction and their events are enqueued **after** it commits. A
  job the Worker already owns either finishes before the delete (and its rows
  are then removed) or is skipped because the job row is gone. A new trace can
  therefore appear immediately after deletion only if a new event was accepted
  after the delete began/committed; re-run the delete if you need a clean
  slate, and check the queue if in doubt.
- Like retention, deletion removes rows but does not rewrite backups, WAL or
  storage pages; secure erasure is not guaranteed. Take a backup first if the
  data may be needed.
- To stop further writes without deleting anything, archive the project
  (`PATCH /api/v1/projects/{id}` with `status: "archived"`); ingestion then
  returns `409 project_archived`.

### 9.3 Retention

Set per project via **Projects** in the Web console or
`PATCH /api/v1/projects/{project_id}` with `retention_days`:

- integer `1`–`3650` → traces with `start_time` older than now minus that many
  days are eligible for deletion;
- `null` → keep indefinitely (default).

The single Worker runs maintenance **at startup and then every
`OPENSMITH_RETENTION_SCAN_SECONDS`** (default 300 s). One maintenance pass:

1. marks non-terminal runs whose `start_time` is older than
   `OPENSMITH_RUN_TIMEOUT_SECONDS` as `interrupted` (error code `run_timeout`)
   and recomputes their traces — for **all** projects, independent of
   `retention_days`; setting `OPENSMITH_RUN_TIMEOUT_SECONDS=0` disables this;
2. for each project with `retention_days` set, deletes traces whose
   `start_time < now - retention_days` (cascading runs and feedback) and then
   deletes threads with no remaining traces **and** no remaining runs;
3. prunes **succeeded** jobs and `ingestion_batches` older than
   `OPENSMITH_JOB_RETENTION_HOURS` (default 24 h), and **dead-letter** jobs older
   than `OPENSMITH_DEAD_LETTER_RETENTION_HOURS` (backend default 720 h = 30
   days), independent of `retention_days`, and clears any terminal job payload.

Caveats — retention is **best-effort maintenance, not a compliance guarantee**:

- **Age is based on trace `start_time`, not last activity.** A very
  long-running or recently-updated trace whose start is older than the cutoff
  can be removed even if still active. Pick retention longer than your longest
  legitimate trace. Run timeout similarly uses `start_time`.
- **Scan interval delay:** maintenance runs at Worker start and then every scan
  interval, so data can remain up to one interval after the cutoff. A failed
  pass is logged (`maintenance failed`) and retried on the next cadence. The
  interval timer is relative to Worker start, not a wall-clock schedule.
- **Jobs:** retention removes traces only; queued or in-flight jobs are **not**
  cancelled by retention. A later `create` can re-create a trace for an expired
  ID; a late `update`/`end` for a removed run retries (`run_not_found`) and
  eventually dead-letters. For clean cancellation of queued work, use project
  data deletion (§9.2) rather than relying on retention.
- **Replay window:** job/batch pruning also ends the deduplication window for
  `batch_id` and `event_id` (24 h by default; see §10.2).
- **Not secure erasure:** deleted rows may persist in PostgreSQL pages/WAL,
  backups and Docker disk until vacuum/overwrite, and backups are not rewritten.
- **`retention_days` is per project**; there is no global retention ceiling,
  archive tier, or legal hold. Set `null` deliberately for data you must keep.

## 10. Queue, dead letters and Worker operations

### 10.1 How work flows

`POST /runs`, `/runs/{id}`, `/runs/{id}/end`, `/runs/batch` and OTLP requests
validate and sanitize, then write `ingestion_jobs` rows (plus an
`ingestion_batches` row for batch replay) in one transaction and return `202`.
Jobs receive a monotonic `seq` and are claimed with `FOR UPDATE SKIP LOCKED` in
`available_at, seq` order. The Worker applies each mutation idempotently in
enqueue order (a stale lower-sequence job never overwrites newer run data),
recomputes the derived trace, and marks the job `succeeded` (clearing its
payload). Feedback is **not** queued: `POST /api/v1/feedback` writes
synchronously and requires the run to be already persisted (`404 run_not_found`
otherwise; the SDKs flush pending run events and retry briefly). Transient failures — including a missing run for
`update`/`end` (`run_not_found`) and unexpected DB/processing errors
(`transient_error`) — retry with exponential backoff up to
`OPENSMITH_JOB_MAX_ATTEMPTS`; permanent failures (`validation_error`,
`invalid_transition`, `run_conflict`, …) and exhausted retries become
`dead_letter` with `last_error`, attempt count and timestamps, and their payload
is cleared. A job whose `processing` lease (`OPENSMITH_JOB_LEASE_SECONDS`)
expires is reclaimed and retried while it has attempts left; if it has already
reached `max_attempts`, it is marked `dead_letter` with a lease-expired
`last_error`.

### 10.2 Inspect the queue (read-only SQL)

Use `psql` inside the `postgres` container. The defaults below assume
`POSTGRES_USER=opensmith` and `POSTGRES_DB=opensmith`; substitute yours. These
are read-only `SELECT`s and safe to run on a live instance (keep them small on
busy systems).

```bash
docker compose exec postgres psql -U opensmith -d opensmith
```

```sql
-- Jobs by status (status: queued | processing | succeeded | dead_letter)
SELECT status, count(*) AS jobs, min(created_at) AS oldest, max(updated_at) AS newest
FROM ingestion_jobs
GROUP BY status
ORDER BY status;

-- Recent dead letters. Payloads are cleared on dead-letter; inspect last_error.
SELECT id, project_id, op, run_id, trace_id, attempts, max_attempts,
       left(last_error, 500) AS last_error, completed_at, created_at, updated_at
FROM ingestion_jobs
WHERE status = 'dead_letter'
ORDER BY completed_at DESC NULLS LAST, updated_at DESC
LIMIT 25;

-- Backlog: ready now vs waiting for retry backoff vs processing
SELECT count(*) FILTER (WHERE status = 'queued') AS queued,
       count(*) FILTER (WHERE status = 'queued' AND available_at <= now()) AS ready_now,
       count(*) FILTER (WHERE status = 'processing') AS processing,
       min(available_at) FILTER (WHERE status = 'queued') AS next_available_at
FROM ingestion_jobs;

-- Leases that look stale (reclaim happens after OPENSMITH_JOB_LEASE_SECONDS)
SELECT id, op, run_id, attempts, max_attempts, locked_by, locked_at, available_at
FROM ingestion_jobs
WHERE status = 'processing' AND locked_at < now() - interval '5 minutes'
ORDER BY locked_at ASC
LIMIT 25;

-- Worker heartbeat(s); the Worker removes its row on graceful shutdown
SELECT worker_id, hostname, pid, started_at, last_heartbeat_at, info
FROM worker_heartbeats
ORDER BY last_heartbeat_at DESC
LIMIT 5;

-- Oldest jobs still queued, to see whether the Worker is draining
SELECT id, op, run_id, attempts, max_attempts, available_at, created_at,
       left(last_error, 200) AS last_error
FROM ingestion_jobs
WHERE status = 'queued'
ORDER BY created_at ASC
LIMIT 10;
```

Column notes (from the initial migration / ORM models): `ingestion_jobs` uses
`op` (`create|update|end`), not `kind`; useful columns are `id`, `project_id`,
`batch_id`, `event_id`, `op`, `run_id`, `trace_id`, `payload`, `status`,
`attempts`, `max_attempts`, `available_at`, `locked_at`, `locked_by`,
`last_error`, `completed_at`, `created_at`, `updated_at`, and the monotonic
insertion sequence `seq` (unique). Runs keep `last_job_seq`, the highest
sequence applied. The Worker claims in `available_at, seq` order and applies
`update`/`end` in enqueue order: a lower-sequence ("stale") job never
overwrites newer data — it may only fill missing metadata/token keys and append
deduplicated events — and once terminal, the first terminal status/end time is
kept while a later update may still add data fields. `worker_heartbeats` is
keyed by `worker_id` with `last_heartbeat_at`. `ingestion_batches` holds
`project_id`, `batch_id`, `response`, `created_at`.

Interpreting results:

- **A few `dead_letter` rows after a bad deploy or payload change** are usually
  data problems (`validation_error`, `invalid_transition`, `run_conflict`,
  missing run after retries, exhausted attempts). Read `last_error`, fix the
  producer or payload, and re-send the event. **Dead-letter payloads are
  cleared** (set to `{}`) when the job reaches a terminal state, so the stored
  payload cannot be inspected or replayed from the job row; only metadata,
  attempts and `last_error` remain. Dead letters are kept for
  `OPENSMITH_DEAD_LETTER_RETENTION_HOURS` (backend default 720 h = 30 days; not
  wired through the shipped Compose file) and then pruned.
- **Succeeded jobs and batch replay records** are pruned after
  `OPENSMITH_JOB_RETENTION_HOURS` (default 24 h). This also bounds
  deduplication: `batch_id` replay responses and `event_id` uniqueness live in
  those rows, so a delayed retry arriving after the pruning window can be
  enqueued again. Normal SDK retries happen within seconds and are unaffected;
  do not rely on replay after the retention window.
- **A growing `queued` backlog with fresh heartbeats** means the Worker is
  behind or failing slowly: check Worker logs and `OPENSMITH_WORKER_CONCURRENCY`.
  **A stale heartbeat/`processing` pile** points to a dead/hung Worker or
  database trouble; see §10.3.
- **Many retries for `update`/`end` before create** are expected for
  out-of-order delivery and resolve when `create` arrives; if `create` never
  arrives, they dead-letter after `OPENSMITH_JOB_MAX_ATTEMPTS`.
- **Lease recovery:** a `processing` job whose `locked_at` is older than
  `OPENSMITH_JOB_LEASE_SECONDS` is reclaimed and retried while it has attempts
  left; if it has already reached `max_attempts`, the Worker marks it
  `dead_letter` with a lease-expired `last_error`.
- There is **no admin HTTP API or CLI to list/requeue/delete dead letters** in
  v0.1.1; the supported path is inspect → fix producer → resend. Do not
  hand-edit `ingestion_jobs` on a live system unless you have read the backend
  code and taken a backup; manual `UPDATE`/`DELETE` is unsupported. Dead-letter
  rows are pruned automatically after their retention period.

### 10.3 Worker restart and crash recovery

- Normal restart: `docker compose restart worker` (or `docker compose up -d
  --force-recreate worker`). On SIGTERM/SIGINT the Worker stops claiming new
  work, waits for in-flight jobs (internally up to `max(5,
  OPENSMITH_JOB_LEASE_SECONDS)` seconds, but Compose caps the container stop at
  the 25 s `stop_grace_period` and then kills it), removes its heartbeat row
  and exits. `docker compose stop worker` / `docker compose start worker`
  behave similarly. On a graceful stop, `/ready` reports the Worker as unknown
  almost immediately; anything left `processing` is recovered by lease.
- **After a crash or forced kill:** jobs left in `processing` are reclaimed
  once their lease (`OPENSMITH_JOB_LEASE_SECONDS`, default 60 s) expires; they
  are re-processed safely because mutations are idempotent. Jobs that had
  already used their last attempt when the lease expires are dead-lettered
  instead. Wait at least the lease time before assuming jobs are lost, then
  check status counts and `/ready`. If the queue does not move, inspect Worker
  logs for repeated errors (DB connectivity, migration mismatch, payload
  problems).
- **If the Worker is repeatedly unhealthy:** `docker compose logs --tail=200
  worker`; verify `docker compose exec worker python -m app.worker --check`;
  verify PostgreSQL is healthy and the API is healthy; confirm migrations ran
  (`docker compose exec api alembic current`); check `OPENSMITH_WORKER_*`
  values are sane (e.g. a lease/attempts value that is too small).
- Do not run a second Worker against the same database expecting isolation;
  multi-Worker/multi-API setups are not validated in v0.1.1 (§12.4). Only
  `OPENSMITH_WORKER_CONCURRENCY` on the single Worker is supported.

## 11. Upgrades and rollbacks

v0.1.1 does not publish images to a container registry, so an "upgrade" means
replacing the source checkout and rebuilding. Treat every upgrade as a schema
migration.

### 11.1 Upgrade procedure

1. Read `CHANGELOG.md`, `SECURITY.md` and the
   [release verification/status notes](../release/v0.1.1/README.md) for
   breaking changes, new variables and known limitations.
2. **Back up first (encrypted):** create/keep a separate backup key, then
   `./scripts/backup.ps1 -KeyFile <key>` or `./scripts/backup.sh --key-file
   <key>`; copy the `.osmbackup` and `.env` off the host (store the key
   separately); verify the output path/size and retain the pre-upgrade image
   tag/source revision. Do not put `-Plaintext` backups in production.
3. Record the current state: `git rev-parse HEAD` (or the source archive name),
   `docker compose ps`, `docker compose exec api alembic current`.
4. Update the source (`git pull` on your deployment checkout, or unpack the new
   release). Compare `.env.example` with your `.env` and add any new settings.
5. Rebuild and start: `docker compose up -d --build`. The API applies pending
   migrations on start; `worker` and `web` wait for the API to be healthy.
6. Verify: `docker compose ps`; `/ready`; `docker compose logs --tail=100 api
   worker`; log in, check Dashboard/Trace Explorer, ingest a test trace and
   confirm it appears; run `scripts/backup.*` again.
7. If the API does not become healthy or migrations fail, **do not** keep
   restarting against a half-migrated database. Capture logs, stop the stack,
   restore the pre-upgrade backup with the previous release (§8.3, §11.2).

### 11.2 Rollback

- The supported rollback is: check out the previous release, restore the
  pre-upgrade database backup, and start the previous images (`docker compose
  up -d --build` or previously built images). `restore` is destructive to data
  written after the backup.
- `alembic downgrade` is not a general rollback mechanism (§6) and is not
  exercised by this runbook. Do not rely on it in place of a backup.
- Because images are tagged `opensmith-api:0.1.1-public` /
  `opensmith-web:0.1.1-public` / `opensmith-postgres:0.1.1-public`
  regardless of the source revision, a rebuild overwrites the tag. Keep the
  previous checkout/archive if you need to rebuild it; record the revision.
- PostgreSQL **major** version upgrades are not automated: back up, start a new
  PostgreSQL 16 volume, restore the dump, and verify before switching. Do not
  upgrade the `postgres` image in place without that procedure.

## 12. TLS, reverse proxy and network exposure

### 12.1 Built-in posture

- The Web container serves plain HTTP on port 80 (published as
  `OPENSMITH_WEB_PORT`). There is **no built-in TLS** or automatic certificate
  management and no WAF; in-app shared rate limits are provided by the API
  (see §3.4), but edge DDoS/WAF protection remains external.
- The Web container's nginx adds security headers — a restrictive Content
  Security Policy (`script-src 'self'`, `script-src-attr 'none'`,
  `style-src 'self' 'unsafe-inline'` — required by Radix's runtime scroll-lock
  style; the attempted narrower policy broke modals in all three tested
  browsers), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy`, `Permissions-Policy`, COOP/CORP,
  `X-Permitted-Cross-Domain-Policies: none` — hides the nginx version
  (`server_tokens off`), and proxies `/api/` to the API with a 5 MiB body cap.
  API responses also carry security headers (and `Cache-Control: no-store`).
- **HSTS:** the API adds `Strict-Transport-Security` when
  `OPENSMITH_COOKIE_SECURE=true`; nginx-served SPA/static responses do not send
  HSTS. Add HSTS at your TLS proxy if you want it on every response.
- The API/Worker image runs as a non-root user (uid 10001) and the containers
  use no privileged mode, host network or host bind mounts; only
  `opensmith_pgdata` is persistent. Anyone with access to the Docker daemon or
  the host can still read the data and secrets.
- The SPA, API and OTLP all share one origin (`/api/v1`). The browser API client
  uses same-origin requests, cookies and `X-CSRF-Token`; there is no CORS
  configuration for cross-origin browser access. Do not host the SPA and API on
  different origins.
- API and PostgreSQL are bound to `127.0.0.1` by Compose. Only the Web port is
  published on all interfaces by default (`OPENSMITH_WEB_BIND=0.0.0.0`).

### 12.2 TLS-terminating reverse proxy (recommended for any non-local use)

Terminate TLS in front of the Web service (nginx, Caddy, Traefik, a cloud load
balancer, etc.) and forward **all** paths (`/` and `/api/`) to the Web
container. Set `OPENSMITH_COOKIE_SECURE=true` so the session/CSRF cookies are
marked `Secure`, and make sure users only use the HTTPS URL.

Step-by-step:

1. Put the proxy on the same host as the Web container or in a private network
   that can reach it.
2. Restrict the Web port so it is not reachable around the proxy: set
   `OPENSMITH_WEB_BIND=127.0.0.1` and restart `web`, or firewall
   `OPENSMITH_WEB_PORT`. Keep `OPENSMITH_API_PORT` and `OPENSMITH_POSTGRES_PORT`
   on loopback.
3. Set `OPENSMITH_COOKIE_SECURE=true` in `.env` (`docker compose up -d web api
   worker`); do not enable it while testing over plain HTTP.
4. Forward `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`; allow at least
   **5 MiB** request bodies (the Web nginx cap) and do not strip
   `Authorization`, cookies, `X-CSRF-Token`, `Content-Type` or
   `Content-Encoding: gzip` (OTLP gzip). Set/overwrite `X-Real-IP` with the
   real client address (or ensure the first `X-Forwarded-For` hop is set by
   this proxy) so login throttling/audit attribute the right client; if the API
   is reachable without such a proxy, set `OPENSMITH_TRUST_PROXY_HEADERS=false`.
5. Add HSTS at the proxy so static SPA responses carry it too (the API emits
   HSTS when `OPENSMITH_COOKIE_SECURE=true`, but nginx-served assets do not).
   Keep the app's CSP intact.
6. Verify: login over HTTPS (cookie has `Secure`; login persists across
   reloads), ingest a trace through `https://<host>/api/v1/...`, and open a
   trace detail.

Minimal nginx example (illustrative; adapt certificates and upstream):

```nginx
server {
    listen 443 ssl;
    http2 on;
    server_name smith.example.internal;

    ssl_certificate     /etc/ssl/opensmith/fullchain.pem;
    ssl_certificate_key /etc/ssl/opensmith/privkey.pem;

    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 5m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

> The OTel exporter and SDKs use the public Web origin, e.g.
> `https://smith.example.internal` (SDK `OPENSMITH_BASE_URL`) and
> `https://smith.example.internal/api/v1/otlp` (`OTEL_EXPORTER_OTLP_ENDPOINT`).
> They must reach the Web port through the proxy, not the loopback API port.

If you terminate TLS at a load balancer that cannot preserve large request
bodies or gzip, OTLP/batch ingestion may fail with `413` or parser errors; test
an ingestion through the proxy before relying on it.

**Reproducible local TLS validation (v0.1.1):** `deploy/tls/` contains a
self-signed reverse-proxy example (nginx TLS terminator + HTTP→HTTPS redirect +
HSTS + isolated Compose override), plus certificate-generation instructions.
The local validation covered HTTPS page/API, `Secure` session/CSRF cookies,
authenticated API over HTTPS, HTTP 308 redirect, HSTS on TLS responses, proxy
headers, and failure when the certificate is missing/invalid. That validates
the configuration mechanics only; raw validation evidence is not published.
**Public CA/domain HTTPS is NOT_RUN**; do not expose this self-signed example
as production TLS. For the production-shaped Caddy + ACME edge see
[deploy/https/README.md](../deploy/https/README.md) (real public CA/domain
validation there is also BLOCKED/NOT_RUN), and use your managed
certificate/proxy for real deployments.

### 12.3 Firewall and network

- Only expose the TLS proxy (443) to users and agents.
- Do not expose `:8000` (API) or `:5432` (PostgreSQL) to untrusted networks.
  Their loopback bind is a safety net, not a substitute for firewall rules.
- If agents send OTLP/SDK traffic from other hosts, they need the Web origin
  only; PostgreSQL/API loopback remain closed.
- Docker's published ports can bypass some host firewalls (Docker manipulates
  iptables/nftables). Bind the Web port to the intended interface
  (`OPENSMITH_WEB_BIND`) and verify from another host.

### 12.4 Scaling and high availability

**Not supported or validated in v0.1.1.** Compose runs exactly one API, one
Worker and one PostgreSQL. Do not run `docker compose up --scale` or add
replicas expecting a supported configuration: shared rate-limit counters live in
PostgreSQL, but worker heartbeat/queue coordination and migration-on-start are
designed around this single-instance Compose layout, and no HA/failover was
tested.
PostgreSQL is a single container with a single local volume. For capacity, tune
`OPENSMITH_WORKER_CONCURRENCY`, payload limits, retention and the host; see
§14.

## 13. Hardening checklist

For any deployment beyond a local demo:

- [ ] Replace placeholder secrets; use a CSPRNG. `OPENSMITH_SECRET_KEY` ≥ 32
      random chars (64 hex recommended), `POSTGRES_PASSWORD` URL-safe random;
      quickstart scripts generate both. Never commit `.env`.
- [ ] Create/custody a separate backup key; use the default encrypted
      `.osmbackup` flow; keep the key off the backup host, keep `.env`/backups
      off untrusted storage, restrict host/volume permissions, and rehearse
      restore. Legacy plaintext backups must be re-encrypted or destroyed.
- [ ] Put TLS in front; set `OPENSMITH_COOKIE_SECURE=true`; only use HTTPS;
      bind the Web port to the proxy/interface (`OPENSMITH_WEB_BIND`).
- [ ] Keep `OPENSMITH_API_PORT` and `OPENSMITH_POSTGRES_PORT` on loopback and
      firewall 8000/5432 from other networks. Do not use Docker port publishing
      to expose the database.
- [ ] Change the default PostgreSQL credentials; consider a dedicated
      non-superuser DB role with least privilege (manual, not automated by
      Compose; the default `POSTGRES_USER` is the DB owner/superuser).
- [ ] Create separate projects and separate API keys per agent/service/environment;
      never share a key across projects; rotate on exposure and revoke unused
      keys. API keys are bearer credentials — treat them as secrets.
- [ ] Use least privilege for Web users: `member` is read-only; grant
      `admin`/`owner` sparingly. Remember instance admin does not automatically
      grant project access.
- [ ] Set sensible per-project `retention_days`; monitor DB/volume growth and
      dead-letter counts; schedule backup verification and test restores.
- [ ] Configure Docker log rotation (Compose does not) and prune old backups.
- [ ] Review redaction: key-name matching cannot find secrets embedded in free
      text or arbitrary keys — add `OPENSMITH_REDACT_KEYS`, avoid sending raw
      prompts containing secrets/PII, and use payload limits/retention.
- [ ] Tune the shared in-app limits (`OPENSMITH_RATE_LIMIT_*`, login
      `OPENSMITH_LOGIN_MAX_ATTEMPTS/WINDOW_SECONDS`) and add rate limiting/abuse
      controls at your reverse proxy or WAF; the in-app fixed-window limits are
      not a DDoS/botnet defense. Set `OPENSMITH_TRUST_PROXY_HEADERS=false` if
      the API is directly reachable, and forward logs/audit events to a
      protected store.
- [ ] Restrict host shell/Docker access: anyone who can run `docker` or read
      `.env`/the volume can read or alter all data. Use a dedicated host and OS
      accounts.
- [ ] Keep the host, Docker, base images (`postgres:16-alpine`, Python/Node
      build images) and dependencies patched; rebuild on updates. v0.1.1
      ships a detached offline signed release manifest/descriptors, CycloneDX
      SBOMs and base digests under `release/v0.1.1/`, but there is no
      registry-attached image signature, Rekor transparency entry or
      SLSA/in-toto attestation; pin digests where practical.
- [ ] Read [SECURITY.md](../SECURITY.md) and
      [release/v0.1.1/README.md](../release/v0.1.1/README.md) for the security
      model, verification materials and known limitations; no compliance
      certification or independent penetration test is claimed.

## 14. Resource expectations and monitoring

No capacity certification or minimum sizing is claimed for v0.1.1 in this
guide. Internal acceptance, load and reliability measurements and their raw
evidence are not published; do not extrapolate a production capacity or SLA
from summaries in the public documentation.

What drives resource use, and what to watch:

| Area | What to watch |
|---|---|
| PostgreSQL data volume | Retained trace payloads (up to `OPENSMITH_MAX_PAYLOAD_BYTES` each), events, feedback, job/batch churn and WAL. Use `docker system df`, `docker compose exec postgres psql -U opensmith -d opensmith -c "SELECT pg_size_pretty(pg_database_size(current_database()));"`, and monitor `opensmith_pgdata`. Retention and payload limits are your main levers. |
| PostgreSQL connections | One API process plus one Worker with `OPENSMITH_WORKER_CONCURRENCY`; raising concurrency increases pool/connection demand. |
| Worker CPU/DB | Job claiming, trace recomputation, analytics and retention. A large queue or heavy retention scan can contend with request traffic; watch logs and queue depth (§10). |
| API CPU/latency | Analytics and trace/thread queries run SQL at request time; large exports stream NDJSON. There is no caching layer. |
| Host disk | Images, `opensmith_pgdata`, Docker logs (no rotation by default), backups and exports. |
| Web/nginx | Serves static assets and proxies `/api`; 5 MiB body cap. |

No load-test target or SLA is provided. For a first deployment, start with a
single host sized for your own ingestion volume and retention, watch the metrics
above, and keep backups off-host. See [SECURITY.md](../SECURITY.md) before
exposing the stack.

## 15. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `docker compose up` fails: `Set POSTGRES_PASSWORD in .env` / `Set OPENSMITH_SECRET_KEY in .env` | Required variable missing or empty in `.env` | Copy `.env.example`, fill both values (or run a quickstart script). Do not use placeholder strings for a real deployment. |
| `bind: address already in use` / "ports are not available" for 8080, 8000 or 5432 | Another process or stack holds the port | Find the owner (`netstat -ano | findstr :8080` on Windows, `lsof -i :8080` on macOS/Linux), stop it, or change `OPENSMITH_WEB_PORT` / `OPENSMITH_API_PORT` / `OPENSMITH_POSTGRES_PORT` in `.env`. Do not stop unrelated services without checking what owns the port. |
| API logs: password authentication failed for user "opensmith" | `POSTGRES_PASSWORD` in `.env` differs from the password the existing `opensmith_pgdata` volume was initialized with (e.g. changed after first start) | Restore the original password in `.env`, or run `ALTER ROLE ... PASSWORD ...` in PostgreSQL and update `.env` to the same URL-safe value; restart API/Worker. Recreating the volume fixes it but **deletes data** — back up first. |
| API/Worker fail on startup with invalid URL/port after setting a password with symbols (`@`, `/`, `#`, `:`, `%`) | The password is interpolated unescaped into `OPENSMITH_DATABASE_URL` | Use a URL-safe password (hex), or align the database role password and the URL encoding. Simplest: restore/re-init with a hex password. |
| API unhealthy, `/ready` 503, "database unavailable" | PostgreSQL not healthy yet, wrong password, volume/disk problem | `docker compose ps postgres`, `docker compose logs postgres api`; wait for `pg_isready`; check disk (`docker system df`). |
| `/ready` says not ready / worker stale but API is up | Worker crashed, still starting, or cannot reach DB; or heartbeat older than `OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS` | `docker compose ps worker`, `docker compose logs --tail=200 worker`, `docker compose exec worker python -m app.worker --check`, `docker compose restart worker`. Check migrations and DB health. |
| Worker container `unhealthy` | Failed start (DB/migration/config), hung job, or heartbeat stopped | Read worker logs; verify API is healthy and migrations applied; restart worker; inspect `processing` jobs/leases (§10.2). |
| `docker compose up` fails while building (network, disk, pip/npm) | Build needs network/disk; transient registry failure | Check free disk and network/proxy; re-run `docker compose build` and read its output; `docker compose build --no-cache` for a clean retry. |
| Migrations fail / API exits during startup (`alembic` error) | Schema drift, failed/interrupted prior migration, newer DB than code (e.g. after restoring wrong backup) | Capture `docker compose logs api`; `docker compose exec api alembic current`/`heads`; restore the matching pre-upgrade backup (or the backup matching the code release). Do not edit applied migrations or repeatedly restart a half-migrated DB without a backup. |
| Web shows "Cannot reach the OpenSmith API" or blank page; nginx 502 | API not healthy/reachable, proxy/upstream issue, or browser cache | `curl http://localhost:8080/api/v1/health`; `docker compose ps`; `docker compose logs api web`. Confirm the Web port mapping and that `api` is healthy. The Web tier resolves `api` at request time via Docker DNS (`resolver 127.0.0.11 valid=10s`), so a recreated API container recovers within ~10 s without restarting Web; if it persists, inspect `docker compose exec web getent hosts api` and the nginx error log. Hard-refresh. |
| Login "works" but immediately returns to login / cookies missing | `OPENSMITH_COOKIE_SECURE=true` while using plain HTTP; cookie blocked; clock skew | Access over HTTPS when `OPENSMITH_COOKIE_SECURE=true`, or set it to `false` for local HTTP testing. Confirm browser accepts cookies for the origin. |
| `401 unauthorized` in the UI | Session expired/revoked, password changed, or `OPENSMITH_SECRET_KEY` changed (invalidates sessions) | Log in again. If all sessions were invalidated by a secret change, that is expected. |
| `403 forbidden` on an action | Role too low (`member` is read-only), or API key lacks `ingest` scope | Check your organization role and the key's scopes; use an owner/admin account for project/key/org/delete operations. API keys cannot perform Web management. |
| `403 csrf_failed` / CSRF errors with curl | Cookie-authenticated `POST`/`PATCH`/`DELETE` without `X-CSRF-Token` equal to the `opensmith_csrf` cookie | Use the Web UI, or send both the session cookie and the CSRF header (see §9.1–9.2). SDK/OTLP API-key requests are exempt. |
| `401 invalid_api_key` from SDK/OTLP | Wrong key, key revoked/rotated, key copied incompletely, or key from another project | Copy the full `osm_live_...` key once at creation; create/rotate a key and update the producer's environment; confirm the project. |
| `413` / "payload too large" at the proxy or API | Request exceeds nginx 5 MiB, OTLP 4 MiB, batch 1 MiB, single-run 512 KiB, feedback 64 KiB, or per-run payload 256 KiB | Reduce batch size/spans/payload; raise the relevant `OPENSMITH_*` limit (and, for >5 MiB, the nginx config in a custom build); check `docker compose logs web api`. |
| OTLP: 404, 401, 400, or traces never appear | Exporter uses gRPC or the wrong path/port; missing/incorrect Bearer key; metrics/logs signal; invalid span IDs; malformed payload | Ensure `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`, endpoint `http(s)://<web-origin>/api/v1/otlp` (exporter appends `/v1/traces`), `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <key>`. Use the **Web** port (8080), not API 8000, from outside. Only traces are supported. Check exporter diagnostics for `partialSuccess.rejectedSpans`. |
| Data accepted (202) but nothing in the UI | Worker has not persisted yet, Worker is down, wrong project, data outside the dashboard/trace time range, or view not refreshed | Wait a few seconds and refresh; check `/ready` and queue (§10.2); confirm the producer's API key belongs to the project selected in the UI; note Dashboard defaults to `24h` and runs/traces use UTC `start_time`. |
| Data at the "wrong" time / disappears from a range | UI displays local time but filters use UTC `start_time`; old data outside the selected range; retention | Use the UTC values in API responses to reason about ranges; select a wider range or `all`; check project retention and Worker logs. |
| Dashboard shows `—`/null for rates or latency | No terminal runs (or no data) in the range; cancelled/interrupted are excluded from latency, in the rates denominator; unpriced runs excluded from cost | Not an error: see `data_quality` in the API response. Ingest runs with terminal status and usage to see values. |
| Cost shows `unpriced` / blank | Model unknown to the bundled reference table, no usage reported, or missing breakdown | Use a supported/reporting model or a custom `OPENSMITH_PRICES_PATH`; see docs/API.md §3.2 and README cost notes. Unpriced is intentional, not zero. |
| Project data still visible after delete | Browser cache/selected project; in-flight Worker job re-created trace; wrong project; backup/retention expectations | Refresh; check queue and Worker logs; repeat delete after the queue drains; deletion does not rewrite backups. |
| Backup fails: missing/invalid key, "pg_dump failed", `docker compose cp` error, or "Backup archive verification failed" | `postgres` not running/healthy; no key file / key not 64 hex; disk full; permissions on output directory; Docker cp problem | For encrypted backup, create/point to a valid key (`generate-backup-key.*`, or `OPENSMITH_BACKUP_KEY_FILE`); check `docker compose ps postgres`, logs and disk, ensure output dir is writable; re-run. Keep at least one verified backup and the key on separate protected storage. |
| Restore fails with exit 2/3/4/6 (`Refusing plaintext`, `Wrong backup key`, `Tampered`, `row-count mismatch`) | Legacy plaintext needs explicit flag; key mismatch; ciphertext changed/truncated; manifest mismatch or `/ready` failure | Exit 2/3/4 happen before DB mutation — fix flag/key/file. Exit 6: inspect `/ready`, API logs and restored counts; a failed `pg_restore` transaction rolls back. Do not bypass the manifest check; restore into a matching release and take a fresh backup. |
| All logins fail / admin password lost | No self-service or email password reset in v0.1.1; the only admin may be locked out | There is no supported account-recovery UI. An instance admin who still has access can create additional users via `POST /api/v1/admin/users`; otherwise recover by restoring a backup taken while you had access, or use a database-level intervention only if you are qualified and have a backup. Keep at least two admin credentials safe. |
| Login returns `429 login_throttled` | Shared PostgreSQL login throttle for `(client IP, normalized email)` after `OPENSMITH_LOGIN_MAX_ATTEMPTS` (default 10) within `OPENSMITH_LOGIN_WINDOW_SECONDS` (default 300); counters persist across API restart/replicas | Wait for `Retry-After`/the window to end and retry; a successful login clears that bucket. Check that the proxy sets/overwrites `X-Real-IP` or the first `X-Forwarded-For`; set `OPENSMITH_TRUST_PROXY_HEADERS=false` if the API is directly exposed. If you changed the limit env vars through a Compose override, recreate `api`; inspect `rate_limit_buckets` if needed. |
| Ingest/OTLP/query returns `429 rate_limited` | Shared per-API-key or per-user fixed-window quota reached | Read `Retry-After`/`X-RateLimit-*`; back off/retry with jitter. Tune `OPENSMITH_RATE_LIMIT_INGEST/OTLP/FEEDBACK/QUERY/EXPORT_PER_MINUTE` for your workload; a rejected request is not queued. This is not an account ban or edge DDoS control. |
| HTTPS/login works but cookie is not sent over plain HTTP or HSTS is missing on static assets | `OPENSMITH_COOKIE_SECURE=true` makes cookies `Secure`; plain HTTP cannot carry them. Default nginx static responses do not add HSTS. | Use HTTPS only; add HSTS at the TLS proxy/terminator (see [deploy/https/README.md](../deploy/https/README.md) and the local [deploy/tls/README.md](../deploy/tls/README.md) example). For local HTTP testing set `OPENSMITH_COOKIE_SECURE=false` (default) and do not expose it. |
| `docker compose down` then up: projects/users gone | Volume was removed (`down -v`, `docker volume rm`, Docker Desktop cleanup/reset) or a different project/volume was used | Check `docker volume ls` for `opensmith_pgdata`; restore the latest backup (§8). Do not use `down -v` on a real instance. |
| Docker Desktop / WSL disk full, slow DB, or volume permission errors | Docker VM disk growth (images, PG data, logs, backups inside WSL), antivirus/file sharing, or host disk pressure | Free space (`docker system df`, `docker image prune` carefully), configure log rotation, keep backups off the Docker VM disk, review retention. On Windows, keep the repo on a local drive (not a network share) and allocate enough Docker Desktop disk. |
| `ON CONFLICT`/duplicate key errors or missing tables after restore/upgrade | Version/schema mismatch | Restore the matching backup/version and let migrations run; see §6 and §11. |
| PowerShell script errors on Windows (`Convert.ToHexString` not found / execution policy) | Windows PowerShell 5.1; execution policy blocks unsigned scripts | Use PowerShell 7+ (`pwsh -File ./scripts/quickstart.ps1`) or run the bash script via WSL/Git Bash or the manual steps in §4.2. |
| API/Worker exit at startup: `OPENSMITH_SECRET_KEY must be at least 32 characters` (or development default rejected in production) | `OPENSMITH_SECRET_KEY` is missing/too short, or the built-in development placeholder is used with `OPENSMITH_ENV=production` | Set a random value of at least 32 characters (64 hex recommended) in `.env`; quickstart generates one. `docker compose up -d api worker`. A too-short key is rejected in every environment. |
| Cost estimation errors / jobs dead-lettering with a price-table error after setting `OPENSMITH_PRICES_PATH` | Custom price table missing, unreadable, or not valid JSON/schema inside the container | Fix/mount the JSON into **both** `api` and `worker` at the configured path; validate the `price_version` and `models[]` fields; clear `OPENSMITH_PRICES_PATH` to fall back to the bundled table; recreate both containers. |
| `docker compose exec api alembic ...` says `No such file or directory` or cannot find `alembic.ini` | Running from a custom image/working directory or a container that is not the OpenSmith API image | Run the command exactly as shown (Compose `api` service; image WORKDIR is `/app`); do not change the working directory. |

If a problem is not covered here, collect `docker compose ps`, `docker compose
logs --tail=200 api worker web postgres`, the output of `/ready` and `/health`,
and the relevant command/output in your report — **redact secrets, API keys and
trace payloads** before sharing.
