# OpenSmith Architecture

OpenSmith v0.1.1 is a self-hosted, framework-agnostic Agent observability
platform. It ingests execution telemetry from Python/TypeScript SDKs and OTLP,
stores it in PostgreSQL, and serves a real-time Web console for tracing,
analysis, feedback, and basic governance.

This document describes the implemented architecture and the deliberate
boundaries kept for later versions. The HTTP wire contract is in
[API.md](API.md).

**Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
pilot / private evaluation. Public-release GO is **NO_GO**: independent
third-party penetration testing, public CA/domain HTTPS, remote GitHub Actions
execution and legal/trademark approval are not complete. Public verification
materials are in [release/v0.1.1/README.md](../release/v0.1.1/README.md);
raw internal audit/test evidence is not part of the public repository.

## 1. Design goals and non-goals

Goals:

- **Observe** a complete agent execution: trace → run tree → model/tool calls,
  inputs, outputs, errors, events, token usage, and estimated cost.
- **Analyze** real data: trace/run trends, success/error rates, latency
  percentiles and histogram, token trends, model/run-type distribution.
- **Feedback**: thumbs up/down, scores, comments, and custom keys at run level,
  with distinct user/human/programmatic sources.
- **Operate reliably**: durable ingestion queue, at-least-once Worker
  delivery, idempotent writes, partial batch acceptance, bounded retries,
  dead letters, lease recovery, out-of-order tolerance, retention and
  backup/restore.
- **Self-host cheaply**: four Compose services, PostgreSQL only; no Redis,
  Kafka, ClickHouse, or mandatory external cloud.

Non-goals for v0.1.1: agent builder/runtime, model hosting or training,
distributed scheduling, full enterprise IAM/SSO, prompt management/eval
datasets, object storage for large multimodal attachments, and ClickHouse.

## 2. Runtime topology

```mermaid
flowchart LR
    subgraph Clients["Developer & Agent clients"]
        SDK["Python / TypeScript SDK"]
        OTel["OpenTelemetry SDK +\nOTLP/HTTP exporter"]
        Browser["Browser"]
    end

    subgraph Compose["Docker Compose: opensmith"]
        Web["web\nnginx + React SPA\n:80 → host :8080"]
        API["api\nFastAPI :8000"]
        Worker["worker\npython -m app.worker"]
        PG[("postgres 16\nopensmith_pgdata")]
    end

    Browser -->|"HTTPS/HTTP: SPA + /api/v1"| Web
    SDK -->|"/api/v1/runs/batch, /feedback"| Web
    OTel -->|"POST /api/v1/otlp/v1/traces"| Web
    Web -->|"proxy /api/ → api:8000"| API
    API -->|"enqueue in same transaction\nSQLAlchemy / psycopg3"| PG
    Worker -->|"claim jobs FOR UPDATE SKIP LOCKED,\nupsert runs/traces, aggregates"| PG
    API -->|"reads, analytics, export"| PG
```

The API process never persists run data inline. It validates the request,
applies payload policy, writes durable job rows and the batch idempotency
record, and returns `202`. The Worker owns run/trace/thread materialization
and trace recomputation. This separates **accepted** from **persisted**:
`202` means the event is durably queued, not yet queryable. The Web console
and tests poll until persisted; `GET /api/v1/ready` reports DB, migration and
Worker heartbeat state.

Deployment details (ports, env, backup, upgrade, troubleshooting) are in
[DEPLOYMENT.md](DEPLOYMENT.md).

## 3. Repository layout

```text
backend/            FastAPI app, SQLAlchemy models, Alembic migrations, Worker, OTLP, tests
frontend/           React + TypeScript + Vite + Tailwind SPA, nginx config, tests
sdks/python/        Installable Python SDK (`opensmith-sdk`, import `opensmith`)
sdks/typescript/    Installable TypeScript SDK (`opensmith-sdk`)
docs/               Architecture, API contract and deployment guide
scripts/            Quickstart, backup, restore, end-to-end/perf helpers
deploy/             Compose overlays, HTTPS/TLS examples, companion notices, release keys
examples/           Simulated agent demos and the real local-model (Ollama) example
release/v0.1.1/     Public release verification bundle: signed manifest, SBOMs, notices hash
tests/              Public automated tests (backend, browser, reliability, release checks)
docker-compose.yml  postgres, api, worker, web
```

## 4. Data model

PostgreSQL is the system of record. Relational columns carry identity,
lifecycle, indexing and referential integrity; JSONB carries extensible
payloads and vendor attributes. All timestamps are `timestamptz` in UTC.

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ WORKSPACES : contains
    ORGANIZATIONS ||--o{ MEMBERSHIPS : grants
    USERS ||--o{ MEMBERSHIPS : has
    USERS ||--o{ USER_SESSIONS : authenticates
    WORKSPACES ||--o{ PROJECTS : contains
    PROJECTS ||--o{ API_KEYS : scopes
    PROJECTS ||--o{ THREADS : groups
    PROJECTS ||--o{ TRACES : records
    PROJECTS ||--o{ INGESTION_JOBS : queues
    PROJECTS ||--o{ INGESTION_BATCHES : dedupes
    TRACES ||--o{ RUNS : contains
    THREADS ||--o{ TRACES : groups
    RUNS ||--o{ FEEDBACK : receives
    RUNS ||--o{ RUNS : "parent_run_id (logical, no self-FK)"
    USERS ||--o{ FEEDBACK : authors
```

Key entities:

| Entity | Role |
|---|---|
| Organization / Workspace / Project | Tenant → workspace → project hierarchy. All trace data belongs to one project. Bootstrap creates one org + default workspace. |
| User / Membership | Web identity, salted-scrypt password, organization role `owner|admin|member`. Instance admin is a separate flag for user creation. |
| UserSession | Server-side revocable session (`jti`), CSRF token, expiry. |
| API Key | Project-scoped `osm_live_…` ingestion credential; SHA-256 hash at rest, prefix/last4 display, scopes (`ingest`), revoke/rotate, optional rotation lineage. |
| Trace | Aggregate and first-class navigation unit: root, status, time span, tags, metadata, thread. Derived from its runs. |
| Run | **First-class execution entity**: type, status, parent, inputs/outputs/error, events, model/provider, token usage, cost estimate, source. Supports lifecycle and out-of-order arrival. |
| Thread | Cross-trace grouping key for multi-turn conversations / continuous executions. |
| Feedback | Run-level score/comment/custom key/source/creator; idempotent writes. |
| IngestionJob | Durable unit of work: kind, payload, idempotency key, attempts, available_at, lease, last_error, status. |
| IngestionBatch | Stored batch response for `batch_id` replay; unique per project. |
| WorkerHeartbeat | Worker liveness for `/ready` and container health. |
| RateLimitBucket (v0.1.1, 0002) | Shared fixed-window counters keyed by login/IP-email, API key or user; survive API restart and are shared by replicas. |
| AuditEvent (v0.1.1, 0002) | Append-only operational trail: actor, action, target, IP, non-secret metadata, org scope; owner/admin read endpoint only. |

### 4.1 Trace / Run identity and hierarchy

- Trace IDs are 32 lowercase hex (OTel-compatible 16 bytes).
- Run IDs are opaque 8–64 char IDs. SDKs use 32-hex UUIDv4; OTLP spans map to
  `<trace_id>-<span_id>` to guarantee uniqueness across traces while keeping
  the original span ID in `metadata.otlp.span_id`.
- `runs.parent_run_id` is a **logical** reference indexed for tree queries but
  intentionally not a self-FK. A child may be persisted before its parent.
  The tree is resolved by the UI once both rows exist; missing parents are
  visibly marked as orphans.
- Foreign keys enforce project/trace/thread relationships for data that must
  exist (e.g. run→trace composite FK, feedback→run, API key→project,
  membership→user/org). Feedback is removed via cascade with its run.

### 4.2 Run lifecycle

`pending → running → succeeded | failed | cancelled | interrupted`.

- `create`: enqueue a run snapshot; starts as `running` unless terminal
  (atomic/OTLP spans).
- `update`: shallow-merge `metadata`/`token_usage`; replace `inputs`,
  `outputs`, `error`, `tags`, `model`, `provider`; append `events` with
  `event_id` dedup. Output replacement supports partial output snapshots.
- `end`: terminal status (default `succeeded`) plus optional final fields.
  First terminal state in **enqueue order** wins; ending an already-terminal
  run is idempotent.
- `cancel` / `interrupted` are terminal statuses (`failed` may carry error).
- Runs still non-terminal after `OPENSMITH_RUN_TIMEOUT_SECONDS` are marked
  `interrupted` by Worker maintenance with a `run_timeout` error.
- Terminal runs cannot return to non-terminal; non-terminal → terminal and
  terminal → terminal (first in enqueue order wins) are enforced in the
  Worker.
- Every ingestion job has a monotonic `seq` (identity, batch event order).
  Run rows store `last_job_seq`; a lower-seq job that finishes late cannot
  overwrite newer status/outputs/name/tags/model (it may only fill missing
  metadata/token fields and append deduplicated events). A higher-seq update
  after `end` still applies its data fields without reopening the run.
  This makes concurrent Worker execution converge to enqueue order instead of
  wall-clock thread completion order.

### 4.3 Trace recomputation

Trace is an aggregate, not an independently written log. After each applied
run mutation, the Worker recomputes the trace from its runs:

- root = earliest top-level run (`parent_run_id IS NULL`);
- name = root run name;
- start = earliest run start; end = latest run end only when **all** runs are
  terminal; otherwise `end_time = NULL` (running);
- status: any non-terminal → `running`; else failed → `failed`; else
  interrupted → `interrupted`; else cancelled → `cancelled`; else succeeded;
- tags = union; metadata = derived summary; thread = first non-null.

Because trace state is derived, child-before-parent, multiple roots, late
updates and out-of-order batches converge to the same result. Trace totals
(run count, models, tokens, cost) are computed at read time from runs so they
cannot drift from run rows.

## 5. Ingestion and reliability

### 5.1 Acceptance path (API)

1. Authenticate API key or Web session; resolve project; reject archived
   projects.
2. Enforce body size limits and parse JSON/protobuf.
3. Validate each event independently. For batch, collect per-index rejects and
   continue with valid events (partial success).
4. Apply redaction, inline-media omission, string truncation and per-event
   payload byte accounting. Limits are checked against the sanitized payload
   and are also bounded at request level.
5. In one database transaction: insert `ingestion_batches` (for batch replay),
   insert job rows (with idempotency keys), store batch response, commit.
6. Return `202` with job IDs. Any DB failure returns `503`/`500`; no
   acknowledged event is lost silently.

The SDK sends `batch_id`, `event_id`, and stable run IDs, so retries of an
uncertain request are idempotent. Duplicate `batch_id` returns the stored
response (`replayed: true`). Duplicate `event_id` returns the existing job.
OTLP uses deterministic run/job IDs derived from trace/span IDs.

### 5.2 Worker

- Claims jobs with `FOR UPDATE SKIP LOCKED`, sets `processing`, `locked_by`,
  `locked_at`, `attempts`, commits claim, then processes (configurable
  concurrency).
- On success: apply idempotent mutation, recompute trace, mark `succeeded`,
  clear the job payload (retention of sensitive trace content is bounded).
- Transient failure (DB/network, missing run for update/end, lock contention):
  release job back to `queued` with exponential backoff and `available_at`.
- Permanent failure (invalid transition, conflicting create, malformed
  payload): `dead_letter` with `last_error`, attempt count, and timestamps.
- Lease recovery: jobs left in `processing` beyond `OPENSMITH_JOB_LEASE_SECONDS`
  (e.g. Worker crash) are reclaimed. Re-processing is safe because run
  mutations are idempotent.
- `SIGTERM`/`SIGINT` stops claiming, lets in-flight work finish, writes final
  heartbeat and exits.
- Heartbeat table powers `GET /api/v1/ready` and worker container health
  (`python -m app.worker --check`).

Bounded retry defaults: 8 attempts, base delay exponential (capped). Out-of-
order update/end events retry until create arrives; if it never does, the job
ends in dead letter rather than silently dropping data. Dead letters and
failed jobs are inspectable with SQL (documented in DEPLOYMENT.md); they retain
only redacted/truncated payloads and are cleaned up after the configured job
retention.

### 5.3 Why not just write synchronously?

Writing runs inside the FastAPI request would conflate acceptance with
persistence and make retries, partial failures, out-of-order recomputation and
burst absorption the request handler's problem. OpenSmith explicitly uses a
durable PostgreSQL queue + Worker so that:

- a `202` is durable even while the Worker is restarting;
- batch items fail independently;
- the Worker can retry transient conditions and recover leases;
- ingestion can be scaled independently from query traffic.

This is **not** a claim of exactly-once execution. It is an at-least-once
delivery system with idempotent effects. Query reads are eventually consistent
after acceptance.

### 5.4 Idempotency summary

| Operation | Idempotency mechanism |
|---|---|
| Direct create | run ID; duplicate create is a no-op (first write wins) |
| Batch retry | `batch_id` replay; `event_id` unique per project |
| Update/end retry | Worker semantics + per-run monotonic `seq`/`last_job_seq` (stale lower-seq jobs cannot overwrite; terminal state first in enqueue order); event dedup |
| OTLP re-export | deterministic run ID + `otlp:<trace>-<span>` job key |
| Feedback retry | `idempotency_key` unique per project (body or header) |
| Worker redelivery | job row + lease + idempotent row mutations |

## 6. OTLP integration

OpenSmith implements OTLP/HTTP **traces** with protobuf and JSON payloads and
optional gzip, at `POST /api/v1/otlp/v1/traces`. gRPC and metrics/logs are
explicitly unsupported in v0.1.1. This is a scoped compatibility statement, not
"full OpenTelemetry support".

The receiver parses `ExportTraceServiceRequest` (protobuf via
`opentelemetry-proto`; JSON via protobuf JSON mapping), authenticates the
project API key, maps spans to runs, and enqueues durable jobs. It returns an
OTLP `ExportTraceServiceResponse` (empty or `partialSuccess`). An OTel SDK +
OTLP HTTP exporter real end-to-end test validates trace/span/parent IDs,
attributes, events, status, token usage, and mapping output. The supported
GenAI/OpenInference attribute subset and limits are listed in
[API.md](API.md#7-otlp-ingestion).

Resource/scope/raw attributes are preserved under `metadata.otlp` after
redaction, so instrumentations outside the lifted subset remain inspectable.
High-cardinality or large attributes count toward payload limits.

## 7. Query, analytics, and cost

- **Query service** composes Trace Explorer filters, details, threads and
  feedback. List/search filters use PostgreSQL indexes; trace summaries
  aggregate runs.
- **Analytics** is computed from real rows at request time with SQL
  aggregates (`percentile_cont`, bucket groups): trace/run counts, terminal
  success/error rates, average/P50/P95 latency, latency histogram, token
  totals, model/run-type distributions, estimated cost, and recent runs.
  Missing/incomplete data is returned as null with explicit `data_quality`
  bases and notes; never invented as zero.
- **Time semantics**: range filters apply to `start_time` in UTC. Run metrics
  use runs starting in range; trace counts use traces starting in range.
  Terminal-only latency/rates exclude running runs; cancelled/interrupted are
  in the denominator but not errors. Cost sum excludes unpriced runs, which
  are counted separately.
- **Cost estimation** has three deliberately separate concepts:
  1. **Reported usage** (tokens) from SDK/OTLP — trusted as reported, not
     independently measured;
  2. **OpenSmith estimate** = reported breakdown × a versioned, bundled
     reference price table, with currency, price source/version, timestamp,
     basis, and unpriced reason stored on every run (`cost_estimate`);
  3. **Actual provider bill** — external, never claimed by OpenSmith.
  The bundled table includes a synthetic entry for the mock demo provider,
  labelled as such. Unknown model/price → `unpriced` (`estimated_cost: null`),
  never a fabricated zero.
- **`cost_type` (v0.1.1):** `REFERENCE_ESTIMATE` for priced reference entries,
  `LOCAL_INFERENCE` for local Ollama runs (unpriced, `estimated_cost: null`,
  no cloud bill), `UNPRICED` for unknown/missing usage/non-LLM runs. A local
  provider example (`examples/local_model/`) records actual provider-reported
  token counts when present, marks estimated fallback explicitly, and keeps
  local results out of cloud-bill semantics.

## 8. Security architecture

- **Two credential planes**: Web session (HttpOnly cookie, SameSite=Lax,
  server-side revocable sessions) with CSRF double-submit; project API key
  (`osm_live_…`, SHA-256 at rest, high entropy, shown once, scope `ingest`,
  revoke/rotate) for ingestion only. API keys can never access Web management
  endpoints, and sessions are never required for SDK writes.
- **Authorization**: organization membership roles gate project/key/data
  mutations; all project reads require membership; project_id is always
  scoped through the authenticated subject. Inaccessible resources return
  `404`. API keys resolve exactly one project.
- **Passwords**: stdlib salted scrypt with constant-time verification; new
  passwords cannot be whitespace-only or equal the email; login throttled
  (429) with PostgreSQL-backed shared counters (10/300 s per IP+email by
  default; restart/replica-safe).
- **CSRF**: double-submit token required for all unsafe cookie-auth methods;
  login/logout/bootstrap semantics as in API.md. Nginx adds security headers
  and CSP (`script-src 'self'`, `script-src-attr 'none'`, `style-src 'self'
  'unsafe-inline'`; the latter is required by Radix's runtime scroll-lock
  style and documented as residual risk). TLS termination is a deployment
  responsibility (`OPENSMITH_COOKIE_SECURE=true` behind HTTPS); v0.1.1 ships a
  locally validated self-signed proxy example under `deploy/tls/`, not public
  CA TLS.
- **Abuse controls (v0.1.1)**: shared per-API-key ingest/OTLP/feedback and
  per-user query/export fixed-window limits, 429 + `Retry-After` +
  `X-RateLimit-*`; login throttle as above. Fixed windows are not a DDoS/botnet
  defense; trusted-proxy headers are controlled by
  `OPENSMITH_TRUST_PROXY_HEADERS`.
- **Data minimization**: recursive sensitive-key + PII-field redaction before
  enqueue (passwords, tokens, keys, DB URLs/DSNs, email/phone/address/SSN/DOB/
  IBAN/bank-account field names; not free-text DLP), inline media omitted with
  metadata placeholders, long strings truncated visibly, strict payload and
  body limits. Logs exclude credentials and payloads. Completed job payloads
  are cleared; project deletion purges queued jobs/batches; retention cleans
  old data.
- **Audit and backups (v0.1.1)**: minimal append-only audit trail (12 action
  families, owner/admin read); encrypted backup scripts (AES-256-CBC +
  HMAC-SHA256, separate key, manifest-driven row-count verification) are
  default; wrong key/tamper rejected before DB touch.
- **Export/delete**: member export (NDJSON) excludes credentials and internal
  auth rows; owner/admin can delete project trace data with confirm token;
  retention is configurable per project.
- **Object storage boundary**: `backend/app/storage.py` defines the reserved
  interface; v0.1.1 deliberately stores no external attachments and uploads
  nothing to third parties.

The public security model, limitations and hardening checklist are in
[SECURITY.md](../SECURITY.md) and [DEPLOYMENT.md](DEPLOYMENT.md). Internal
review records and raw test evidence are not published; the public release
verification entry point is
[release/v0.1.1/README.md](../release/v0.1.1/README.md).

## 9. Frontend architecture

- React + TypeScript + Vite SPA, Tailwind CSS, original OpenSmith design
  system, dark theme default with a light theme, responsive shell.
- Authenticated shell calls `/meta`, `/auth/me`, `/projects`; project context
  is persisted; all pages fetch real APIs. No production mock data.
- CSRF cookie is read by the API client and echoed in `X-CSRF-Token` for
  unsafe cookie-auth requests; errors are normalized from the API error
  envelope; 401 returns to login.
- Trace Detail builds the run forest from flat runs + `parent_run_id`, handles
  multiple roots and missing parents (orphan marker), and shows run payloads,
  events, error, token/cost, metadata and feedback.
- Nginx serves built assets with SPA fallback, reverse-proxies `/api/` and
  applies security headers. OTLP and large batch bodies traverse the same
  proxy with a 5 MiB cap.

## 10. Extensibility boundaries

Kept intentionally thin, not implemented as speculative frameworks:

- **Storage / analytics**: queries and analytics are isolated in backend
  service modules. A future ClickHouse adapter can implement the same read
  models while PostgreSQL remains the control plane/ingestion journal. No
  ClickHouse in v0.1.1.
- **Run payload attachments**: `storage.py` protocol can later move inline
  media to S3-compatible object storage. v0.1.1 records omission metadata only.
- **Evaluation (v0.2)**: Dataset/Example/Experiment can reference runs by
  `(project_id, run_id)` and add tables without changing Run's core identity;
  Feedback already provides a run-linked evaluator signal. No eval tables are
  added prematurely.
- **Prompt/governance (v0.3)**: prompts/versions/rules can link to runs via
  metadata or future foreign keys; RBAC is intentionally org-role based now.
- **SDK protocol**: `data_format_version = "1"` is additive; breaking wire
  changes require v2 and SDK negotiation via `/meta`.

## 11. Testing and evidence

Testing is layered: backend unit/API/DB tests, SDK mock + real ingestion,
OTLP real exporter, frontend unit tests + browser acceptance, full-stack
end-to-end and restart persistence, backup/restore, security checks and
performance/reliability targets. This document describes the scope and known
limitations; detailed internal execution records and raw evidence are not
published. v0.1.1 adds: real local Ollama inference E2E, shared rate-limit/audit tests
(backend 241 total), >10k sustained load + worker SIGKILL recovery, encrypted
backup/tamper/wrong-key/restore tests on isolated Linux and Windows paths,
local TLS proxy validation, Linux/WSL deployment, Chromium/Firefox/WebKit
browser matrix, SBOM/dependency/license audit and CI gate validation. See
[SECURITY.md](../SECURITY.md), [CHANGELOG.md](../CHANGELOG.md) and
[release/v0.1.1/README.md](../release/v0.1.1/README.md) for the public claims,
verification bundle and release status. Remote GitHub Actions CI has not been
run for this release state; no independent third-party penetration test or
public CA/domain HTTPS validation has been completed.
