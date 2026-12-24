# OpenSmith backend (v0.1.0)

FastAPI + PostgreSQL backend for OpenSmith — LLM/agent observability for the
DeepSeek Harness era. This directory implements the normative contract in
[`docs/API.md`](../docs/API.md): session/CSRF auth, project-scoped API keys,
durable asynchronous run ingestion, a real PostgreSQL-backed worker, OTLP/HTTP
trace ingestion (protobuf + JSON), trace/run/thread/feedback queries, dashboard
analytics, cost estimation, export and bulk deletion, and a pytest suite that
runs against real PostgreSQL through Alembic migrations.

The backend contains **no AI execution engine**; OpenSmith only observes runs
reported by SDKs / OTLP exporters.

- Runtime: Python **3.12**, FastAPI, SQLAlchemy 2.x, psycopg 3, Alembic, Pydantic v2.
- Database: PostgreSQL 16 (JSONB, composite FKs, partial unique indexes, `SKIP LOCKED` leasing).
- Container: `python:3.12-slim`, non-root uid/gid `10001 (opensmith)`, port `8000`.
- Identity: session cookie `opensmith_session` + double-submit CSRF `opensmith_csrf`; ingestion uses
  project API keys `osm_live_…`; the two credential types are independent.
- License: Apache-2.0 (root `LICENSE`; no MIT license is declared by the backend).

---

## 1. Layout

```
backend/
├── app/
│   ├── main.py            FastAPI app factory, security headers, request logging, router wiring
│   ├── config.py          Pydantic-settings configuration (OPENSMITH_* env vars)
│   ├── db.py              SQLAlchemy engine/session (psycopg 3); SQLAlchemy logging silenced
│   ├── models.py          14 ORM tables, enums as VARCHAR+CHECK, composite FKs, indexes
│   ├── schemas.py         Pydantic v2 request models + field validation
│   ├── errors.py          {"error": {code, message, fields?}} envelope + exception handlers
│   ├── security.py        scrypt password hashing, HMAC session hashes, API key generation/hash
│   ├── auth.py            cookie-session/CSRF + API-key dependencies
│   ├── access.py          organisation roles, project resolution (404 for non-members), workspace pick
│   ├── redaction.py       sensitive-key redaction, inline media omission, truncation, payload sizing
│   ├── pricing.py         reference cost estimation (reads pricing.json)
│   ├── pricing.json       bundled USD reference price table (versioned, sourced, disclaimer)
│   ├── ingestion.py       validation → sanitisation → durable job/batch enqueue (never writes runs)
│   ├── worker.py          claim/lease/retry/dead-letter, run apply + trace recompute, maintenance, CLI
│   ├── otlp.py            OTLP protobuf/JSON parsing (+hex-ID normalisation), span→run mapping, enqueue
│   ├── queries.py         Trace Explorer, trace/run/thread detail, feedback lists (SQL aggregates)
│   ├── dashboard.py       dashboard ranges, trends, metrics, distributions, histogram, recent runs
│   ├── feedback_service.py feedback creation (source rules, idempotency, archived handling)
│   ├── export.py          deterministic NDJSON export
│   ├── ratelimit.py       PostgreSQL-backed shared rate limiting (login, ingest, OTLP, feedback, query, export)
│   ├── audit.py           append-only security audit trail helpers (SAVEPOINT insert, metadata guard)
│   ├── http.py            raw body reading with hard size limits + safe JSON parsing
│   ├── timeutil.py        UTC ISO-8601 helpers (serialised with trailing Z)
│   ├── wait.py            DB/schema wait helper used by the entrypoint and worker
│   └── routers/           system, auth, projects (+keys/export/delete), orgs (+admin users),
│                          ingestion, otlp, reads, feedback, dashboard
├── alembic/               env.py + versions/0001_initial.py + 0002_security_hardening.py
├── alembic.ini
├── tests/                 14 test modules against real PostgreSQL (see §11)
├── requirements.txt       pinned production deps (installed in the image)
├── requirements-dev.txt   test-only deps (`-r requirements.txt` + pytest/httpx/OTel SDK/exporter)
├── pytest.ini
├── Dockerfile             python:3.12-slim, non-root, pip deps, app+migrations, entrypoint
├── entrypoint.sh          wait DB → alembic upgrade head → exec "$@" (uvicorn by default)
├── .dockerignore
└── README.md
```

There is no `pyproject.toml` or lockfile; dependencies are pinned exactly in
`requirements.txt` / `requirements-dev.txt` (including transitive pins) so the
image and license review are reproducible.

---

## 2. Quick start (local, Python 3.12)

A dedicated PostgreSQL is required; SQLite is **not** supported (the schema and
queries use PostgreSQL JSONB, composite FKs, partial indexes, `SKIP LOCKED`,
`percentile_cont`, etc.). The tests use a **dedicated disposable** database.

### 2.1 Test PostgreSQL (intended local setup)

```bash
docker run -d --name opensmith-test-pg \
  -e POSTGRES_USER=opensmith \
  -e POSTGRES_PASSWORD=opensmith_test_password \
  -e POSTGRES_DB=opensmith_test \
  -p 127.0.0.1:55432:5432 \
  postgres:16-alpine
```

The suite defaults to
`TEST_DATABASE_URL=postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test`.
**Warning:** the suite runs `DROP SCHEMA public CASCADE; CREATE SCHEMA public;`
once per session, then `alembic upgrade head`, and truncates all application
tables between tests. Never point `TEST_DATABASE_URL` at a database whose data
you care about. It is safe to run repeatedly.

### 2.2 Python environment

Use **Python 3.12** (the production image is `python:3.12-slim`; wheels are
pinned for 3.12).

```powershell
cd backend
py -3.12 -m venv .venv            # or any Python 3.12 interpreter
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

```bash
# Linux/macOS
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
```

### 2.3 Run the test suite

```bash
cd backend
TEST_DATABASE_URL=postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test \
  .venv/bin/python -m pytest -q
```

PowerShell:

```powershell
cd backend
$env:TEST_DATABASE_URL='postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test'
.venv\Scripts\python -m pytest -q
```

`TEST_DATABASE_URL` is the only variable the suite needs; `conftest.py` maps it
to `OPENSMITH_DATABASE_URL` and sets all other `OPENSMITH_*` test values before
importing the app. No test is skipped and none requires Docker-in-Docker: the
real OTel SDK test uses an in-process `uvicorn` server on an ephemeral
loopback port, and the worker tests spawn `python -m app.worker` subprocesses.

### 2.4 Run the API and worker locally

```powershell
$env:OPENSMITH_DATABASE_URL='postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test'
$env:OPENSMITH_ENV='test'                         # disables production secret check
$env:OPENSMITH_SECRET_KEY='local-dev-secret-key-0123456789abcdef0123456789'
cd backend
.venv\Scripts\python -m alembic upgrade head      # or: alembic upgrade head
.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
# second terminal: the worker (runs without needing the API process)
.venv\Scripts\python -m app.worker
```

The API is at `http://127.0.0.1:8000/api/v1` (docs at `/docs`, OpenAPI at
`/openapi.json`). The worker is a separate process: without it, ingestion
requests are accepted (`202`) and durably queued, but nothing is persisted until
a worker runs. `python -m app.worker --once` processes currently-due jobs and
runs one maintenance pass, then exits — handy for local checks.

---

## 3. Docker

```bash
docker build -t opensmith-api:0.1.0 ./backend
```

- **Image**: `python:3.12-slim`; production deps only (`requirements.txt`); app,
  Alembic migration, `alembic.ini`, `entrypoint.sh`; runs as non-root
  `opensmith` (uid/gid 10001); `EXPOSE 8000`.
- **Default command** (compose `api` service): `ENTRYPOINT ["/app/entrypoint.sh"]`
  + `CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--no-access-log"]`.
  `entrypoint.sh` waits for PostgreSQL (`python -m app.wait`), runs
  `alembic upgrade head`, then `exec "$@"` so uvicorn receives SIGTERM directly.
  `--no-access-log` is deliberate: uvicorn's access log includes query strings;
  the app emits its own structured access log (method, path, status, duration,
  request id — no query string, headers or bodies).
- **Worker** (compose `worker` service): same image, `entrypoint: ["python","-m","app.worker"]`
  (as in `docker-compose.yml`). The worker does **not** run migrations and does
  not require the API to be up; it waits until PostgreSQL is reachable and the
  schema exists, then starts. It is safe to start worker and API concurrently.
- **Healthchecks** (compose defines them, not the Dockerfile — one image serves
  both roles): API `GET /api/v1/health`; worker `python -m app.worker --check`
  (exit 0 iff a fresh heartbeat exists within
  `OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS`).
- Compose passes every required env var; see `.env.example` and the table below.
- No `docker-compose.yml` is created by the backend; the root compose file owns
  service wiring, ports and the database.

`docker run` smoke (no ports/DB required) used during development:

```bash
docker run --rm --entrypoint id opensmith-api:backend-check            # uid=10001
docker run --rm --entrypoint python opensmith-api:backend-check -c "import app.main, app.worker, app.otlp; print('imports-ok')"
docker run --rm --entrypoint python opensmith-api:backend-check -m app.worker --help
```

Local image validation was done with tag `opensmith-api:backend-check` only; no
existing containers, ports or volumes were touched.

---

## 4. Configuration (`OPENSMITH_*`)

Pydantic-settings reads the environment only (no `.env` file is loaded by the
app; compose injects env vars). All names are case-insensitive.

| Variable | Default | Notes |
|---|---|---|
| `OPENSMITH_DATABASE_URL` | `postgresql+psycopg://opensmith:opensmith@127.0.0.1:5432/opensmith` | **Required in practice.** `postgres://` / `postgresql://` are normalised to `postgresql+psycopg://`. |
| `OPENSMITH_SECRET_KEY` | dev-only default | **Required in production.** ≥ 32 chars; HMAC-SHA256 pepper for session-token hashes. The dev default is rejected when `OPENSMITH_ENV=production`. Changing it invalidates all sessions. |
| `OPENSMITH_ENV` | `development` | `production` enables the secret-key check and HSTS when cookies are secure. |
| `OPENSMITH_COOKIE_SECURE` | `false` | `true` adds `Secure` to both cookies and HSTS. |
| `OPENSMITH_WORKER_CONCURRENCY` | `8` | Worker threads (1–64). Each claims small batches. |
| `OPENSMITH_WORKER_POLL_INTERVAL` | `0.5` | Seconds between idle polls. |
| `OPENSMITH_WORKER_HEARTBEAT_INTERVAL_SECONDS` | `5` | Heartbeat write cadence. |
| `OPENSMITH_WORKER_HEARTBEAT_STALE_SECONDS` | `30` | Freshness threshold for `/ready` and `--check`. |
| `OPENSMITH_JOB_LEASE_SECONDS` | `60` | A `processing` job whose `locked_at` is older than this is reclaimable. |
| `OPENSMITH_JOB_MAX_ATTEMPTS` | `8` | Attempts are incremented at claim; exhausted jobs become `dead_letter`. Stored per job (`max_attempts`). |
| `OPENSMITH_JOB_BACKOFF_BASE_SECONDS` | `0.5` | Retry delay = `base * 2^(attempts-1)`, capped. No jitter (deterministic). |
| `OPENSMITH_JOB_BACKOFF_MAX_SECONDS` | `30` | Backoff cap. |
| `OPENSMITH_RUN_TIMEOUT_SECONDS` | `86400` | Non-terminal (`pending`/`running`) runs whose `start_time` is older than this are marked `interrupted` by maintenance. `0` disables. |
| `OPENSMITH_RETENTION_SCAN_SECONDS` | `300` | Maintenance scan interval in the long-running worker (also runs at startup). |
| `OPENSMITH_JOB_RETENTION_HOURS` | `24` | Succeeded jobs (by `completed_at`) and stored batches (by `created_at`) older than this are deleted. |
| `OPENSMITH_DEAD_LETTER_RETENTION_HOURS` | `720` | Dead-letter jobs are kept longer for inspection (30 days by default). |
| `OPENSMITH_MAX_PAYLOAD_BYTES` | `262144` | Per-run/event payload limit (after redaction/omission/truncation). |
| `OPENSMITH_MAX_BATCH_BYTES` | `1048576` | Batch request body limit (413). |
| `OPENSMITH_MAX_BATCH_EVENTS` | `500` | More events → `400 too_many_events`. |
| `OPENSMITH_MAX_RUN_BODY_BYTES` | `524288` | Single create/patch/end request body limit (413). |
| `OPENSMITH_MAX_FEEDBACK_BODY_BYTES` | `65536` | Feedback POST body limit (413). |
| `OPENSMITH_MAX_STRING_CHARS` | `65536` | Longer strings are truncated with a visible marker. |
| `OPENSMITH_OTLP_MAX_BODY_BYTES` | `4194304` | OTLP request body limit (applies to compressed body and to decompressed output). |
| `OPENSMITH_REDACT_KEYS` | empty | Comma-separated extra sensitive keys. |
| `OPENSMITH_PRICES_PATH` | bundled `app/pricing.json` | Optional custom reference table (re-read when mtime changes). |
| `OPENSMITH_SESSION_TTL_SECONDS` | `604800` (7 days) | Session + cookie max-age. |
| `OPENSMITH_LOGIN_MAX_ATTEMPTS` | `10` | Login attempts per (client IP, normalised email) per window before `429 login_throttled` (shared/PostgreSQL-backed, survives restart). |
| `OPENSMITH_LOGIN_WINDOW_SECONDS` | `300` | Login throttle window (starts at the first attempt in the bucket). |
| `OPENSMITH_TRUST_PROXY_HEADERS` | `true` | Trust `X-Real-IP` / first `X-Forwarded-For` hop for login throttling + audit IPs. Only safe behind the shipped nginx; set `false` and/or firewall the API port when it is directly exposed. |
| `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` | `6000` | Per-API-key shared bucket for `POST/PATCH/end /runs` and `/runs/batch` (fixed 60 s window). |
| `OPENSMITH_RATE_LIMIT_OTLP_PER_MINUTE` | `1200` | Per-API-key bucket for `POST /otlp/v1/traces` (separate from ingest). |
| `OPENSMITH_RATE_LIMIT_FEEDBACK_PER_MINUTE` | `600` | Per-identity feedback-submit bucket (`feedback:api_key:<id>` or `feedback:user:<id>`). |
| `OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` | `1200` | Per-user bucket shared by dashboard, trace/run/thread/feedback reads and the audit-events list. |
| `OPENSMITH_RATE_LIMIT_EXPORT_PER_MINUTE` | `60` | Per-user bucket for NDJSON export (separate from queries). |
| `OPENSMITH_LOG_LEVEL` | `INFO` | Worker CLI logging level (API uses uvicorn/app logging). |

Required env for compose: `OPENSMITH_DATABASE_URL`, `OPENSMITH_SECRET_KEY`
(plus `OPENSMITH_ENV`/`OPENSMITH_COOKIE_SECURE` from `.env`). Everything else
has a usable default.

---

## 5. Security model

- **Passwords**: salted **scrypt** (stdlib `hashlib.scrypt`, N=32768, r=8, p=1,
  dklen=32, 16-byte random salt), stored as
  `scrypt$N$r$p$<salt b64>$<hash b64>`. 10–200 chars; new passwords must also
  contain a non-whitespace character and must not equal the account email
  (case-insensitive). Existing hashes/fixtures (e.g. `admin-password-123`)
  remain valid. Verification is
  constant-time; a dummy hash is computed for unknown emails to reduce timing
  differences. No plaintext password is ever stored, returned, or logged.
  No breach-list check, composition/entropy meter, expiry/history, or MFA is
  implemented (see docs/API.md §1 residual limitations).
- **Sessions**: `opensmith_session` = 32 random bytes (urlsafe); only
  `HMAC-SHA256(OPENSMITH_SECRET_KEY, token)` is stored (`user_sessions.token_hash`).
  Server-side revocation (`revoked_at`), expiry (`expires_at`), per-session CSRF
  hash, `last_seen_at`, user agent. Cookie flags: `HttpOnly`, `SameSite=Lax`,
  `Path=/`, `Secure` when configured, `Max-Age=session TTL`.
- **CSRF**: double-submit + server-side binding. `opensmith_csrf` is a random
  readable cookie; unsafe cookie-authenticated requests must send
  `X-CSRF-Token` equal to the cookie **and** matching the session's stored
  hash. Missing/mismatch → `403 csrf_failed`. API-key requests are exempt.
  Login, bootstrap and 401/403 paths do not require CSRF; logout, `PATCH /auth/me`,
  change-password and every project/key/org/admin/data mutation do.
- **API keys**: `osm_live_` + 43-char urlsafe token (256 bits). Stored as
  SHA-256 only; the table also keeps `prefix` (`osm_live_` + first 8 chars) and
  `last4` for display. The full key is returned once on create and once on
  rotate; list responses never contain it or its hash. Rotation revokes the old
  key in the same transaction and returns the new key once (old fails
  immediately with `401 invalid_api_key`). Explicit revocation is idempotent.
  Keys are project-scoped; `ingest` is the only scope in v0.1.0. Revoked keys
  and keys without `ingest` fail with `401 invalid_api_key` / `403 api_key_scope`.
  `last_used_at` is updated on successful authenticated ingestion.
- **Web vs agent credentials**: API keys are never accepted on session routes;
  a session cookie alone is never accepted on ingestion/OTLP routes.
- **Roles**: `owner`/`admin` can create/edit projects, manage API keys, delete
  feedback/project data and edit the organisation; `member` is read-only.
  Every member of an organisation can read all its projects. A user without a
  membership in the project's organisation receives `404 project_not_found`
  (no existence leak); an insufficient role gets `403 forbidden`.
  Instance administrators can create users in any organisation but gain **no**
  project access from that flag (bootstrap's first user is also owner of the
  first org, so it does have access to that org's projects via membership).
- **Shared rate limiting (v0.1.1)**: every limiter counter lives in PostgreSQL
  (`rate_limit_buckets`, migration 0002) and is incremented with one atomic
  `INSERT ... ON CONFLICT DO UPDATE`; limits therefore survive API restarts
  and apply across API instances. Login attempts are keyed by `(client IP,
  normalised email)`; the `(N+1)`-th attempt after `N` failures gets
  `429 login_throttled` + `Retry-After` (even with the right password, until
  the window expires); a successful login deletes only that bucket. Per-API-key
  buckets cover ingestion (shared by create/update/end/batch), OTLP (separate)
  and feedback; per-user buckets cover dashboard/read/feedback-list queries
  (shared) and export (separate). Rejections are `429 rate_limited` with
  `Retry-After` + `X-RateLimit-*` headers. Expired buckets are cleaned in
  bounded batches. See docs/API.md §11.
- **Client IP**: `X-Real-IP` → first `X-Forwarded-For` hop → socket peer, used
  for login throttling and audit `ip`. The shipped nginx overwrites
  `X-Real-IP`; direct API exposure allows spoofing, so set
  `OPENSMITH_TRUST_PROXY_HEADERS=false` (and/or firewall the API port) when the
  API is reachable directly.
- **Audit trail (v0.1.1)**: `audit_events` is append-only from the app's point
  of view; bootstrap, login success/failure/throttled, logout,
  password change, project create/update, API-key create/rotate/revoke,
  project data delete, org rename, admin user create and feedback delete are
  recorded in the same transaction (audit insert in a SAVEPOINT so an
  audit-only failure cannot break the mutation). `GET
  /organizations/{org_id}/audit-events` is owner/admin only (member 403,
  non-member 404), paginated newest first, and never contains passwords,
  hashes, tokens or full API keys. See docs/API.md §12.
- **Redaction (v0.1.1)**: sensitive-key matching was expanded with DB/DSN/JWT/
  bearer/proxy auth/secret-key names and common PII fields (`email`, `phone`,
  `phone_number`, `address`, `national_id`, `date_of_birth`, `iban`,
  `bank_account`); `token_usage` and token-count fields stay untouched. This is
  field-name based, **not full DLP** — secrets/PII in free text or under
  unrecognised keys are not detected (docs/API.md §8).
- **Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`,
  `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`,
  `Permissions-Policy`, `X-Request-ID`, `Cache-Control: no-store` on `/api/*`,
  plus HSTS when `OPENSMITH_COOKIE_SECURE=true`. CORS is intentionally not
  enabled (same-origin via the web reverse proxy).
- **Logging**: structured access log (`method`, `path` only, `status`,
  `duration_ms`, `request_id`) — no query strings, headers, bodies, cookies or
  credentials. SQLAlchemy engine logging is pinned to WARNING so bound
  parameters are never emitted. Worker logs job ids/run ids/op/attempts/error
  codes only (no payloads). Error messages never echo credentials or input
  values. Uvicorn access log is disabled in the image.
- **Error envelope**: every non-2xx JSON response is
  `{"error": {"code", "message", "fields"?}}` (including 404/405/422 validation
  and 500; 500 messages are generic, details only in logs). `/ready` 503 keeps
  the readiness shape and adds an `error` object.
- **Other**: login unknown-email vs wrong-password give the same 401 message;
  bootstrap is serialised with a PostgreSQL advisory lock; password change
  verifies the current password (400 `validation_error` with
  `fields.current_password`, never 401) and revokes all **other** sessions,
  keeping the current one; logout revokes the current session and clears both
  cookies.

---

## 6. Auth & API surface (implemented)

All paths are under `/api/v1`. Response shapes follow the lead-approved
canonical contract (also reflected in docs/API.md).

**Public/system**: `GET /health` (no DB), `GET /ready`, `GET /meta`.

**Auth**: `POST /auth/bootstrap` (201 `{user, organization, workspace}`, no
session; 409 `bootstrap_completed`; only while no user exists),
`POST /auth/login` (200 `{user, memberships}` + cookies),
`POST /auth/logout` (204, CSRF), `GET /auth/me` (200 `{user, memberships}`),
`PATCH /auth/me` (`{name}` → 200 `{user}`), `POST /auth/change-password`
(`{current_password, new_password}` → 204). `memberships[]` =
`{organization_id, organization_name, organization_slug, role, user_id}`;
user = `{id, email, name, is_instance_admin, created_at, updated_at}`.

**Projects**: `GET /projects` → `{items}`; `POST /projects` (201 `{project}`);
`GET/PATCH /projects/{id}` → `{project}`. Create body
`{name, workspace_id?, slug?, description?, retention_days?}`; PATCH partial
`{name?, description?, status?, retention_days?}` (slug immutable; retention
`1..3650` or `null`). Slugs auto-generate from the name (`my-project`,
`my-project-2`, …) or accept a validated slug; duplicates → `409 slug_taken`.
`retention_days=null` = keep forever.

**API keys** (owner/admin): `GET /projects/{id}/api-keys` → `{items}` (all
active + revoked, newest first); `POST …/api-keys` `{name, scopes?}` → 201
`{api_key, key}`; `POST …/api-keys/{key_id}/rotate` (optional `{name?}`) → 200
`{api_key, key, revoked_key_id}`; `DELETE …/api-keys/{key_id}` → 200
`{api_key}` (idempotent; revoked keys remain listed).

**Organisations**: `GET /organizations/{id}/members` → `{items: [{user_id,
email, name, role, joined_at}]}` (any member); `PATCH /organizations/{id}`
`{name}` → `{organization}` (owner/admin). Non-members get 404
`organization_not_found`.

**Admin**: `POST /admin/users` (instance admin only; CSRF) body
`{email, name, password, role?, organization_id?}` → 201 `{user, membership}`.
`role` defaults to `member`; `organization_id` defaults to the admin's first
membership; an unknown org → 404; duplicate email → `409 email_taken`; created
users are never instance admins.

**Ingestion** (API key with `ingest`): `POST /runs` 202
`{accepted:true, job_id, run_id, trace_id, status:"accepted"}`;
`PATCH /runs/{run_id}` 202 `{accepted:true, job_id, run_id}`;
`POST /runs/{run_id}/end` (body optional, defaults `{status:"succeeded"}`) 202
`{accepted:true, job_id, run_id}`; `POST /runs/batch` 202
`{data_format_version:"1", batch_id, replayed, accepted:[...], rejected:[...]}`.
Archived project → `409 project_archived`. See §8–§9.

**Reads** (any member; optional `project_id` aggregates all accessible
projects, a foreign/inaccessible `project_id` is 404):
`GET /traces` (filters `search`, `status`, `model`, `run_type`, `thread_id`,
`from`, `to`, `page`, `page_size`), `GET /traces/{trace_id}`,
`GET /runs/{run_id}`, `GET /threads`, `GET /threads/{thread_id}`,
`GET /feedback?project_id=&run_id=`, `DELETE /feedback/{id}?project_id=`
(owner/admin, CSRF, 204), `GET /dashboard`, `GET /projects/{id}/export`,
`DELETE /projects/{id}/data?confirm=<slug>`.

**Feedback** (dual auth): `POST /feedback` body
`{project_id?, run_id, key?, score?, comment?, source?, created_by_label?,
metadata?, idempotency_key?}` (header `Idempotency-Key` fallback). First create
→ 201 `{feedback, deduplicated:false}`; replay of the same project+key → 200
`{feedback, deduplicated:true}` (original row, no overwrite). API-key callers
are forced to `source="programmatic"` (other sources → 403); cookie callers may
use `user`/`human` (default `user`; `programmatic` → 403) and
`created_by_user_id` is set. `score` or a non-empty `comment` is required. The
run must already be persisted by the worker: otherwise `404 run_not_found`
(feedback is not queued). Archived project → 409.

**System**: `GET /meta` = `{version:"0.1.0", data_format_version:"1",
bootstrap_required, otlp:{transport:"http", protocols:["http/protobuf",
"http/json"], endpoint:"/api/v1/otlp/v1/traces", endpoint_base:"/api/v1/otlp"},
limits:{max_payload_bytes, max_batch_bytes, max_batch_events,
max_string_chars, otlp_max_body_bytes}}`. `GET /ready` =
`{status:"ok"|"degraded", version, checks:{database:"ok"|"error",
migrations:"ok"|"error", worker:{status:"ok"|"stale"|"unknown",
last_seen_at}}, time}`; HTTP 503 only when the database is unavailable or
migrations are not at head (then an `error:{code:"not_ready"}` is added). A
stale/unknown worker heartbeat makes status `degraded` but keeps HTTP 200, so
the API can become healthy before the worker's first heartbeat (compose starts
the worker after api healthy).

### 6.1 Shapes that the contract left implicit

- `TraceSummary` includes **both** `trace_id` and `id` (same value; alias) plus
  `project_id, name, status, root_run_id, thread_id, start_time, end_time,
  duration_ms, tags, metadata, run_count, models, run_types, token_usage,
  cost_estimate, created_at, updated_at`.
- Trace detail `{trace, runs, feedback, thread}`; run detail `{run, feedback}`;
  thread detail `{thread, traces, runs, feedback}`.
- Thread list `{items, total, page, page_size, pages, thread_count}` and each
  list item also carries `thread_count` (= total threads) per API.md's note;
  the `thread` in thread detail does not carry `thread_count`.
- `GET /feedback` → `{items:[Feedback]}` (ordered `created_at ASC`).
- `thread.title` = the name of the first run that created the thread
  (`null` only if created with no name); `last_activity_at` = latest run
  `end_time` (or `start_time` while running) in the thread.
- Run `duration_ms`: `end_time - start_time` for completed runs, live elapsed
  time for non-terminal runs, `null` when a terminal run lacks `end_time`.
  Trace `duration_ms`: `end_time - start_time` when terminal, live elapsed
  while running.
- `GET /feedback` has no pagination in v0.1.0 (matches canonical shape).
- Project export NDJSON records are `{"type":"trace","data":TraceSummary}`,
  `{"type":"run","data":Run}`, `{"type":"thread","data":ThreadSummary}`,
  `{"type":"feedback","data":Feedback}` after the leading
  `{"type":"export_meta", ...}` record.
- DELETE data returns
  `{deleted:{traces,runs,threads,feedback,jobs,batches}, project_id, deleted_at}`.

---

## 7. Data model & constraints

Tables: `organizations, workspaces, users, memberships, user_sessions,
projects, api_keys, threads, traces, runs, feedback, ingestion_jobs,
ingestion_batches, worker_heartbeats` (14 + `alembic_version`). Payloads are
JSONB. Enums are `VARCHAR` + `CHECK` for simple migrations (run types, run
statuses, trace statuses, sources, roles, feedback sources, project/API-key/job
statuses, job ops).

Project isolation is enforced by **composite foreign keys**:

- `runs(project_id, trace_id) → traces(project_id, id)` (ON DELETE CASCADE)
- `runs(project_id, thread_id) → threads(project_id, id)` (RESTRICT)
- `traces(project_id, thread_id) → threads(project_id, id)` (RESTRICT)
- `feedback(project_id, run_id) → runs(project_id, id)` + `(project_id, trace_id)
  → traces(project_id, id)` (CASCADE)
- `projects(workspace_id, organization_id) → workspaces(id, organization_id)`
  (CASCADE)
- `api_keys.rotated_from_id → api_keys.id` (SET NULL); `created_by_user_id`/
  `feedback.created_by_user_id → users.id` (SET NULL)
- Everything else (`api_keys`, `threads`, `traces`, `runs`, `feedback`,
  `ingestion_jobs`, `ingestion_batches`) → projects ON DELETE CASCADE.

**Intentionally logical (no FK), documented in `0001_initial.py`:**

- `runs.parent_run_id` — a child may be persisted before its parent (docs
  §3.3). No self-FK; the parent link resolves when both runs exist.
- `traces.root_run_id` — derived pointer to the earliest top-level run; the
  trace row must exist before its first run, so a FK would be circular. It is
  always recomputed from the runs.

Uniqueness/indexes include: PK `(project_id,id)` for traces/runs/threads;
`traces(project_id, start_time DESC, id DESC)`; `runs(project_id, start_time
DESC, id DESC)` plus `(project_id, trace_id|parent_run_id|thread_id|status|
run_type|name|model|created_at)`; partial `ix_runs_active_start` for
maintenance; `feedback` unique `(project_id, idempotency_key)` where not null;
`ingestion_jobs` unique `(project_id, event_id)` where not null, unique `seq`,
`(status, available_at)`, `(status, locked_at)`, `(project_id, run_id, seq)`;
`ingestion_batches` unique `(project_id, batch_id)`; sessions unique token
hash; API keys unique key hash; users unique email; projects/orgs unique slug;
`workspaces` unique `(organization_id, slug)` and `(id, organization_id)`.

Timestamp bounds: all `TIMESTAMPTZ`; server stores UTC, serialises
`...Z` (microsecond precision; OTLP nanosecond timestamps are truncated to
microseconds).

Trace recomputation (on every applied job, and when maintenance interrupts a
run): `start_time` = earliest run start; `end_time` = latest run end **only
when every run is terminal**, else `null`; `root_run_id` = earliest top-level
run (`parent_run_id IS NULL`, ordered `start_time, created_at, id`) or `null`;
`name` = root run name or `"Untitled trace"`; `status` = any non-terminal →
`running`; else any `failed` → `failed`; else any `interrupted` →
`interrupted`; else any `cancelled` → `cancelled`; else `succeeded`; `tags` =
union of run tags (first-seen order); `metadata` = `{root_run_name, models,
sources, run_types}` (run metadata stays authoritative); `thread_id` = first
non-null thread reported by a run (run order). Trace aggregates (`run_count`,
models, run_types, token sums, cost, duration) are computed at query time in
SQL (lateral joins), never stored stale.

Threads are created lazily by run ingestion. **Thread membership** = runs that
reported the thread, plus runs with `thread_id IS NULL` whose trace belongs to
the thread (e.g. OTLP child spans when only the root carries `session.id`).
Thread list/detail/feedback/export use this definition. Threads are removed by
retention only when no trace or run references them; explicit data deletion
removes all project threads.

---

## 8. Ingestion pipeline

**Request transaction only enqueues.** `POST /runs`, `PATCH /runs/{id}`,
`POST /runs/{id}/end`, `POST /runs/batch`, OTLP and feedback-write all do their
validation/sanitisation and insert `ingestion_jobs` (and, for batch, an
`ingestion_batches` response row) atomically before returning `202`/`200`. No
run/trace/thread row is written synchronously. `ingestion_jobs` is not exposed
over HTTP; job outcome is visible through run/trace state and worker logs.

### 8.1 Validation

- Create: `name` (1–255, non-blank) and `run_type` required; `id` defaults to
  UUIDv4 hex (32), `trace_id` to UUIDv4 hex; `run_id` 8–64 `[A-Za-z0-9_-]`;
  trace 32 lowercase hex; thread 1–128 `[A-Za-z0-9_.:-]`; parent run like run
  id; status enum; source `sdk|api|otlp` (default `sdk`); start_time defaults
  to server now; terminal create with omitted `end_time` → `end_time =
  start_time`; non-terminal create stores `end_time = null` (a supplied end is
  ignored); token_usage fields non-negative ints; `total_tokens` defaults to
  input+output (on create and after merges); events `{event_id?, name, time?,
  attributes?}` with event `time` defaulting to now and normalized to `Z`;
  duplicate `event_id`s are dropped (first wins); unknown fields are ignored
  (forward-compatible within v1).
- PATCH: partial; `name,status,start_time,metadata,tags,events` may not be
  explicitly `null`; `end_time:null` clears it while non-terminal;
  `inputs/outputs/error/model/provider` may be null (replaced); explicit
  `token_usage:null` is ignored. Merge rules: `metadata` + `token_usage`
  shallow-merged (total recomputed unless the patch provides `total_tokens`);
  `inputs`, `outputs`, `error`, `tags`, `name`, `model`, `provider` replaced
  when present; `events` appended with `event_id` dedupe.
- End: body optional; `status` defaults `succeeded` and must be terminal
  (`running`/`pending` → 422); accepts `end_time?`, `outputs`, `error`,
  `metadata`, `token_usage`, `events`, `tags`, `model`, `provider`; omitted
  `end_time` → now.
- Errors: malformed JSON → 400 `validation_error`; non-object body / schema
  failures → 422 with `fields`; body over limit → 413 `payload_too_large`;
  per-run payload over `MAX_PAYLOAD_BYTES` → 413 on single endpoints (field in
  `fields`, message names the field).
- If the run has not been persisted yet, update/end are still accepted and the
  worker retries with backoff until create arrives (bounded by max attempts).

### 8.2 Batch

Envelope: `data_format_version` must be exactly `"1"` (missing/other → 400
`unsupported_data_format_version`); `events` must be an array; >500 events →
400 `too_many_events`; body >1 MiB → 413; invalid `batch_id` → 422; `batch_id`
defaults to a UUID; empty event list → 202 and is stored for replay.

Each event is validated independently (`create`/`update`/`end`, same field
schemas as the single endpoints; `patch`/`end`/`run` must be objects). A bad
event becomes a `rejected` item and never blocks valid events; the response is
still 202 even if all events are rejected. Response:

```json
{"data_format_version":"1","batch_id":"…","replayed":false,
 "accepted":[{"index":0,"event_id":"…","op":"create","run_id":"…","job_id":"…"}],
 "rejected":[{"index":1,"event_id":"…","op":"update","run_id":"…",
              "error":{"code":"payload_too_large","message":"…","field":"outputs"}}]}
```

- Rejected items include `event_id`/`op`/`run_id` when they were supplied and
  valid; `event_id` is generated for accepted events when omitted.
- `event_id` is the per-project dedupe key: a duplicate `event_id` (within the
  batch or across requests) returns the **existing job id** in `accepted` and
  enqueues nothing new. Creates also dedupe at the run row (first write wins);
  a conflicting `trace_id` for an existing run becomes a dead-letter
  `run_conflict` job.
- `batch_id` replay returns the stored response with `"replayed": true` and
  enqueues no new work; the stored response itself is kept with
  `replayed:false`. A replay is safe before or after worker processing.
  Concurrent replays are serialised by the unique `(project_id, batch_id)`.
- Batch events are inserted in event order; see §9.2 for ordering semantics.

### 8.3 Payload safety (applied at enqueue, before any job row is written)

1. **Sensitive-key redaction** recursively over `inputs`, `outputs`, `error`,
   `metadata`, event `attributes` (and OTLP attributes/resource/event
   attributes, feedback metadata). Keys are matched case-insensitively on
   token boundaries after camelCase/`-`/space normalisation, so `password`,
   `userPassword`, `x-api-key`, `set-cookie`, `Authorization`, `refresh_token`
   etc. are caught. Sensitive keys: `password, passwd, secret, api_key,
   apikey, authorization, cookie, set-cookie, access_token, refresh_token,
   id_token, client_secret, private_key, credit_card, card_number, cvv, ssn,
   session_token, auth_token` plus `OPENSMITH_REDACT_KEYS` (comma-separated).
   Values become `"[REDACTED]"` (a whole nested object is replaced). Token
   usage keys (`token_usage`, `total_tokens`, `input_tokens`, …) are never
   redacted.
2. **Inline media omission**: any string starting with `data:` (data URI), and
   any string > 4096 chars that is a base64 blob (`[A-Za-z0-9+/_=-]` plus
   whitespace), is replaced by an omission marker:
   `{"$omitted_media": true, "source": "data_uri"|"base64", "mime_type":
   "image/png", "estimated_bytes": 150}`. Data-URI MIME type comes from the
   header (default `text/plain`); base64 blobs are labelled
   `application/octet-stream`. Estimated bytes = decoded size. Short strings
   (≤ 4096) are untouched. Note: a very long single-token alphanumeric string
   is syntactically base64 and will be omitted; natural-language text with
   punctuation is truncated instead.
3. **Truncation**: every remaining string > `MAX_STRING_CHARS` (default 65536)
   becomes `prefix + "[truncated: N characters omitted]"`; the marker is
   visible in stored data. Truncation applies to all string values in the
   payload fields (including error stacks and event attributes).
4. **Per-run payload limit**: `MAX_PAYLOAD_BYTES` is the sum of the UTF-8 JSON
   sizes of present `inputs, outputs, error, metadata, events, tags,
   token_usage` **after** the above transforms. Over limit: single endpoints
   → 413 `payload_too_large` (names the largest field); batch → that event is
   rejected with `code:"payload_too_large"`, `field` = largest field; OTLP →
   span counted in `partialSuccess.rejectedSpans`.
5. **Body limits** (413): single run 512 KiB, batch 1 MiB, feedback 64 KiB,
   OTLP 4 MiB (compressed and decompressed). Read from the actual stream, not
   only Content-Length.

Redaction is idempotent and happens again in the worker only for OTLP data
already built from raw attributes (OTLP builds `metadata.otlp.*`, inputs,
outputs, events and then runs the same sanitiser). `ingestion_jobs.payload` is
cleared to `{}` on success and dead-letter, so payloads are not retained after
processing.

---

## 9. Worker & delivery semantics

`python -m app.worker` runs a real durable worker:

- **Claim**: `SELECT id … WHERE (status='queued' AND available_at <= now) OR
  (status='processing' AND locked_at <= now - lease) ORDER BY available_at,
  seq LIMIT n FOR UPDATE SKIP LOCKED`, then an `UPDATE … SET status=
  'processing', locked_at=now, locked_by=worker_id, attempts=attempts+1
  RETURNING *` in a committed claim transaction. Each worker thread claims a
  small batch (≤ 8). Jobs are processed in `available_at, seq` order.
- **Lease recovery**: a `processing` job whose `locked_at` is older than
  `JOB_LEASE_SECONDS` is reclaimable by any worker (attempts incremented). If
  its `attempts >= max_attempts`, the claim pass marks it `dead_letter`
  (`last_error` mentions lease expiry/max attempts, payload cleared) instead.
  Only the worker that owns `locked_by` may apply a job; a stale owner returns
  `skipped`.
- **Apply**: one transaction per job locks the job row, applies the run
  mutation (run row locked `FOR UPDATE` for update/end), recomputes the trace
  aggregate, marks the job `succeeded`, clears payload, sets `completed_at`
  and clears the lock, then commits. Row-level exactly-once effect.
- **Retries**: missing run for update/end (`run_not_found`), DB/transient
  errors → status back to `queued`, `available_at = now + backoff(attempts)`,
  `last_error` recorded. `backoff = min(base * 2^(attempts-1), max)`, no
  jitter. Exhausting `max_attempts` → `dead_letter`.
- **Dead-letter** (permanent, never retried): `run_conflict` (create for an
  existing run id with a different `trace_id`; first write wins),
  `invalid_transition` (a non-stale update tries to move a terminal run back
  to a non-terminal status), malformed/invalid stored payload. Payload is
  cleared; `attempts`, `last_error`, `completed_at` remain for SQL inspection.
- **Concurrency**: `OPENSMITH_WORKER_CONCURRENCY` threads (default 8), each
  with a DB session from the same pool; heartbeat thread; maintenance in the
  main loop. 10k small events drain in tens of seconds (throughput is bounded
  by 2–3 short transactions per job).
- **Graceful shutdown**: SIGTERM/SIGINT (and CTRL_BREAK on Windows) set a stop
  event; threads finish their small claimed batch, nudge/cancel idle waits,
  the heartbeat row is removed, heartbeat thread joined, engine disposed, exit
  code 0. `--check` exits 0 iff a fresh heartbeat exists (DB query; also fails
  cleanly with exit 1 when the DB is unreachable). `--once` waits for the
  schema, drains currently-due jobs, runs one maintenance pass and exits
  (future retries are not waited for).
- The worker waits for PostgreSQL/schema itself (`to_regclass`) and does not
  run migrations; start it alongside or after the API.
- Heartbeats: `worker_heartbeats` keyed by `hostname:pid:random`; written at
  start and every `HEARTBEAT_INTERVAL` seconds; `/ready` reports
  ok/stale/unknown using DB time; `--check` uses the same DB-clock comparison.
  A killed worker leaves a row that becomes stale after
  `HEARTBEAT_STALE_SECONDS` (and its jobs are recovered after the lease).

### 9.1 Terminal-run semantics

- First terminal **status** and **end_time** win (ending an already-terminal
  run never reopens it; ending with a different terminal status keeps the
  first).
- **Data updates on terminal runs are still applied** when their job is not
  stale: `outputs`, `inputs`, `error`, `metadata` merge, `token_usage` merge,
  `tags`, `events` append (deduped), `model`, `provider`; cost and trace are
  recomputed. `name`, `start_time` are only applied while non-terminal;
  `end_time` is never changed after the first terminal state. This keeps late
  partial output snapshots and late end payloads.
- A PATCH with a **non-terminal** status on a terminal run is only an
  `invalid_transition` dead-letter if the job is not stale; a stale
  lower-sequence PATCH is silently ignored (see §9.2).

### 9.2 Ordering: `seq` + `runs.last_job_seq` (last-write-wins by enqueue order)

Each job gets a monotonic `seq` (identity) in enqueue order; batch events are
inserted in event order. `runs.last_job_seq` records the highest `seq` of an
applied update/end; `0` means "created only".

- Create sets `last_job_seq = 0` (deliberately not its own `seq`): an update or
  end that was enqueued **before** the create (lower `seq`, retried until the
  run exists) must still apply afterwards, in enqueue order — this is the
  required update-before-create behaviour. The first applied update/end sets
  `last_job_seq` to its seq; from then on higher `seq` wins.
- Update/end: `seq == last_job_seq` → no-op (duplicate delivery).
  `seq < last_job_seq` → **stale**: never overwrite newer values; only fill
  missing `metadata` keys, fill zero token fields, and append events with
  `event_id` dedupe; no status transition (a stale non-terminal PATCH is not
  an error), no `outputs`/`tags`/`model`/`name`/`end_time` changes. `seq >
  last_job_seq` → normal apply and `last_job_seq = seq`.
- Consequence: regardless of how worker threads interleave, a run converges
  to enqueue/event order. A batch `create(seq1) → update(outputs partial,
  seq2) → end(outputs final, seq3)` ends with `{"final": true}` even if
  `end` is applied before `update`; a late PATCH enqueued after the end gets a
  higher `seq` and still applies (late data updates work). Duplicate creates
  are no-ops (first write wins) and do not change `last_job_seq`.
- Claim order (`available_at, seq`) is FIFO-ish and reduces out-of-order
  retries but correctness does **not** depend on it.
- Tests cover reversed processing explicitly (`test_reordered_concurrent_
  processing_converges_to_enqueue_order`), batch in-order conflicting outputs,
  late higher-seq update, update-before-create, and end-before-create.

### 9.3 Maintenance (`run_maintenance`; worker startup + every
`RETENTION_SCAN_SECONDS`)

1. **Stale runs**: every `pending` or `running` run with `start_time < now -
   RUN_TIMEOUT_SECONDS` → `interrupted`, `end_time = now` (if unset), error
   `{message: "Run timed out after N seconds without completing", type:
   "timeout", code: "run_timeout"}` if no error is set, cost recomputed,
   affected traces recomputed. Terminal runs are never touched. `0` disables.
2. **Per-project retention**: for each project with `retention_days`, delete
   traces with `start_time < now - retention_days` (cascades runs + feedback),
   then delete threads in that project with no remaining trace or run.
   Projects with `retention_days = null` are untouched. Queued jobs for
   deleted traces are not required to be removed (documented caveat): an
   update/end for a retention-deleted run will retry and eventually
   dead-letter.
3. **Job/batch cleanup**: delete `succeeded` jobs whose `COALESCE(completed_at,
   updated_at, created_at) < now - JOB_RETENTION_HOURS`; delete `dead_letter`
   jobs older than `DEAD_LETTER_RETENTION_HOURS`; delete `ingestion_batches`
   older than `JOB_RETENTION_HOURS`; defensively clear any leftover payload on
   terminal jobs.
4. `run_maintenance` is safe to run concurrently and idempotent; it returns
   counts (`runs_interrupted, traces_deleted, threads_deleted, jobs_deleted,
   batches_deleted`).

**Dead-letter / queue inspection SQL** (not exposed over HTTP):

```sql
-- Dead-letter jobs (payload is cleared; last_error has the reason)
SELECT id, project_id, run_id, op, attempts, max_attempts, last_error,
       created_at, completed_at
FROM ingestion_jobs WHERE status = 'dead_letter'
ORDER BY completed_at DESC LIMIT 50;

-- Counts by state
SELECT status, count(*) FROM ingestion_jobs GROUP BY status;

-- Leased (processing) jobs and owners
SELECT id, run_id, op, attempts, locked_by, locked_at FROM ingestion_jobs
WHERE status = 'processing' ORDER BY locked_at;

-- Worker heartbeats
SELECT worker_id, hostname, pid, started_at, last_heartbeat_at
FROM worker_heartbeats ORDER BY last_heartbeat_at DESC;

-- Per-run last applied job sequence
SELECT project_id, id, status, last_job_seq FROM runs ORDER BY updated_at DESC LIMIT 20;

-- Requeue a dead-letter job for another attempt (keeps attempts; adjust if needed)
UPDATE ingestion_jobs
SET status = 'queued', available_at = now(), locked_at = NULL, locked_by = NULL,
    attempts = 0, last_error = NULL, completed_at = NULL, updated_at = now()
WHERE id = '<job-uuid>';
```

---

## 10. Queries, dashboard, cost, export & deletion

### 10.1 Trace Explorer / details

- Filters: `search` (case-insensitive literal substring — `%`/`_` escaped — on
  trace ID, root run name, any run name, thread ID, tags), `status`, `model`
  (exact, case-insensitive, any run in trace), `run_type` (any run), `thread_id`,
  `from`/`to` inclusive on trace `start_time` in UTC. Order `start_time DESC,
  id DESC`. `page` ≥ 1, `page_size` 1–100 (default 25); response
  `{items,total,page,page_size,pages}` (`pages` 0 when empty).
- Trace summaries/detail aggregates are computed in SQL via one lateral join
  per trace (no N+1 for run counts, models, run_types, token sums, cost).
  Runs in trace detail are ordered `start_time ASC, created_at ASC, id ASC`;
  orphan children are included and marked by `parent_run_id` not present in
  the set (client-side tree).
- Detail IDs are resolved within `project_id` when supplied; foreign/invalid
  project → `404 project_not_found`; otherwise missing/malformed → 404
  `trace_not_found` / `run_not_found` / `thread_not_found` /
  `feedback_not_found`. Without `project_id`, detail searches accessible
  projects.
- Thread list: sorted `last_activity_at DESC NULLS LAST, id ASC`; search
  matches thread ID, title, trace names, run names; `trace_count`, `run_count`
  as defined in §7.

### 10.2 Dashboard (`GET /dashboard`)

- `range`: `24h` (default), `7d`, `30d`, `all`; or custom `from`+`to` (both
  required; `to` must be after `from`; custom sets `range.preset="custom"`).
  Invalid/missing-pair/`to <= from` → 422 with fields.
- Buckets: 24h → `hour`; 7d/30d → `day`; custom → `day` unless span > 90 days
  then `week`; `all` → from earliest data start (or now-24h if none; hourly
  if no data), `day` if span ≤ 90d else `week`. Bucket starts are UTC
  (`date_trunc`; weeks start Monday 00:00 UTC). `trends` is contiguous
  (including empty buckets); custom ranges include the bucket containing
  `to`. >2000 buckets → 422.
- Time bounds are inclusive on `start_time`: trace_count = traces with
  `start_time` in range; run_count = runs with `start_time` in range (a trace
  may span beyond the window; runs outside are excluded).
- `terminal_run_count` = runs in range with status in
  `succeeded|failed|cancelled|interrupted`. `success_rate = succeeded /
  terminal`, `error_rate = failed / terminal` — **fractions 0..1**, `null`
  when terminal = 0. Cancelled/interrupted are in the denominator but are not
  errors. `running_run_count` = pending + running in range.
- Latency (ms): `end_time - start_time` over **terminal** runs in range with
  both timestamps; `avg`, `p50` = `percentile_cont(0.5)`, `p95` =
  `percentile_cont(0.95)`; all `null` when no samples. Histogram is always 10
  entries: `le_ms` 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000 (counts
  are cumulative `<= le`) plus final `{le_ms: null}` for `> 30000`.
- Token sums: all runs whose `start_time` is in range; `cached_tokens` and
  `reasoning_tokens` are reported as stored (not added to `total_tokens`).
- Cost: `estimated_cost_usd` = sum of `estimated_cost` over runs with
  `cost_estimate.status = "estimated"`; `priced_run_count` = estimated runs;
  `unpriced_run_count` = runs with status `"unpriced"`; unpriced excluded from
  cost. Zero is never used for an unknown model. `not_applicable` is reserved
  and not emitted in v0.1.0.
- `models`: runs in range with non-empty model, grouped by `(model, provider)`,
  ordered `run_count DESC, model ASC`; fields `{model, provider, run_count,
  total_tokens, estimated_cost_usd, unpriced_run_count}`. Runs without a
  model are excluded from this list (but counted in totals/unpriced).
- `run_types`: `{run_type, run_count}` ordered count desc, type asc.
- `recent_runs`: latest 10 in-range runs by `start_time DESC, created_at DESC,
  id DESC`, full Run objects.
- `data_quality` echoes `rates_basis`, `latency_basis`, `cost_basis` and notes
  with the above definitions.
- Dashboard data is read from committed DB state (eventually consistent with
  ingestion); archived projects remain readable.

### 10.3 Cost estimation (`pricing.json` / `pricing.py`)

`pricing.json` is a **reference estimate** table, not a bill:

- `price_version: opensmith-reference-2025-05-v1`; currency USD; source
  `https://openai.com/api/pricing/`; source/effective date `2025-05-20`;
  retrieved `2026-12-24`; disclaimer says these are bundled reference estimates
  for commonly published OpenAI standard-tier list prices, not a vendor bill,
  may be out of date/differ by tier/region/batch, consult the provider.
- `openai`: `gpt-4o-mini` $0.15 in / $0.60 out / $0.075 cached;
  `gpt-4o` $2.50 / $10.00 / $1.25; `gpt-4.1` $2.00 / $8.00 / $0.50;
  `gpt-4.1-mini` $0.40 / $1.60 / $0.10; `gpt-4.1-nano` $0.10 / $0.40 / $0.025
  (USD per 1M tokens, cached input rate separate).
- `mock` / `mock-llm-v1`: **synthetic demo rate** — $1.00 input / $2.00 output
  / $0.50 cached per 1M, `price_source: "Synthetic demo rate for OpenSmith's
  bundled mock example — not a real provider price"`, `source_url: null`.
- Entry matching: exact `(provider, model)` case-insensitive when a provider is
  supplied; if provider is absent, model-only match. Unknown model, unknown
  provider for a known model, missing model, or no reported token usage →
  `status:"unpriced"`, `estimated_cost:null`, explanatory `reason`; never 0.
  Known model with zero usage is also `unpriced` ("No token usage reported").
- Formula: `uncached = input - min(cached, input)`; `cached_input = min(cached,
  input)`; `cost = (uncached*input_price + cached_input*cached_price +
  output*output_price) / 1e6` using Decimal, rounded to 12 decimal places.
  `reasoning_tokens` is a subset of `output_tokens` and is **not** charged
  again; cached tokens are not charged at the full input rate.
- `cost_estimate` fields: `status, estimated_cost, currency, price_version,
  price_source, source_url, estimated_at, basis, reason, pricing, billable`.
  `pricing`/`billable` are per-run (`null` for unpriced). **Attribution is
  entry-specific** when a price entry matched (so the synthetic `mock` rate
  never claims OpenAI as its source and keeps `source_url:null`); unknown
  models and trace/thread aggregates fall back to the table-level
  `price_source`/`source_url`.
- `billable = {uncached_input_tokens, cached_input_tokens, output_tokens}`.
- Cost is recomputed on every applied create/update/end (with the current
  table; `estimated_at` = that moment) and on maintenance interruption.
- Trace/thread aggregate `cost_estimate`: `estimated` with the sum if ≥1 priced
  run, else `unpriced` (null cost + reason); includes `priced_run_count`,
  `unpriced_run_count`, `not_applicable_run_count`, aggregate `billable`,
  `pricing:null`, table-level attribution, and `estimated_at` at query time.
- `OPENSMITH_PRICES_PATH` overrides the table; the file is re-read when its
  mtime changes. Bundled table metadata: `price_table_meta()` (not exposed via
  `/meta`).
- Only USD in v0.1.0. Cost is an estimate only; actual billed cost is external.

### 10.4 Export (`GET /projects/{id}/export`)

- Any member; `Content-Type: application/x-ndjson`; `Content-Disposition:
  attachment; filename="opensmith-<slug>-<YYYYMMDDTHHMMSSZ>.ndjson"`;
  `Cache-Control: no-store`; streamed (the generator uses its own DB session).
- Lines: `export_meta` first (`format:"opensmith-ndjson"`, version,
  data_format_version, exported_at, project, counts), then all `trace`
  summaries (`start_time ASC, id ASC`), all `run` records (`start_time ASC,
  trace_id ASC, id ASC`), all `thread` summaries (`id ASC`), all `feedback`
  (`created_at ASC, id ASC`). Each data record is `{"type":"…","data":…}`.
- No password hashes, API-key hashes/keys, session tokens or CSRF values are
  exported. Archived projects remain exportable. Ordering and data are
  deterministic; `exported_at` and aggregate cost `estimated_at` are
  query-time values. Export reads under READ COMMITTED; concurrent writes
  during a long export may or may not appear (counts in `export_meta` are
  computed at the start).

### 10.5 Bulk deletion (`DELETE /projects/{id}/data?confirm=<slug>`)

- Owner/admin + CSRF. `confirm` must exactly equal the project slug, else
  `400 validation_error` fields.confirm (missing or wrong).
- In one transaction: lock the project row `FOR UPDATE` (new ingestion takes
  `FOR SHARE` and waits), delete all `ingestion_jobs` (queued **and**
  processing; the delete waits for an in-flight claimed job's row lock),
  delete `ingestion_batches`, count and delete feedback → runs → traces →
  threads. Returns `{deleted:{traces,runs,threads,feedback,jobs,batches},
  project_id, deleted_at}`. The project itself, its API keys and settings
  remain; the project is immediately usable for new ingestion. Queued jobs
  cannot resurrect deleted traces (their job rows are gone). Other projects
  are untouched.

### 10.6 Retention caveats

- Best-effort maintenance; queued jobs for retention-deleted traces are not
  required to be removed (contract caveat): their update/end will retry and
  dead-letter; their create would re-create a run/trace if the job was still
  queued when retention ran. Data deletion (above) removes queued jobs.
- Retention deletes by trace `start_time` (a trace with one old run and one
  new run is deleted as a whole), cascading runs/feedback.
- Expired sessions are not swept by a background job (they fail auth once
  expired); optional operational cleanup:
  `DELETE FROM user_sessions WHERE expires_at < now() - interval '7 days';`

---

## 11. OTLP/HTTP traces (`POST /api/v1/otlp/v1/traces`)

Supported: OTLP/HTTP **traces**, `application/x-protobuf` (also
`application/protobuf`, `application/octet-stream`) and `application/json`
(including `+json`); optional `Content-Encoding: gzip`. Auth: project API key
with `ingest` (`Authorization: Bearer` or `X-API-Key`). Not supported and
explicitly absent: gRPC OTLP, `/otlp/v1/metrics`, `/otlp/v1/logs` (404 JSON
envelope). `GET /meta` advertises the endpoint and protocols.

Standard exporter config (appends `/v1/traces` to the env base):
`OTEL_EXPORTER_OTLP_ENDPOINT=http://<web-host>/api/v1/otlp`,
`OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`,
`OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <key>`. Note: the Python
exporter's constructor `endpoint=` is the **full** traces URL
(`…/api/v1/otlp/v1/traces`); only the `OTEL_EXPORTER_OTLP_ENDPOINT` env base
gets `/v1/traces` appended. (The test uses the full URL for the constructor.)

**OTLP/JSON IDs**: OTLP/JSON encodes `traceId`/`spanId`/`parentSpanId` as hex
strings, whereas protobuf JSON expects bytes as base64. Before `ParseDict` the
backend normalises these fields (also `links[].traceId`/`spanId`) recursively:
32/16-char hex → base64; already-base64 IDs are accepted; malformed, zero or
wrong-length IDs become empty so only that span is rejected via
`partialSuccess` (HTTP 200) rather than failing the whole request. Invalid
parent/link IDs are ignored. `kind` may be an int or enum name; `status.code`
may be an int or `STATUS_CODE_*`; int64 fields may be strings or numbers.

**Mapping** (docs/API.md §7.2, implemented in `app/otlp.py`):

- Trace ID: 16 non-zero bytes → 32 lowercase hex; missing/zero/wrong length →
  span rejected. Span ID: 8 non-zero bytes → 16 hex; else rejected.
- Run ID: `<trace_id>-<span_id hex>` (49 chars); `metadata.otlp.span_id`
  preserves the span ID; event/job dedupe key `otlp:<trace_id>-<span_id>`.
  Parent: 8-byte non-zero parent span ID → same composite ID; zero/absent →
  `null`; parent context is preserved even if the parent arrives in another
  request or later (trace recomputation makes it root when it arrives).
- Run type (first match): `gen_ai.operation.name` — `chat`,
  `text_completion`, `generate_content` → `llm`; `embeddings` → `embedding`;
  `execute_tool` → `tool`; `invoke_agent` → `agent`; then
  `openinference.span.kind` `LLM|TOOL|AGENT|CHAIN|RETRIEVER|EMBEDDING|
  RERANKER` (case-insensitive); then any `db.system` or `http.*` attribute →
  `tool`; else fallback by span kind: CLIENT/SERVER → `tool`, PRODUCER/
  CONSUMER → `custom`, INTERNAL → `chain`, UNSPECIFIED → `custom`.
- `metadata.otlp.span_kind` ∈ `UNSPECIFIED|INTERNAL|SERVER|CLIENT|PRODUCER|
  CONSUMER`.
- Status: `STATUS_CODE_ERROR` → `failed`; `OK`/`UNSET` (or absent) → completed
  span `succeeded`. `error` is populated from the status message and/or the
  first exception event (`exception.type`, `exception.message`,
  `exception.stacktrace` → `{message, type, stack}`); a status message wins
  for `message`; an ERROR status with no details gets a generic message. An
  exception event with an OK/UNSET status still populates `error` while status
  stays `succeeded` (mapping follows the status code literally).
- Times: `startTimeUnixNano`/`endTimeUnixNano` → UTC (microsecond precision);
  absent/0 start → server now; absent/0 end → start; end before start is
  clamped to start.
- Events: every span event is preserved raw as `{name, time, attributes}`
  (attributes converted to JSON-safe values); exception events are retained
  in `events` as well as used for `error`.
- Attributes: **all** span attributes are preserved in
  `metadata.otlp.attributes` after redaction; resource attributes in
  `metadata.otlp.resource`; scope `{name, version}` in `metadata.otlp.scope`;
  span links (normalised hex IDs + attributes) in `metadata.otlp.links`.
  Values convert as string/int/double/bool/array/kvlist; bytes →
  `{"$bytes_base64": "…"}`; NaN/Infinity → string; an unset AnyValue → `null`.
- Inputs/outputs are lifted for display, **keyed by source attribute name**:
  `inputs` from `gen_ai.input.messages`, `gen_ai.prompt`,
  `gen_ai.content.prompt`, `input.value`, `input.mime_type`; `outputs` from
  `gen_ai.output.messages`, `gen_ai.completion`, `gen_ai.content.completion`,
  `output.value`, `output.mime_type` (each present key only). The attributes
  also remain in `metadata.otlp.attributes`.
- Thread: first non-empty of `opensmith.thread_id`, `session.id`,
  `gen_ai.conversation.id`; sanitised by removing characters outside
  `[A-Za-z0-9_.:-]`; if the sanitised value is empty or >128 chars, the
  candidate is ignored (noted in `metadata.otlp.notes`) and the next candidate
  is tried. A value with removed characters is used and a note records the
  sanitisation.
- Model/provider: `gen_ai.response.model` or `gen_ai.request.model`;
  `gen_ai.provider.name` or `gen_ai.system` (first non-empty; truncated to
  column limits).
- Token usage: `gen_ai.usage.input_tokens` | `gen_ai.usage.prompt_tokens`;
  `gen_ai.usage.output_tokens` | `gen_ai.usage.completion_tokens`;
  `gen_ai.usage.cache_read.input_tokens` | `gen_ai.usage.cached_tokens`;
  `gen_ai.usage.reasoning.output_tokens` | `gen_ai.usage.reasoning_tokens`;
  `gen_ai.usage.total_tokens` when present, else input+output. Values are
  coerced to non-negative ints (invalid ones ignored). OTel metrics and
  separate GenAI events are not ingested.
- Source = `otlp`; tags `[]`; run status is terminal (completed span) and
  `end_time` comes from the span.
- Dedupe: re-exporting the same span is idempotent (same deterministic run ID
  and `event_id`); an existing job id is reused and no new job is enqueued.
- Limits: body limit `OTLP_MAX_BODY_BYTES` (4 MiB) on both compressed and
  decompressed size (zip-bomb guarded); per-span payload goes through the same
  redaction/omission/truncation/payload limit as SDK runs; oversize/invalid
  spans are counted in `partialSuccess` while valid spans still enqueue.
  Empty request / no spans → 400. Malformed protobuf/JSON/gzip or unsupported
  Content-Type/Encoding → 400 error envelope. Auth failures → 401/403;
  archived project → 409; enqueue DB failure → 503 error envelope (exporter
  retries).
- Success: **200**. Protobuf request → protobuf
  `ExportTraceServiceResponse` (`application/x-protobuf`; empty body when no
  rejects; `partial_success.rejected_spans` + `error_message` otherwise). JSON
  request → `{}` when no rejects, else
  `{"partialSuccess":{"rejectedSpans":"N","errorMessage":"…"}}`
  (`application/json`; canonical protobuf JSON — int64 rendered as a string).
  Error responses (400/401/403/409/413/503) are JSON error envelopes.
- `test_real_otel_sdk_exporter_end_to_end` exercises a real OpenTelemetry SDK
  (`TracerProvider`, `SimpleSpanProcessor`, `OTLPSpanExporter` http/protobuf)
  against uvicorn: parent/child spans, events, `record_exception`, ERROR
  status, GenAI attributes, tokens/cost, resource attrs, scope, thread, and
  trace recomputation.

---

## 12. Tests & evidence

Run: see §2.3. The suite uses real PostgreSQL only, applies
`alembic upgrade head` once, truncates tables between tests, and is safe to
rerun. No `skip`/`xfail` markers; all tests are expected to pass.

| File | Focus |
|---|---|
| `test_system_auth.py` | health/meta/ready, OpenAPI, error envelope, security headers, bootstrap, login/cookies, CSRF, sessions, logout, change-password, login rate limit, API-key vs session separation |
| `test_projects_keys.py` | project CRUD/validation/slugs, member vs owner/admin, org members/rename, admin user creation, instance admin ≠ project access, project isolation, API key one-time reveal, SHA-256 at rest, rotate/revoke, cross-project key scope, CSRF |
| `test_ingestion_runs.py` | create defaults, merge rules, end/cancel/interrupted, first-terminal + late data, invalid transition, idempotent duplicate create, run_conflict, update/end-before-create retries, retry exhaustion/dead-letter, backoff, **reversed concurrent processing convergence**, batch ordering, auth failures, archived, payload/body limits, validation |
| `test_batch_ingestion.py` | mixed ops, independent partial rejects, event_id dedupe (in-batch/cross-request), batch replay, generated IDs, version/too-many/body limits, empty batch, per-event payload reject, duplicate creates |
| `test_payload_safety.py` | recursive redaction, custom keys, token-usage exemption, media markers, truncation markers/boundaries, feedback metadata redaction, 64 KiB limit, no secret echo, logs contain no secrets/payloads |
| `test_queries.py` | Trace Explorer filters/order/pagination, summary aggregates, status precedence, child-before-parent + late parent, trace/run/thread detail shapes/order, thread search/counts/pagination, null-thread runs in trace thread, project scoping |
| `test_feedback.py` | API-key programmatic vs session user/human, source enforcement, score/comment rules, validation, idempotency by body key and header, per-project scoping, queued-run 404 then 201, project mismatch/isolation, archived, listing/detail inclusion, delete permissions/CSRF/cascade |
| `test_dashboard.py` | exact custom-range metrics (rates, latencies/p50/p95, histogram, tokens, cost, priced/unpriced), trends buckets, model/run-type distributions, recent runs, empty presets, `all`, inclusive bounds, 24h live data, range validation, project filter/aggregation, member/archived |
| `test_export_delete.py` | NDJSON structure/order/determinism/credential safety, export access, delete confirm/permissions, exact deletion counts, queued-job cancellation, other-project isolation, re-ingest after delete, cascade |
| `test_otlp.py` | **hex-ID OTLP/JSON** full mapping, run-type matrix, child-before-parent/late parent, thread precedence/sanitisation/fallback, dedupe, partialSuccess (invalid/zero/short/oversize IDs), gzip, base64 tolerance, protobuf full/partial/gzip, malformed/limits/auth/archived/key scoping, **real OTel SDK + exporter E2E** |
| `test_worker_reliability.py` | SKIP LOCKED claim/ownership, lease reclaim + attempts, expired exhausted → dead-letter, disjoint claimers, heartbeat status, `--check` CLI exit codes, `--once` CLI, **real worker subprocess** heartbeat + job + graceful shutdown, stale run timeout, retention cascade/threads/boundary, old job/batch cleanup, payload clearing, due/limit handling |
| `test_zz_migrations.py` | Alembic head, JSONB columns, required indexes, composite FKs + logical parent, CHECK/FK rejections incl. cross-project, **downgrade base → upgrade head** round-trip |

The final full run, exact counts and duration are recorded in the task
completion report; the suite has no skipped tests.

Operational smoke checks performed during delivery:

- `alembic upgrade head` against PostgreSQL 16 container `opensmith-test-pg`
  (127.0.0.1:55432) — all 14 tables, indexes, composite FKs created.
- Docker image build `opensmith-api:backend-check` from `backend/`; `id` shows
  uid/gid 10001; imports of `app.main`, `app.worker`, `app.otlp` succeed;
  `python -m app.worker --help` works.
- Compose smoke (lead/QA): real Python SDK example, OTLP E2E (hex JSON,
  protobuf, real SDK exporter), UI flows; QA OTLP 8/8 after the hex-ID fix.

---

## 13. Known limitations & operational notes

- **Costs are reference estimates only**, USD only, from a small bundled table
  (5 OpenAI models + synthetic mock). Not a vendor bill; unknown models are
  `unpriced` (never $0). `not_applicable` is reserved and not emitted in
  v0.1.0.
- **Feedback requires a persisted run** (`404 run_not_found` while the create
  job is still queued); feedback is not queued. SDKs should flush and retry
  404 briefly. Replaying an idempotency key returns the original row (it does
  not update it).
- **Eventual consistency**: accepted runs are invisible to reads until the
  worker applies them; `/ready` and worker heartbeat surface worker health.
- **Retention** is best-effort and does not purge queued jobs for deleted
  traces (explicit data deletion does). See §10.6.
- **Login rate limiting is in-memory per process** and keyed by client IP +
  email. Behind the compose reverse proxy, uvicorn sees the proxy/container
  IP unless forwarded headers are trusted, so the effective throttle is
  per-email; multiple API replicas each keep their own counters. Use a shared
  limiter (e.g. gateway) for strict multi-replica limits.
- **Sessions** are server-side and revocable; changing `OPENSMITH_SECRET_KEY`
  invalidates all of them. Expired sessions are not swept automatically.
- **No org creation endpoint** (bootstrap creates the first org; instance
  admins add users to existing orgs); no password reset, email verification or
  MFA in v0.1.0.
- **Search** is `ILIKE` substring matching on trace/thread fields (no
  full-text index); fine at v0.1.0 scale. Trace/thread list aggregates use
  SQL lateral/correlated subqueries with project-scoped indexes (10k-run
  scale is reasonable; see perf notes from QA/lead).
- **OTLP**: no gRPC, metrics, logs, exemplars, profiling, or `links`-based
  tree structure (links are preserved in metadata only); nanosecond times are
  stored at microsecond precision; `UNSPECIFIED` span kind is kept as
  `UNSPECIFIED`; the mapping is intentionally limited to docs/API.md §7.
- **OTLP JSON `partialSuccess` numbers** follow canonical protobuf JSON
  (int64 as strings); numeric values are accepted by OTLP clients per spec.
- `TraceSummary` includes a convenience `id` alias alongside `trace_id`.
- Export is READ COMMITTED (not a single-snapshot transaction): a long export
  concurrent with writes may include a mix of old/new rows; `export_meta`
  counts are read up front. No import endpoint exists.
- `ON DELETE RESTRICT` on thread FKs means threads are only deleted after
  their traces/runs; retention and data deletion order accordingly. A manual
  SQL delete of threads while runs/traces still reference them will fail.
- No background job reaper for orphaned `processing` jobs beyond lease
  reclaim during claim; with no worker running, expired leases are recovered
  when a worker next starts.
- Worker heartbeats are per-process rows; with multiple worker replicas, any
  fresh row makes `/ready` worker OK and `--check` pass (that is the intended
  liveness signal).
- The worker processes small claimed batches to completion even if a stop
  signal arrives mid-batch (bounded by ≤8 jobs); a hard kill (SIGKILL) leaves
  jobs to lease recovery.
- `OPTIONS`/CORS are not provided; the SPA must call `/api/v1` same-origin via
  the reverse proxy.
- Local tests were executed on Windows with Python 3.12.13; the image is
  Linux `python:3.12-slim` and was built/validated locally (imports, non-root,
  worker CLI), while full compose E2E is exercised by lead/QA.
