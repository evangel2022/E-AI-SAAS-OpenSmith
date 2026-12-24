# OpenSmith v0.1.1 — API & Ingestion Protocol

This document is the normative contract for the OpenSmith HTTP API, the
Python/TypeScript SDK wire protocol, and OTLP ingestion. The implementation
targets data format version **`1`**. Breaking wire changes require a new
`data_format_version`.

**Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
pilot / private evaluation; public-release GO is **NO_GO** (independent
third-party penetration testing, public CA/domain HTTPS, remote CI and
legal/trademark approval are incomplete). See
[release/v0.1.1/README.md](../release/v0.1.1/README.md).

Base path: `/api/v1` (through the Web origin in Docker Compose, e.g.
`http://localhost:8080/api/v1` in the default local stack).

## 1. Authentication

Two independent credential types are used:

| Caller | Credential | Used for |
|---|---|---|
| Web user | HttpOnly session cookie `opensmith_session` + CSRF cookie/header | Web/API reads and management |
| Agent/SDK | Project-scoped API key (`osm_live_...`) | Run ingestion, OTLP, feedback |

API keys are **not** accepted as Web administrator credentials, and session
cookies are not required for ingestion. API keys are sent as
`Authorization: Bearer <key>` or `X-API-Key: <key>`.

### Session + CSRF

`POST /api/v1/auth/login` sets `opensmith_session` (HttpOnly, SameSite=Lax,
Path=/, Secure when configured) and `opensmith_csrf` (readable by the SPA,
SameSite=Lax). For every unsafe request (`POST`, `PATCH`, `PUT`, `DELETE`)
authenticated by cookie, the browser must send `X-CSRF-Token` equal to the
`opensmith_csrf` cookie. API-key-authenticated ingestion is exempt.

`GET /api/v1/auth/me` returns the current user and organization memberships.
`POST /api/v1/auth/logout`, `PATCH /api/v1/auth/me`, and
`POST /api/v1/auth/change-password` require the session cookie and CSRF token.

### Bootstrap

`POST /api/v1/auth/bootstrap` is available only while no user exists. It
creates the first user (instance administrator), an organization, and a
default workspace. Afterwards it returns `409 bootstrap_completed`. It does
not log the user in; call `/auth/login` next.

```json
{
  "email": "admin@example.com",
  "name": "Admin",
  "password": "at-least-10-characters",
  "organization_name": "Acme"
}
```

Passwords (v0.1.1): 10–200 characters, stored with salted `scrypt` (never
plaintext, never logged). The following lightweight rules apply to **new**
passwords (bootstrap, admin user creation, change-password):

- at least one non-whitespace character (a whitespace-only password is
  rejected);
- must not equal the account email (case-insensitive, surrounding whitespace
  ignored);
- change-password still requires the new password to differ from the current
  one and revokes every other session.

Existing accounts and hashes are never invalidated by a policy change, and
the legacy-compatible fixture password `admin-password-123` remains valid.
Residual limitations: there is no breached-password/blocklist check, no
composition or entropy meter, no password expiry/history, no MFA/SSO, and no
account lockout beyond the IP+email login throttle (§11). Operators should
enforce stronger rules at their identity layer if required.

### API keys

Full keys are shown exactly once at creation or rotation. Storage is SHA-256 of
the high-entropy key; only a prefix and last four characters are readable
later. Keys are scoped to one project and carry a `scopes` array; v0.1.0
defines `ingest` (runs, OTLP, feedback writes). Keys are revoked on rotation
or explicit revocation; revoked keys fail with `401 invalid_api_key`.

### Organizations and roles

Users belong to organizations through memberships with roles `owner`, `admin`,
or `member`. All members can read projects in their organization. `owner` and
`admin` can create/edit projects, manage API keys, delete project data, and
edit the organization. `member` is read-only. Project data is scoped by
`project_id`; a user without a membership in the owning organization receives
`404 project_not_found` (no existence leak). Instance administrators can
create users; they do not automatically gain project access.

## 2. Identifier rules

- **Trace ID**: 32 lowercase hexadecimal characters (128-bit). The SDK
  generates 16 random bytes. OTLP 16-byte trace IDs map directly.
- **Run ID**: 8–64 characters from `[A-Za-z0-9_-]`. SDKs use 32 lowercase hex
  (UUIDv4 without dashes). OTLP maps a span to
  `<trace_id>-<16-hex-span_id>` (`49` characters) to prevent cross-trace span
  ID collisions. The original OTel span ID is also preserved in
  `metadata.otlp.span_id`.
- **Thread ID**: 1–128 characters from `[A-Za-z0-9_.:-]`. Threads are
  lazily created by ingestion and are scoped to a project. SDKs default to
  UUID strings.
- **Feedback ID / internal IDs**: UUIDv4.
- **Idempotency keys**: run IDs for create; `event_id` per batch event; batch
  `batch_id`; feedback `idempotency_key`; OTLP `<trace_id>-<span_id>`.

## 3. Core data model

All timestamps are ISO-8601; the server stores UTC and serializes UTC with
`Z`. JSON fields accept any JSON value unless a narrower type is specified.

### 3.1 Token usage

```json
{
  "input_tokens": 0,
  "output_tokens": 0,
  "total_tokens": 0,
  "cached_tokens": 0,
  "reasoning_tokens": 0
}
```

All five fields are non-negative integers; omitted fields are `0` (except
`total_tokens`, which defaults to `input_tokens + output_tokens` when omitted).
`cached_tokens` is a subset of `input_tokens` and `reasoning_tokens` is a
subset of `output_tokens`; they are **not** added again when computing costs.
Values are reported usage, not independently measured by OpenSmith.

### 3.2 Cost estimate

Every run and aggregate carries a `cost_estimate` object:

```json
{
  "status": "estimated",
  "estimated_cost": 0.000021,
  "currency": "USD",
  "price_version": "opensmith-reference-2025-05-v1",
  "price_source": "OpenSmith bundled reference rates — not a vendor bill",
  "source_url": "https://openai.com/api/pricing/",
  "estimated_at": "2026-01-01T00:00:00Z",
  "basis": "reported tokens × bundled reference unit prices; estimate only",
  "reason": null,
  "pricing": {
    "input_price_per_million": 0.15,
    "output_price_per_million": 0.6,
    "cached_input_price_per_million": 0.075
  },
  "billable": {
    "uncached_input_tokens": 0,
    "cached_input_tokens": 0,
    "output_tokens": 0
  }
}
```

`status` is one of `estimated`, `unpriced`, or `not_applicable`.
For `unpriced`, `estimated_cost` is `null` and `reason` explains why (unknown
model, missing breakdown, no usage reported). OpenSmith never labels this
value as an actual provider bill; actual billed cost is external. Cost is
computed when a run is persisted/updated using the bundled reference table
(overridable via `OPENSMITH_PRICES_PATH`). USD only in v0.1.0.
`not_applicable` is reserved and not currently emitted: runs without usage or
without a known price are `unpriced`.

### 3.3 Run

```json
{
  "id": "4f6c...32hex",
  "project_id": "uuid",
  "trace_id": "32hex",
  "parent_run_id": null,
  "thread_id": "uuid-or-null",
  "name": "agent.run",
  "run_type": "agent",
  "status": "succeeded",
  "start_time": "2026-01-01T00:00:00Z",
  "end_time": "2026-01-01T00:00:01Z",
  "duration_ms": 1000.0,
  "inputs": {},
  "outputs": {},
  "error": null,
  "metadata": {},
  "tags": [],
  "events": [{"name": "step", "time": "2026-01-01T00:00:00.500Z", "attributes": {}}],
  "model": null,
  "provider": null,
  "token_usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0, "reasoning_tokens": 0},
  "cost_estimate": {"status": "unpriced", "estimated_cost": null},
  "source": "sdk",
  "created_at": "2026-01-01T00:00:01Z",
  "updated_at": "2026-01-01T00:00:01Z"
}
```

- `run_type`: `llm`, `tool`, `agent`, `chain`, `retriever`, `embedding`,
  `reranker`, `custom`.
- `status`: `pending`, `running`, `succeeded`, `failed`, `cancelled`,
  `interrupted`. Terminal statuses are the last four.
- `error`: `null` or an object such as
  `{"message": "...", "type": "...", "code": "...", "stack": "..."}`.
- `events`: append-only list; each event is
  `{"event_id": "optional-stable-id", "name": "...", "time": "ISO-8601", "attributes": {}}`.
  Duplicate `event_id` values are ignored on append.
- `source`: `sdk`, `api`, or `otlp`.
- Parent links are logical references without a hard self-FK so that a child
  can arrive before its parent. `parent_run_id` may temporarily point to a run
  not yet persisted; the Run tree resolves once both exist.

### 3.4 Trace

Trace is a first-class aggregate of runs and is recomputed as runs arrive:

- `start_time` = earliest run start (or the trace creation time);
- `end_time` = latest run end, **only when every run is terminal**, else null;
- `root_run_id` = earliest top-level run (`parent_run_id IS NULL`);
- `name` = root run name (fallback: `"Untitled trace"`);
- `status` = any non-terminal run → `running`; else any failed → `failed`;
  else any interrupted → `interrupted`; else any cancelled → `cancelled`;
  else `succeeded`;
- `tags` = union of run tags; `metadata` = derived summary (`root_run_name`,
  `models`, `sources`, `run_types`) — run metadata remains authoritative;
- `thread_id` = first non-null thread reported by a run;
- `run_count`, `models`, `run_types`, token totals and cost aggregates are
  computed at query time.

This recomputation is what supports child-before-parent and update-before-
create arrivals. Trace is read-only through the ingestion API; there is no
manual Trace write endpoint in v0.1.0.

### 3.5 Thread, Feedback, Project, API Key

```json
ThreadSummary: {
  "id": "string", "project_id": "uuid", "title": "string|null",
  "metadata": {}, "trace_count": 1, "run_count": 2,
  "last_activity_at": "ISO|null", "created_at": "ISO", "updated_at": "ISO"
}

Feedback: {
  "id": "uuid", "project_id": "uuid", "run_id": "run", "trace_id": "trace",
  "key": "quality", "score": 1, "comment": "helpful",
  "source": "user|human|programmatic",
  "created_by_user_id": "uuid|null", "created_by_label": "string|null",
  "metadata": {}, "created_at": "ISO"
}

Project: {
  "id": "uuid", "workspace_id": "uuid", "name": "Support Copilot",
  "slug": "support-copilot", "description": "",
  "status": "active|archived", "retention_days": null,
  "created_at": "ISO", "updated_at": "ISO"
}

ApiKey: {
  "id": "uuid", "project_id": "uuid", "name": "Production agent",
  "prefix": "osm_live_ab12cd34", "last4": "9f2a",
  "scopes": ["ingest"], "status": "active|revoked",
  "rotated_from_id": "uuid|null", "created_at": "ISO",
  "last_used_at": "ISO|null", "revoked_at": "ISO|null"
}
```

`ThreadSummary` also includes `thread_count` totals only in list responses.
Feedback `source`: web users submit `user` or `human`; API keys submit
`programmatic`. Thumbs-up = `score: 1`, thumbs-down = `score: -1`; any custom
key and numeric score is allowed. At least one of `score` or non-empty
`comment` is required. A feedback row is tied to a run (and its trace).
A cookie session that sends `source: "programmatic"` is rejected with
`403 forbidden` (web users cannot claim a programmatic source); API keys
always store `programmatic` and cannot claim `user`/`human`. If `source` is
omitted it defaults to `user` for a cookie session and `programmatic` for a
key.

Feedback is stored synchronously and therefore requires the run to be
persisted already; otherwise `POST /api/v1/feedback` returns
`404 run_not_found`. SDKs flush pending run events before submitting feedback
and retry a transient `run_not_found` a bounded number of times. The web
console submits feedback only for runs loaded from the API, so this is
immediate there.

## 4. Error envelope

Non-2xx JSON responses:

```json
{"error": {"code": "validation_error", "message": "human readable", "fields": {"email": "..."}}}
```

Common HTTP statuses: `400` malformed, `401` unauthenticated/invalid key,
`403` insufficient role/scope, `404` not found or not visible, `409` state
conflict (archived project, duplicate conflicting run), `413` payload too
large, `422` schema validation, `429` rate limited (`rate_limited`) or login
throttled (`login_throttled`), `500` internal,
`503` database unavailable.

Error codes include `unauthorized`, `invalid_api_key`, `api_key_scope`,
`forbidden`, `csrf_failed`, `project_not_found`, `project_archived`,
`run_not_found`, `run_conflict`, `invalid_transition`, `validation_error`,
`payload_too_large`, `unsupported_data_format_version`, `too_many_events`,
`bootstrap_completed`, `login_throttled`, `rate_limited`, `not_ready`.

`429` responses carry `Retry-After` (integer seconds, `>= 1`). Rate-limited
endpoints also carry `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and
`X-RateLimit-Reset` (Unix epoch seconds when the current window ends) on both
allowed and rejected responses; see §11.

## 5. Public endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/health` | Liveness: version + time |
| GET | `/api/v1/ready` | DB/migration check and worker heartbeat (503 if DB down) |
| GET | `/api/v1/meta` | `version`, `bootstrap_required`, supported OTLP transports/endpoint, data format version |
| POST | `/api/v1/auth/bootstrap` | First-run admin initialization |
| POST | `/api/v1/auth/login` | Set session + CSRF cookies |
| POST | `/api/v1/auth/logout` | Revoke session; clear cookies (CSRF) |
| GET | `/api/v1/auth/me` | Current user + memberships |
| PATCH | `/api/v1/auth/me` | Update display name (CSRF) |
| POST | `/api/v1/auth/change-password` | Change password; revoke other sessions (CSRF) |
| GET | `/api/v1/projects` | Projects visible to current user |
| POST | `/api/v1/projects` | Create project (owner/admin, CSRF) |
| GET | `/api/v1/projects/{project_id}` | Project detail (member) |
| PATCH | `/api/v1/projects/{project_id}` | Edit name/description/status/retention_days (owner/admin, CSRF) |
| GET | `/api/v1/projects/{project_id}/api-keys` | Key metadata list (owner/admin) |
| POST | `/api/v1/projects/{project_id}/api-keys` | Create key; full key shown once (owner/admin, CSRF) |
| POST | `/api/v1/projects/{project_id}/api-keys/{key_id}/rotate` | Rotate: revoke old + return new full key once (owner/admin, CSRF) |
| DELETE | `/api/v1/projects/{project_id}/api-keys/{key_id}` | Revoke key (owner/admin, CSRF) |
| GET | `/api/v1/traces` | Trace Explorer list + filters + pagination (member) |
| GET | `/api/v1/traces/{trace_id}?project_id=` | Trace, runs, feedback, thread |
| GET | `/api/v1/runs/{run_id}?project_id=` | Run + feedback |
| GET | `/api/v1/threads` | Thread list + pagination (member) |
| GET | `/api/v1/threads/{thread_id}?project_id=` | Thread, ordered traces/runs, feedback |
| GET | `/api/v1/feedback?project_id=&run_id=` | Feedback list (member) |
| DELETE | `/api/v1/feedback/{feedback_id}?project_id=` | Delete feedback (owner/admin, CSRF) |
| GET | `/api/v1/dashboard` | Real DB analytics for a time range/project |
| GET | `/api/v1/projects/{project_id}/export` | NDJSON streaming export (member) |
| DELETE | `/api/v1/projects/{project_id}/data?confirm=<slug>` | Delete all project trace data + queued jobs (owner/admin, CSRF) |
| GET | `/api/v1/organizations/{org_id}/members` | Member list (member) |
| PATCH | `/api/v1/organizations/{org_id}` | Rename organization (owner/admin, CSRF) |
| GET | `/api/v1/organizations/{org_id}/audit-events?limit=&offset=&action=` | Organization audit trail, newest first (owner/admin only; member 403, non-member 404) — see §12 |
| POST | `/api/v1/admin/users` | Instance admin creates a user + membership (CSRF) |

`GET /api/v1/me` is intentionally not used; use `/auth/me` and `/projects`.

### 5.1 Project selection

`project_id` is a query parameter. List/dashboard/threads allow omitting it,
which aggregates all projects accessible to the session user. Trace, run,
thread detail, feedback and export use `project_id` to resolve project-scoped
IDs; the Web client always supplies it. A `project_id` outside the caller's
organization is treated as `404`.

### 5.2 Trace Explorer (`GET /api/v1/traces`)

Query parameters:

- `project_id` (optional, UUID)
- `search` (optional): case-insensitive substring match against trace ID, root
  run name, any run name, thread ID, or tags
- `status`: `running|succeeded|failed|cancelled|interrupted`
- `model`: exact run model (case-insensitive) present in the trace
- `run_type`: one of the eight run types present in the trace
- `thread_id`: exact thread
- `from`, `to`: inclusive ISO-8601 start-time bounds on trace start
- `page` (default 1), `page_size` (default 25, max 100)

Response:

```json
{
  "items": [TraceSummary],
  "total": 42,
  "page": 1,
  "page_size": 25,
  "pages": 2
}
```

Newest traces first by `start_time DESC, id DESC`. `TraceSummary` includes
`duration_ms` (live elapsed time for running traces, null if no start),
`run_count`, `models`, `run_types`, normalized `token_usage` sums, and
`cost_estimate` aggregate:

```json
{
  "trace": { "...TraceSummary": true },
  "runs": [Run],
  "feedback": [Feedback],
  "thread": ThreadSummaryOrNull
}
```

Runs are ordered by `start_time ASC, created_at ASC, id ASC`. The Run tree is
built client-side from `parent_run_id`; runs whose parent is not in the set
are displayed as roots with a visible “orphan / parent not received” marker.

### 5.3 Threads

`GET /api/v1/threads?project_id=&search=&page=&page_size=` returns
`{items: [ThreadSummary], total, page, page_size, pages}` sorted by
`last_activity_at DESC`. `GET /threads/{id}` returns:

```json
{"thread": ThreadSummary, "traces": [TraceSummary], "runs": [Run], "feedback": [Feedback]}
```

`traces` ordered by `start_time ASC`; `runs` by start time; feedback for all
runs in the thread. Trace and run detail `feedback` lists exclude deleted
feedback.

### 5.4 Dashboard (`GET /api/v1/dashboard`)

Query: `project_id` optional; `range` = `24h` (default), `7d`, `30d`, `all`;
optional `from`/`to` ISO overrides (both must be supplied together; `to` must
be after `from`; custom range uses daily buckets, or weekly if > 90 days).
Time bounds are inclusive on `start_time`, UTC. `to` defaults to now.

Response:

```json
{
  "generated_at": "ISO",
  "project_id": "uuid|null",
  "range": {"preset": "7d", "from": "ISO", "to": "ISO", "bucket": "day"},
  "metrics": {
    "trace_count": 0, "run_count": 0, "terminal_run_count": 0,
    "success_rate": null, "error_rate": null, "running_run_count": 0,
    "avg_latency_ms": null, "p50_latency_ms": null, "p95_latency_ms": null,
    "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
    "cached_tokens": 0, "reasoning_tokens": 0,
    "estimated_cost_usd": 0.0, "priced_run_count": 0, "unpriced_run_count": 0
  },
  "trends": [{"bucket_start": "ISO", "trace_count": 0, "run_count": 0,
    "terminal_run_count": 0, "error_rate": null, "avg_latency_ms": null,
    "total_tokens": 0, "estimated_cost_usd": 0.0}],
  "models": [{"model": "gpt-4o-mini", "provider": "openai", "run_count": 1,
    "total_tokens": 100, "estimated_cost_usd": 0.0, "unpriced_run_count": 0}],
  "run_types": [{"run_type": "llm", "run_count": 1}],
  "latency_histogram": [{"le_ms": 100, "count": 0}, {"le_ms": 500, "count": 0}],
  "recent_runs": [Run],
  "data_quality": {
    "rates_basis": "succeeded and failed / terminal runs in range",
    "latency_basis": "terminal runs in range with start_time/end_time",
    "cost_basis": "sum of estimated_cost for priced runs; unpriced runs excluded and counted",
    "notes": ["..."]
  }
}
```

Definitions (also surfaced in `data_quality.notes`):

- Trace count: traces whose `start_time` is in range; Run count: runs whose
  `start_time` is in range. A trace can span beyond the window.
- Terminal = `succeeded|failed|cancelled|interrupted`. Success rate =
  succeeded/terminal; error rate = failed/terminal. Both null when terminal=0.
  Both are returned as fractions in `0..1` (the console formats them as
  percentages). Cancelled/interrupted runs are in the denominator, not
  counted as errors.
- Latency: `end_time - start_time` in ms over terminal runs only; average,
  percentile_cont(0.5), percentile_cont(0.95). Null when no terminal runs.
  Histogram buckets: 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000,
  plus a final overflow entry keyed by `le_ms: null` for >30s.
- Tokens/cost are summed over runs in range; unpriced runs are excluded from
  cost and counted in `unpriced_run_count`.
- Empty or missing data is shown as null/—, never fabricated as zero.

### 5.5 Export and deletion

`GET /api/v1/projects/{project_id}/export` streams `application/x-ndjson`,
one record per line: first `{"type":"export_meta", ...}`, then `trace`, `run`,
`thread`, and `feedback` records in deterministic order. No password hashes,
API-key hashes, or session tokens are exported. `Content-Disposition:
attachment; filename="opensmith-<slug>-<UTC timestamp>.ndjson"`.

`DELETE /api/v1/projects/{project_id}/data?confirm=<slug>` deletes the
project's traces (cascading runs + feedback), threads, `ingestion_jobs`, and
`ingestion_batches`, returning counts. It cancels queued ingestion; the Web
client requires typed confirmation. Data export and deletion are available
without a paid tier.

### 5.6 Retention

`PATCH /projects/{id}` accepts `retention_days` = integer `1..3650` or `null`
(keep forever). The Worker periodically deletes traces whose `start_time` is
older than the cutoff, cascades runs/feedback, removes threads with no
remaining traces, and removes old job/batch records. Retention is best-effort
maintenance (scan interval configurable) and is documented in DEPLOYMENT.md.
Queued jobs for deleted traces are not required for retention; this is
documented as an operational caveat.

## 6. Ingestion API

All run endpoints require a valid project-scoped API key with `ingest` scope.
An archived project rejects writes with `409 project_archived`.

### 6.1 Create Run

`POST /api/v1/runs` — body is the Run Create object:

```json
{
  "id": "optional; default generated 32hex",
  "trace_id": "optional; default generated 32hex",
  "parent_run_id": null,
  "thread_id": null,
  "name": "agent.run",
  "run_type": "agent",
  "status": "running",
  "start_time": "ISO-8601 (optional; default server now)",
  "end_time": null,
  "inputs": {}, "outputs": {}, "error": null,
  "metadata": {}, "tags": [], "events": [],
  "model": null, "provider": null,
  "token_usage": null,
  "source": "sdk"
}
```

Required: `name`, `run_type`. `id`/`trace_id` default to server-generated
UUIDv4 hex (clients normally supply IDs). `source` defaults to `sdk`.
`status` defaults to `running`. Terminal statuses may be sent on create
(atomic spans); `end_time` defaults to `start_time` for terminal creates if
omitted? No — if omitted the worker sets `end_time` to the run's `start_time`
when terminal at create, otherwise now for end events. Clients should send
`end_time`.

Response `202 Accepted`:

```json
{"accepted": true, "job_id": "uuid", "run_id": "...", "trace_id": "...", "status": "accepted"}
```

Acceptance means the event is durably enqueued; reads are eventually
consistent until the Worker persists it. Duplicate creates for the same run
ID are idempotent (first write wins; conflicting trace IDs are rejected in
the job outcome and logged as failed jobs).

### 6.2 Update Run

`PATCH /api/v1/runs/{run_id}` — body is a partial patch:

`name?`, `status?`, `start_time?`, `end_time?`, `inputs?`, `outputs?`,
`error?`, `metadata?`, `tags?`, `events?`, `model?`, `provider?`,
`token_usage?`.

Merge rules: `metadata` and `token_usage` are shallow-merged; `inputs`,
`outputs`, `error`, `tags`, `name`, `model`, `provider` are replaced when the
key is present; `events` are appended with `event_id` de-duplication.
`outputs` replaces the prior output snapshot (send the current partial output
snapshot). Status may move to a terminal state; terminal runs cannot return
to non-terminal (`invalid_transition` in job outcome). Events apply in
**enqueue order** (batch event order), not wall-clock completion order:
each job has a monotonic sequence; a lower-sequence event that finishes after
a newer event never overwrites newer outputs/name/tags/model/status/end time
(it may only fill missing metadata/token keys and append deduplicated events).
The **highest-sequence terminal status and end time win**; a higher-sequence
update after the run ended may still apply data fields (outputs, metadata,
token usage, events, etc.) without reopening the run. This converges under
concurrent Worker execution and satisfies late partial output updates.
Duplicate updates are therefore idempotent without reopening a run.

Response `202 Accepted`: `{"accepted": true, "job_id": "uuid", "run_id": "..."}`.
If the run has not yet been persisted, the event is still accepted and the
Worker retries until the create arrives (bounded retries).

### 6.3 End Run

`POST /api/v1/runs/{run_id}/end` — body may contain `end_time?`, `status?`
(default `succeeded`; must be terminal), and any of `outputs`, `error`,
`metadata`, `token_usage`, `events`, `tags`, `model`, `provider`.
Response `202 Accepted` like update. Ending an already-terminal run is
idempotent (a lower-sequence end cannot change the terminal status/end time;
a higher-sequence end keeps the first terminal status/end time while applying
its optional data fields in enqueue order).

### 6.4 Batch ingestion

`POST /api/v1/runs/batch`:

```json
{
  "data_format_version": "1",
  "batch_id": "uuid (optional; server generated)",
  "events": [
    {"op": "create", "event_id": "uuid", "run": {"id": "...", "trace_id": "...", "name": "agent.run", "run_type": "agent"}},
    {"op": "update", "event_id": "uuid", "run_id": "...", "patch": {"outputs": {"partial": true}}},
    {"op": "end", "event_id": "uuid", "run_id": "...", "end": {"status": "succeeded", "outputs": {}}}
  ]
}
```

Limits: at most 500 events, at most 1 MiB request body, each event payload
subject to the per-run payload limit (256 KiB by default). Batch version must
be `"1"` or the request fails `400 unsupported_data_format_version`. More than
500 events fails `400 too_many_events`; oversized bodies fail `413`.

Per-event validation is independent. The response is `202` when the batch
envelope is valid, even if some or all events are rejected:

```json
{
  "data_format_version": "1",
  "batch_id": "uuid",
  "replayed": false,
  "accepted": [{"index": 0, "event_id": "uuid", "op": "create", "run_id": "...", "job_id": "uuid"}],
  "rejected": [{"index": 1, "event_id": "uuid", "op": "update", "run_id": "...",
    "error": {"code": "validation_error", "message": "outputs exceeds payload limit", "field": "outputs"}}]
}
```

Same `batch_id` replay returns the stored response with `"replayed": true` and
does not enqueue new work. Same `event_id` within a project de-duplicates the
queued job; the existing job ID is returned. SDK retries use the same
`batch_id` and event IDs, so retries are safe.

### 6.5 Idempotency and delivery semantics

- The request transaction inserts durable job rows (`ingestion_jobs`) and
  records the batch response before returning `202`.
- Worker delivery is at-least-once; all run mutations are idempotent at the
  row level. Successful and duplicate jobs are marked `succeeded`; transient
  failures retry with exponential backoff and lease recovery; terminal
  failures move to `dead_letter` with `last_error` and attempt count.
- Parent/child and update-before-create out-of-order arrivals are supported
  through logical parent references + the Worker's bounded retry for missing
  runs. A child can create its trace; a parent arriving later becomes root on
  recomputation.
- `GET /api/v1/ready` exposes Worker heartbeat. `ingestion_jobs` is not
  exposed over HTTP; job outcomes are visible through the run/trace state and
  Worker logs. Dead-letter jobs are inspectable via SQL (documented in
  DEPLOYMENT.md).

Payload size limits, redaction, truncation, and inline media omission are
applied before jobs are written. See §8.

## 7. OTLP ingestion

### 7.1 Transport and endpoint

- **Supported**: OTLP/HTTP with protobuf (`application/x-protobuf`) and JSON
  (`application/json`), traces signal only. `Content-Encoding: gzip` accepted.
- **Endpoint**: `POST /api/v1/otlp/v1/traces`
- **Auth headers**: `Authorization: Bearer <api_key>` or `X-API-Key`.
- **Not supported**: gRPC OTLP, OTLP metrics, OTLP logs. Requests to other
  signals return 404. This is not a claim of full OpenTelemetry compatibility.
- Standard OTel HTTP exporter configuration:
  `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:<web-port>/api/v1/otlp`
  (exporter appends `/v1/traces`) and
  `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <key>`.
  `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`.

Success (`200`): protobuf `ExportTraceServiceResponse` for protobuf requests;
JSON `{}` (or `{"partialSuccess": {...}}` when some spans are rejected for
mapping/limits reasons). Invalid protobuf/JSON or missing spans → `400`.
Durable enqueue failure → `503` (exporter retries).

### 7.2 Mapping

- Trace ID: 16-byte OTel trace ID → 32 hex. All-zero/invalid IDs are rejected.
- Run ID: `<trace_id>-<span_id hex>`; `metadata.otlp.span_id` preserves the
  original 16-hex span ID. Parent: parent span ID → same composite ID (or
  null for zero parent). Parent context is preserved even if the parent span
  is in another batch or arrives later.
- Span kind: mapped to `metadata.otlp.span_kind`
  (`INTERNAL|SERVER|CLIENT|PRODUCER|CONSUMER`) and used as a fallback to infer
  `run_type`.
- Run type mapping (first match): `gen_ai.operation.name` (`chat`,
  `text_completion`, `generate_content` → `llm`; `embeddings` → `embedding`;
  `execute_tool` → `tool`; `invoke_agent` → `agent`); `openinference.span.kind`
  (`LLM` → `llm`, `TOOL` → `tool`, `AGENT` → `agent`, `CHAIN` → `chain`,
  `RETRIEVER` → `retriever`, `EMBEDDING` → `embedding`, `RERANKER` → `reranker`);
  `db.system` / `http.*` → `tool`; otherwise `custom` (CLIENT/SERVER map to
  `tool`, PRODUCER/CONSUMER to `custom`, INTERNAL to `chain`).
- Status: OTel `STATUS_CODE_ERROR` → `failed`; `OK` or `UNSET` for a completed
  span → `succeeded`; `error` is populated from status message and/or the
  first exception event (`{message, type, stack}`).
- Times: start/end Unix nanoseconds → UTC timestamps. Events preserve `name`,
  event time, and converted attributes; exception events are also retained
  raw in events.
- Attributes: all span attributes are preserved in
  `metadata.otlp.attributes` after redaction. Resource attributes are
  preserved in `metadata.otlp.resource`; scope name/version in
  `metadata.otlp.scope`. Attributes are converted to JSON-safe values (bytes
  become `{"$bytes_base64": "..."}`).
- Inputs/outputs: selected GenAI/content attributes are lifted for display:
  `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.prompt`,
  `gen_ai.completion`, `gen_ai.content.prompt`, `gen_ai.content.completion`,
  `input.value`, `output.value`, `input.mime_type`, `output.mime_type`.
  Everything else remains in `metadata.otlp.attributes`.
- Thread: first non-empty of `opensmith.thread_id`, `session.id`,
  `gen_ai.conversation.id` → thread ID (sanitized to allowed chars; invalid
  values are ignored and noted in metadata).
- Model/provider: `gen_ai.response.model` or `gen_ai.request.model`;
  `gen_ai.provider.name` or `gen_ai.system`.
- Token usage (reported by OTel instrumentation):
  `gen_ai.usage.input_tokens` / `gen_ai.usage.prompt_tokens`,
  `gen_ai.usage.output_tokens` / `gen_ai.usage.completion_tokens`,
  `gen_ai.usage.cache_read.input_tokens` or `gen_ai.usage.cached_tokens`,
  `gen_ai.usage.reasoning.output_tokens` or `gen_ai.usage.reasoning_tokens`.
  `total_tokens` is computed when absent. OTel metrics and separate GenAI
  events are not ingested in v0.1.0.
- Deduplication: deterministic run ID + deterministic event/job idempotency
  key (`otlp:<trace_id>-<span_id>`); re-exporting the same batch is idempotent.
- Span limits: default OTLP request body limit 4 MiB
  (`OPENSMITH_OTLP_MAX_BODY_BYTES`); per-span payload subject to the same
  redaction/truncation/size limits as SDK runs. Oversized/invalid spans are
  reported in `partialSuccess.rejectedSpans` and `errorMessage`; valid spans
  still enqueue. Spans with an unsupported/missing trace ID are rejected.

The implementation mapping is defined by this contract and the receiver code
under `backend/`; public tests live under `tests/`. Raw internal test evidence
is not published. No compatibility claim is made beyond the above.

## 8. Payload safety, redaction, and limits

- Default per-run JSON payload limit: `OPENSMITH_MAX_PAYLOAD_BYTES=262144`
  (sum of inputs, outputs, error, metadata, events, tags, and token fields
  after serialization). Exceeding it rejects the event with
  `payload_too_large` (ingestion API) or counts it in OTLP partial success.
- Default request body limits: batch 1 MiB, single run 512 KiB, OTLP 4 MiB,
  feedback 64 KiB. Nginx also enforces a 5 MiB request cap.
- Sensitive-key redaction applies recursively to inputs, outputs, error,
  metadata, and event attributes before persistence/enqueue. Key matching is
  case-insensitive and token-boundary aware (`userPassword`, `x-api-key`,
  `phoneNumber` and similar variants match) for keys such as `password`,
  `passwd`, `secret`, `secret_key`, `api_key`, `apikey`, `x-api-key`,
  `api-key`, `authorization`, `proxy-authorization`, `bearer`, `jwt`,
  `cookie`, `set-cookie`, `access_token`, `refresh_token`, `id_token`,
  `client_secret`, `private_key`, `credit_card`, `card_number`, `cvv`, `ssn`,
  `national_id`, `date_of_birth`, `iban`, `bank_account`, `session_token`,
  `auth_token`, plus the credential-bearing configuration names
  `database_url`, `connection_string`, and `dsn`, and the common PII field
  names `email`, `phone`, `phone_number`, and `address`. Matched values become
  `"[REDACTED]"`. Additional keys can be configured with
  `OPENSMITH_REDACT_KEYS` (comma-separated).
- **Not a full DLP engine.** Redaction is *field-name based*: secrets or PII
  that appear inside free-text values (prompts, outputs, error messages,
  stack traces, URLs) or under an unrecognised key name are **not** detected
  and will be stored/exported as-is. Prefix matching also means names such as
  `email_template` or `jwt_algorithm` are redacted. Operators handling
  regulated data must minimise payloads at the SDK/source and apply their own
  DLP and retention controls; never rely on this layer as the only control.
- Token-usage keys (`token_usage`, `tokens`, `token_count`, `input_tokens`,
  `output_tokens`, `total_tokens`, `cached_tokens`, `reasoning_tokens`,
  `prompt_tokens`, `completion_tokens`, `max_tokens`,
  `max_completion_tokens`) are never redacted, and `token_usage` is not part
  of the key/value redaction fields; run-level token accounting is unaffected.
- Inline media (`data:` URIs and base64 blobs larger than 4096 characters) is
  replaced with an omission marker recording MIME type and estimated byte
  size; v0.1.0 does not store object bodies. A future object-store interface
  is reserved in `backend/app/storage.py`; there is no external upload by
  default.
- Long strings (> `OPENSMITH_MAX_STRING_CHARS`, default 65536) are truncated
  with a `"[truncated: N characters omitted]"` marker. The truncation is
  visible in the stored data; no hidden metadata is lost silently.
- Logs never contain full API keys, session tokens, passwords, or raw
  payloads. Error responses never echo credentials.

## 9. SDK protocol requirements (both SDKs)

- Same JSON wire protocol and `data_format_version: "1"`.
- Client configuration: `base_url`, `api_key`, optional `timeout` (default
  10 s), `batch_size` (default 100, max 500), `flush_interval` (default 1 s),
  `max_buffer_size` (default 2000; bounded), `max_retries` (default 5),
  `retry_base_delay` (default 0.25 s), `enabled` (default true).
- Each run API generates IDs; context managers auto-record start/end times,
  exceptions, input/output, token usage, model/provider, tags, metadata, and
  thread ID. Nested contexts establish `parent_run_id`.
- `flush()` synchronously drains buffered events with retry/backoff until
  empty or terminal failure; `shutdown()` flushes, stops background threads,
  and is idempotent. Buffer is bounded: on overflow, new events are dropped
  and counted (`dropped_events`), never unbounded memory. Network failures
  retry; 4xx validation/rejected events are not retried indefinitely;
  `401/403` are treated as terminal for the batch. Partial success is honored:
  accepted events are removed, rejected items are surfaced via
  `on_error`/last errors and not retried unless retryable (`429`, `5xx`,
  network, timeout).
- Flush can be called concurrently with producers; shutdown must be safe
  after fork? not required. Async reporting uses a background thread/timer in
  Python and flush timer in TypeScript, not blocking the caller.
- Feedback: Python and TypeScript SDKs provide `feedback(run_id, ...)` with
  idempotency key and retry; payload goes to `POST /api/v1/feedback`.
- Errors are typed SDK errors with status/code; do not log API keys.

## 10. Configuration and versioning

`GET /api/v1/meta` exposes `version: "0.1.1"` and `data_format_version: "1"`.
The wire format is additive within v1 (new optional fields) and breaking
changes require v2. SDKs reject unsupported server major data format versions
when reported by `/meta`; v0.1.1 sends `"1"`.

Environment variables are documented in `.env.example` and
`docs/DEPLOYMENT.md`.

v0.1.1 adds `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` (default 6000),
`OPENSMITH_RATE_LIMIT_OTLP_PER_MINUTE` (default 1200),
`OPENSMITH_RATE_LIMIT_FEEDBACK_PER_MINUTE` (default 600),
`OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` (default 1200),
`OPENSMITH_RATE_LIMIT_EXPORT_PER_MINUTE` (default 60),
`OPENSMITH_TRUST_PROXY_HEADERS` (default `true`), in addition to the existing
`OPENSMITH_LOGIN_MAX_ATTEMPTS` (default 10) and
`OPENSMITH_LOGIN_WINDOW_SECONDS` (default 300). See §11.

## 11. Rate limiting (v0.1.1)

Limits are enforced by the API against PostgreSQL (`rate_limit_buckets`,
migration `0002_security_hardening`), not process memory. They are therefore
shared by every API instance and survive API restarts/redeploys; a reconnect,
new session or new browser does not reset a bucket. The counter update is a
single atomic `INSERT ... ON CONFLICT DO UPDATE`, so concurrent requests
cannot lose increments. Windows are fixed: the window starts at the first
request in that bucket, so `Retry-After` is never larger than the window.
(Fixed windows allow at most a ~2x burst across a window boundary; this is a
known trade-off.)

| Scope | Bucket key | Endpoints | Setting (default) | Window |
|---|---|---|---|---|
| Login failures | `login:<client-ip>:<sha256(email)[:32]>` | `POST /auth/login` | `OPENSMITH_LOGIN_MAX_ATTEMPTS` (10) / `OPENSMITH_LOGIN_WINDOW_SECONDS` (300 s) | 300 s |
| Ingestion (per API key) | `ingest:api_key:<key-id>` | `POST /runs`, `PATCH /runs/{id}`, `POST /runs/{id}/end`, `POST /runs/batch` | `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` (6000) | 60 s |
| OTLP (per API key) | `otlp:api_key:<key-id>` | `POST /otlp/v1/traces` | `OPENSMITH_RATE_LIMIT_OTLP_PER_MINUTE` (1200) | 60 s |
| Feedback submit | `feedback:api_key:<key-id>` or `feedback:user:<user-id>` | `POST /feedback` | `OPENSMITH_RATE_LIMIT_FEEDBACK_PER_MINUTE` (600) | 60 s |
| Dashboard / read queries (per user) | `query:user:<user-id>` | `GET /dashboard`, `/traces`, `/traces/{id}`, `/runs/{id}`, `/threads`, `/threads/{id}`, `/feedback`, `/organizations/{org_id}/audit-events` | `OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` (1200) | 60 s |
| Export (per user) | `export:user:<user-id>` | `GET /projects/{project_id}/export` | `OPENSMITH_RATE_LIMIT_EXPORT_PER_MINUTE` (60) | 60 s |

**Login semantics.** Every login *attempt* increments the `(client-ip,
normalised-email)` bucket before the password is verified. After
`OPENSMITH_LOGIN_MAX_ATTEMPTS` failures, the next and all subsequent attempts
in the window receive `429 login_throttled` with `Retry-After` — even with the
correct password. Other accounts and other client IPs are unaffected. A
successful login deletes only that bucket, so normal repeated successful
logins never accumulate toward the threshold. Email matching is
case-insensitive; the email is stored only as a truncated SHA-256 digest in
the bucket key.

**Client IP / trusted-proxy caveat.** With `OPENSMITH_TRUST_PROXY_HEADERS=true`
(default, matching the shipped nginx edge) the login/audit IP is the first
non-empty of `X-Real-IP`, the first hop of `X-Forwarded-For`, then the socket
peer. The shipped nginx sets `X-Real-IP $remote_addr`, which overwrites
client-supplied values. **If the API port is exposed directly, clients can
spoof these headers to evade login throttling** — set
`OPENSMITH_TRUST_PROXY_HEADERS=false` in that deployment (then the socket
peer is used) and/or firewall the API port. Audit `ip` fields inherit the
same trust assumption.

**Responses.** Rejected requests return `429` with
`{"error": {"code": "rate_limited", ...}}` (or `login_throttled` for login)
and `Retry-After: <seconds>`. Rate-limited endpoints include
`X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` (epoch
seconds) on allowed responses too. A rate-limited request is counted once;
requests rejected before the quota check (missing/invalid credentials, wrong
scope, CSRF failure) do not consume an API-key/user quota; body or query
validation failures evaluated *after* the quota dependency may still consume
one unit (login attempts are counted before password verification by design).
The API does not add `RateLimit-*` headers to
non-limited endpoints. Note: the API's ingest quota (6000/min per key) is far
above the SDK's own `max_buffer_size`/batch behaviour; a 10,000-run burst in
20 batches uses 20 requests and is not throttled.

Expired buckets are removed opportunistically in bounded batches (at most 500
rows per minute per API process; retention 24 h or `2 x window`, whichever is
larger) so the table cannot grow without bound. A bucket's window can also be
reset by deleting its row at window expiry on the next request.

## 12. Audit trail (v0.1.1)

Security-relevant actions are appended to `audit_events` in the same
transaction as the mutation. Each audit insert runs in a SAVEPOINT: if the
audit write alone fails it is logged and swallowed, so the core mutation still
commits (the audit trail is best-effort at the storage layer, not a
replacement for database backups). Rows are never updated or deleted by the
application; foreign keys use `ON DELETE SET NULL` so security history
survives organisation/user deletion.

Columns: `id` (bigint identity), `organization_id` (nullable), `actor_user_id`
(nullable), `actor_type` (`user|api_key|system|anonymous`), `action`,
`target_type`, `target_id`, `ip`, `metadata` (JSONB), `created_at`.

Recorded actions (exact `action` values):

| Action | Trigger | Actor |
|---|---|---|
| `bootstrap` | first-run admin/organization/workspace created | new user |
| `login_success` / `login_failure` / `login_throttled` | `POST /auth/login` | user if the email exists, else `anonymous` |
| `logout` | `POST /auth/logout` | user |
| `password_change` | `POST /auth/change-password` (metadata: `other_sessions_revoked`) | user |
| `project_create` / `project_update` | project create / edit | user |
| `api_key_create` / `api_key_rotate` / `api_key_revoke` | API key lifecycle | user |
| `project_data_delete` | `DELETE /projects/{id}/data` | user |
| `org_rename` | `PATCH /organizations/{id}` | user |
| `admin_user_create` | `POST /admin/users` | user |
| `feedback_delete` | `DELETE /feedback/{id}` | user |

Audit rows never contain passwords, password hashes, session/CSRF tokens, or
full API keys; API-key events record only `prefix`, `last4`, `name`, `scopes`
and IDs. Login events record the normalised email (admin-only trail) and, for
known accounts, are attributed to the user's earliest organisation so org
owners/admins can see them. Events for unknown emails (or users with no
membership) keep `organization_id = NULL` and are not returned by the
org-scoped endpoint.

`GET /api/v1/organizations/{org_id}/audit-events`

- Auth: session cookie. **Owner or admin only**; `member` → `403 forbidden`,
  a user without membership in the organisation → `404
  organization_not_found` (no existence leak), malformed org id → 404.
- Query: `limit` (1–200, default 50), `offset` (>= 0, default 0), `action`
  (exact action filter, optional; unknown values yield an empty page).
- Ordering: newest first (`created_at DESC, id DESC`, deterministic).
- Response:

```json
{
  "items": [
    {
      "id": 42,
      "organization_id": "…",
      "actor_user_id": "…",
      "actor_type": "user",
      "action": "project_update",
      "target_type": "project",
      "target_id": "…",
      "ip": "203.0.113.10",
      "metadata": {"fields": ["name"], "name": "Support Copilot", "status": "active"},
      "created_at": "2026-12-24T10:00:00.000000Z"
    }
  ],
  "limit": 50,
  "offset": 0,
  "total": 1,
  "has_more": false
}
```

Only rows whose `organization_id` matches the path are returned. `metadata`
is event-specific, size-bounded, and passes through a defensive secret-key
guard (only `email` is allowed through the redaction guard as non-secret
PII). The endpoint itself consumes one unit of the caller's per-user query
quota (§11). Audit retention/purging is not implemented in v0.1.1; operators
should apply their own retention policy to `audit_events`.
