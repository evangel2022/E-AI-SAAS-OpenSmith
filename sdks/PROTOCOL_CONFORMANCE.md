# Cross-SDK Protocol Conformance — Python ↔ TypeScript

Both SDKs implement the normative contract in [`docs/API.md`](../docs/API.md) (`data_format_version: "1"`).
They emit the **same JSON wire shapes, the same IDs, the same statuses, and the same retry/terminal
semantics**. This document maps the shared wire contract to each SDK's ergonomic API and lists the
intentional (non-wire) differences.

- Python: [`sdks/python`](python/README.md) — `opensmith-sdk` / import `opensmith`
- TypeScript: [`sdks/typescript`](typescript/README.md) — `opensmith-sdk`
- Neither package is published to PyPI/npm in v0.1.1.

## 1. Shared wire contract

### Endpoints and headers

| Item | Value (identical in both) |
|---|---|
| Batch ingest | `POST {api_base}/runs/batch` |
| Feedback | `POST {api_base}/feedback` |
| API base | `base_url` (origin or `.../api/v1`); trailing `/api/v1` never doubled; path prefixes kept |
| Auth | `Authorization: Bearer <api_key>` |
| Content | `Content-Type: application/json`, `Accept: application/json` |
| User-Agent | `opensmith-python/0.1.1` / `opensmith-typescript/0.1.1` |
| Feedback idempotency | body `idempotency_key` **and** header `Idempotency-Key: <same value>` (body preferred by server) |
| Data format | `"data_format_version": "1"` at the batch envelope |

### Batch envelope

```json
{
  "data_format_version": "1",
  "batch_id": "<uuid v4 string>",
  "events": [ /* 1..batch_size events, FIFO order */ ]
}
```

`batch_id` is unique per batch attempt cycle and **reused on retries**; each event has a unique UUID
`event_id` preserved on retry. `batch_size` default 100, clamped to 500; batches are sent sequentially.

### Event ops

Identical construction order in both SDKs:

| Op | Shape | When |
|---|---|---|
| `create` | `{"op":"create","event_id":"<uuid>","run": RunCreate}` | Run enter / `create_run`/`createRun` |
| `update` | `{"op":"update","event_id":"<uuid>","run_id":"...","patch":{...}}` | `set_inputs`/`setInputs`, `add_event`/`addEvent`, explicit `update`/`update_run`/`updateRun` |
| `end` | `{"op":"end","event_id":"<uuid>","run_id":"...","end":{...}}` | Run exit / explicit `end`/`end_run`/`endRun` |

`RunCreate` (same fields both SDKs):

```json
{
  "id": "32 lowercase hex",
  "trace_id": "32 lowercase hex",
  "parent_run_id": "32 hex | null",
  "thread_id": "1-128 chars | null",
  "name": "support-agent",
  "run_type": "agent",
  "status": "running",
  "start_time": "2026-01-01T00:00:00.000Z",
  "inputs": {},
  "outputs": {},
  "metadata": {},
  "tags": [],
  "events": [],
  "source": "sdk",
  "model": "… (optional)",
  "provider": "… (optional)",
  "token_usage": {"input_tokens":0,"output_tokens":0,"total_tokens":0,"cached_tokens":0,"reasoning_tokens":0}
}
```

- `model`, `provider`, `token_usage`, `end_time`, `error` are omitted when not set (create). `inputs`
  defaults `{}`; `outputs` `{}`; `metadata` `{}`; `tags` `[]`; `events` `[]`; `source` `"sdk"`.
- `update.patch` field names: `name`, `status`, `start_time`, `end_time`, `inputs`, `outputs`,
  `error`, `metadata`, `tags`, `events`, `model`, `provider`, `token_usage`.
- `end` always includes `status`, `end_time`, `outputs`, `tags`; includes `metadata` when non-empty,
  `token_usage` (all five fields, normalized) when any usage was set, `events` when non-empty,
  `model`/`provider` when set, `error` when non-null. **`end` never includes `inputs`** — inputs are
  delivered via `update {inputs}` (create carries the initial snapshot).
- `set_inputs`/`setInputs` and `add_event`/`addEvent` emit `update` immediately while the run is
  active; `add_event`/`addEvent` also includes the same event (same `event_id`) in `end`, so a lost
  update is recovered and the backend de-duplicates by `event_id`.
- `update`/`updateRun` token usage and `end_run`/`endRun` token usage are sent **partial** (only the
  supplied keys) so the backend shallow-merges. Context-managed `end` sends the SDK's accumulated,
  normalized five-field snapshot.
- Run durations are **not** sent as a wire field; both SDKs send `start_time`/`end_time` and the
  backend derives `duration_ms`. `Run.duration_ms` / `Run.durationMs` are local convenience values.
- `error` on exception (both): `{"type": "<exception name>", "message": "<str(exc)>", "stack": "<formatted stack>"}`
  plus `"code"` when the exception exposes a string/number `.code`. Both re-raise the original error
  and set `status: "failed"`.

### IDs

| ID | Both SDKs |
|---|---|
| trace ID | 16 random bytes → 32 lowercase hex (`uuid4().hex` / `randomUUID()` without dashes); validated `^[0-9a-f]{32}$` |
| run ID | 32 lowercase hex (UUIDv4 without dashes); validated `^[A-Za-z0-9_-]{8,64}$` |
| thread ID | UUID string default (`str(uuid4())` / `randomUUID()`); validated `^[A-Za-z0-9_.:-]{1,128}$` |
| event ID | UUID string (`uuid4` / `randomUUID`) |
| batch ID | UUID string |
| feedback idempotency key | UUID string when omitted |

Default thread propagation: a trace generates a UUID thread when none is given; runs inherit the
trace's thread or the active run's thread; a top-level run outside a trace generates a UUID thread.
Explicit `null` (Python `thread_id=None`; TS `threadId: null`) sends `thread_id: null`.
Parent linking: omitted → active run in the same trace; explicit `None`/`null` → root; explicit ID →
that parent. Nested traces isolate parent context in both SDKs.

### Validation

Both reject early with a config error (`OpenSmithConfigError`; Python also subclasses `ValueError`):
unknown `run_type`/status values, invalid IDs, non-mapping metadata, non-string tags, negative/
non-integer token fields, unknown token-usage keys, invalid feedback (no score and no non-empty
comment, non-finite score, bad source/label/metadata/idempotency key), unknown patch fields.
Python accepts token fields in snake_case only; TS accepts camelCase **and** snake_case for token
usage/event inputs. Both accept camel/snake event time? (only `time`; event ID: Python `event_id`,
TS `eventId` or `event_id`).

## 2. Shared lifecycle and statuses

- Context-managed runs start `status: "running"`, end `"succeeded"`, or `"failed"` on exception.
- Explicit `run.end(...)` / `run.end(...)` and `end_run`/`endRun` accept only terminal statuses:
  `succeeded`, `failed`, `cancelled`, `interrupted`; `create_run`/`createRun` accepts
  `pending|running|succeeded|failed|cancelled|interrupted` and defaults to `running`.
- Status values on the wire are the same eight/three sets as `docs/API.md`; no SDK-specific statuses.
- `parent_run_id` is a logical reference only; child-before-parent arrival is supported by the backend.
- **Explicit lifecycle ordering (identical wire, backend-enforced per run):** both SDKs enqueue and
  send `create` → `update` → `end` FIFO per run. The backend serializes ingestion jobs per run by
  ingestion sequence (`last_job_seq`): a stale lower-sequence job cannot overwrite newer data (it
  only fills missing metadata/token keys and appends de-duplicated events), while higher-sequence
  late updates after `end` still apply per contract. Verified live against the clean v0.1.0 stack:
  a single batch `create → update(outputs={"partial": true}) → end(outputs={"final": true})` ends
  with stored `outputs == {"final": true}` in **both** SDK E2E runs (read-API verified). Both E2E
  scripts keep this explicit ordering probe (`update` with partial outputs, `end` with final
  outputs, plus metadata/token usage). Context-managed runs' live `update` ops carry only
  `inputs`/`events`, which `end` never includes; `end` carries the accumulated snapshot.

## 3. Feedback wire contract (both SDKs)

Request body (fields omitted when unset):

```json
{
  "run_id": "<run id>",
  "key": "quality",
  "score": 1,
  "comment": "helpful",
  "source": "programmatic",
  "created_by_label": "demo",
  "metadata": {},
  "idempotency_key": "<uuid>"
}
```

`key` defaults to `"quality"`; `source` defaults to `"programmatic"`; at least one of `score` (finite
number, `0` is valid) or non-empty `comment` is required; `project_id` is not sent (inferred from key).

Response envelope handled identically: `{"feedback": Feedback, "deduplicated": bool}` — 201/false on
first submit, 200/true on replay of the same idempotency key; both normalize a raw `Feedback` body to
`{feedback, deduplicated: false}`. If the response body is not JSON, both return an empty envelope
(`{feedback: {}, deduplicated: false}`; Python returns `{}` normalized).

Both SDKs **flush pending run events before POSTing feedback** and retry `404` with
`error.code == "run_not_found"` using bounded backoff and the same idempotency key:
default `feedback_not_found_retries` / `feedbackNotFoundRetries = 4` extra attempts (total 5), then
raise the original `OpenSmithAPIError` (404). Other 404 codes are terminal. Examples/E2E add an outer
bounded wait. Feedback retries use the same 429/5xx/network/timeout + `Retry-After` policy and count
in `metrics.retries`; feedback errors are raised/rejected to the caller (not `on_error`).

## 4. Retry, terminal and partial-success semantics (identical)

| Condition | Behaviour |
|---|---|
| Network/transport error, timeout | Retry whole batch (same `batch_id` + events), up to `max_retries` retries |
| HTTP `429`, `5xx` | Retry whole batch with backoff; `Retry-After` (seconds or HTTP-date, clamped `[0,60]` s) overrides the delay |
| HTTP `401`, `403`, `400`, `413`, `422`, other non-429 `4xx` | Terminal for that batch (no retry); events counted `rejected`; surfaced via `on_error`/`onError` + `last_error`/`lastError`; `OpenSmithAPIError` with `status_code`/`statusCode`, `code`, `details`; whole-batch failures expose `event_ids`/`eventIds` |
| Retry exhaustion | `OpenSmithRetryExhaustedError` (`attempts = 1 + max_retries`, `cause`/`lastError` = last error, `event_ids`/`eventIds`); events counted `rejected` |
| `202` with `accepted`/`rejected` | Events not in `rejected` are treated as accepted (accepted list informational). Terminal rejected item → `OpenSmithAPIError` (`status=202`, `code`, `event_id`, `op`, `run_id`, `index`, `details`) via `on_error`/`onError`; counted `rejected`. Retryable rejected item → re-queued at front alone with the same `event_id`, bounded by `max_retries`; counted `retries` per requeue |
| 2xx empty/non-JSON body | All batch events treated as accepted |
| `replayed: true` | Accepted/rejected lists handled as normal |
| JSON serialization failure | Terminal for the batch (`OpenSmithSerializationError`), no HTTP request, events counted `rejected`; not retried |
| Buffer full | New event dropped, `dropped_events`/`droppedEvents` incremented, `OpenSmithBufferFullError` via `on_error`/`onError` + `last_error`/`lastError` |
| `enabled: false` | No HTTP, no timer/thread; callbacks still run; metrics zero; feedback returns `None`/`null` |
| After `shutdown()` | New events dropped and counted; `feedback()` raises/rejects `OpenSmithError`; shutdown idempotent |

Retryable per-event codes (same set both): `retryable`, `retry_later`, `internal_error`, `server_error`,
`service_unavailable`, `unavailable`, `temporarily_unavailable`, `database_unavailable`, `not_ready`,
`rate_limited`, `too_many_requests`, `timeout`, `request_timeout`, `429`, `500`, `502`, `503`, `504`,
plus any code starting with `retry`.

Backoff (same formula; units differ): `min(base * 2**attempt, 60_000 ms / 60 s) * U(0.5, 1.0)`;
`max_retries`/`maxRetries` counts retries **after** the first attempt. `Retry-After` is clamped to 60 s.

Concurrency: both serialize sends (Python lock / TS promise chain) so background flush + concurrent
`flush()` calls never duplicate events; both drain FIFO and preserve per-run ordering. Python's
reporter is a daemon thread with `atexit`; TS uses an unref'd interval timer and requires
`flush()`/`shutdown()` before exit.

## 5. Option mapping

| Python (`OpenSmith(...)`) | TypeScript (`new OpenSmith({...})`) | Default |
|---|---|---|
| `base_url` | `baseUrl` | env `OPENSMITH_BASE_URL` |
| `api_key` | `apiKey` | env `OPENSMITH_API_KEY` |
| `timeout` (s) | `timeoutMs` (ms) | `10.0` s / `10000` ms |
| `batch_size` | `batchSize` | 100 (max 500) |
| `flush_interval` (s) | `flushIntervalMs` (ms) | `1.0` s / `1000` ms |
| `max_buffer_size` | `maxBufferSize` | 2000 |
| `max_retries` | `maxRetries` | 5 |
| `retry_base_delay` (s) | `retryBaseDelayMs` (ms) | `0.25` s / `250` ms |
| `enabled` | `enabled` | `True` / `true` |
| `on_error` | `onError` | `None` / undefined |
| `feedback_not_found_retries` | `feedbackNotFoundRetries` | 4 |
| `transport` (testing only, httpx) | — | — |

## 6. API mapping (wire fields are identical)

| Concept | Python | TypeScript |
|---|---|---|
| Client | `OpenSmith(base_url=..., api_key=...)` | `new OpenSmith({ baseUrl, apiKey })` |
| Trace | `with client.trace(name=..., thread_id=...) as t:` | `await client.trace({ name, threadId }, async (t) => { ... })` |
| Top-level run | `with client.run(name, run_type=...) as r:` | `await client.run({ name, runType }, async (r) => { ... })` |
| Nested run | `with trace.run(name, run_type=..., model=..., ...) as r:` / `with client.run(...)` | `await trace.run({ name, runType, model, ... }, async (r) => { ... })` |
| Inputs | `run.set_inputs(v)` | `run.setInputs(v)` |
| Outputs | `run.set_outputs(v)` | `run.setOutputs(v)` |
| Metadata | `run.set_metadata(m)`, `run.add_metadata(k, v)` / `add_metadata({...})` | `run.setMetadata(m)`, `run.addMetadata(k, v)` / `addMetadata({...})` |
| Tags | `run.set_tags([...])`, `run.add_tags(*tags)` | `run.setTags([...])`, `run.addTags(...tags)` |
| Token usage | `run.set_token_usage(input_tokens=..., output_tokens=..., ...)` / mapping | `run.setTokenUsage({ inputTokens, outputTokens, ... })` (camel or snake keys) |
| Model/provider | `run.set_model(model, provider=...)` | `run.setModel(model, provider?)` |
| Events | `run.add_event(name, attributes=None, time=None) -> event_id` | `run.addEvent(name, attributes?, time?) -> eventId` |
| Explicit run update | `run.update(patch=None, **fields)` (wire keys) | `run.update(patch)` (wire keys) |
| Explicit run end | `run.end(status="succeeded", *, outputs=..., error=...)` | `run.end(status?, { outputs?, error? })` |
| Explicit lifecycle | `client.create_run(...)`, `client.update_run(run_id, patch=None, **fields)`, `client.end_run(run_id, status="succeeded", ...)` | `client.createRun(options)`, `client.updateRun(runId, patch)`, `client.endRun(runId, status?, options?)` / `endRun(runId, options)` |
| Lifecycle return values | `create_run` → `{id, trace_id, thread_id, event_id}`; `update_run` → `{event_id, run_id}`; `end_run` → `{event_id, run_id, status}` | `createRun` → `{id, traceId, threadId, eventId}`; `updateRun` → `{eventId, runId}`; `endRun` → `{eventId, runId, status}` |
| Feedback | `client.feedback(run_id, key=None, score=None, comment=None, *, source="programmatic", created_by_label=None, metadata=None, idempotency_key=None)`; `run.feedback(...)` | `client.feedback(runId, key?, score?, comment?, options?)` or `client.feedback(runId, { key, score, comment, source, createdByLabel, metadata, idempotencyKey })`; `run.feedback(...)` |
| Flush / shutdown | `client.flush()`, `client.shutdown()`, `client.close()`, `with OpenSmith(...)` | `await client.flush()`, `await client.shutdown()` |
| Metrics | `client.metrics` → `{accepted, rejected, dropped_events, retries, batches_sent}`; `dropped_events`, `pending_events`, `last_error` | `client.metrics` → `{accepted, rejected, droppedEvents, retries, batchesSent}`; `droppedEvents`, `pendingEvents`, `lastError` |
| Default-client helpers | `use_client` (context manager + decorator), `get_client()`, module-level `trace`/`run`/`feedback` | Not provided (instantiate/pass the client; use `AsyncLocalStorage`-based trace context) |
| Custom transport (tests) | `transport=httpx.MockTransport(...)` | none (local HTTP mock server in tests) |
| Testing-only sleep hook | `client._sleep` | `client.sleep` (`@internal`, not in `.d.ts`) |

Error classes have the same names and hierarchy in both SDKs; field naming follows language
convention (`status_code`/`statusCode`, `event_id`/`eventId`, `event_ids`/`eventIds`,
`last_error`/`lastError`, `run_id`/`runId`). Python `details` is the parsed `error` object; TS
`details` likewise.

## 7. Intentional differences (non-wire)

1. **Ergonomics:** Python uses `with` context managers and snake_case keyword args; TS uses async
   callbacks and camelCase options (wire payloads remain snake_case). TS feedback supports positional
   and object forms; Python supports positional/keyword plus keyword-only extras.
2. **Token usage helper input:** Python accepts wire snake_case only; TS accepts camelCase or
   snake_case. Wire output is identical.
3. **Event helper input:** Python uses `event_id`; TS accepts `eventId` or `event_id`.
4. **Timing:** Python's reporter is a daemon thread + `atexit` weakref callback; TS uses an unref'd
   interval timer and has no `atexit` (explicit `flush()`/`shutdown()` required before exit). Both use
   a serialized send path and expose equivalent `flush()`/`shutdown()` semantics (TS async).
5. **Trace name:** Python `trace.name` becomes the default run name when `trace.run()` is called
   without a name; TS `RunOptions.name` is required (`trace.run({name: ...})`).
6. **`Run`/`Trace` constructors:** not part of the public API in either SDK (use the client factories).
7. **`on_error`/`onError` return value:** Python ignores it; TS also swallows rejected promises.
8. **Non-JSON 2xx feedback body:** Python returns `{}` (normalized to `{deduplicated: false}`? it
   returns `{}` only if body isn't an object; see code) vs TS always `{feedback: {}, deduplicated: false}`
   — this is an unspecified edge; backends return JSON.
9. **Testing hooks:** Python exposes a testing-only `transport` option and `_sleep`; TS uses a local
   HTTP server and an internal `sleep` method. Neither affects the wire.
10. **Python-only convenience:** `use_client`/`get_client`/module-level helpers; not mirrored in TS.
11. **No async Python client**; TS is inherently async. No TS `AsyncDisposable` integration in v0.1.0.

## 8. Verification

- Python: `cd sdks/python && python -m pytest` → 97 unit tests (96 with MockTransport + one real
  atexit subprocess/local-HTTP-server test) + 1 gated real-backend test (skipped without env).
- TypeScript: `cd sdks/typescript && npm test` → 91 tests (Vitest + local mock HTTP server);
  `npm run typecheck`; `npm run build` (ESM/CJS/d.ts); `npm pack` verified installable.
- Real backend: `sdks/python/scripts/e2e_python.py` and `sdks/typescript/scripts/e2e-real.ts` (run
  independently; both print trace/run/thread/batch/job/feedback IDs; optional read-API verification
  with `OPENSMITH_PROJECT_ID` + `OPENSMITH_SESSION_COOKIE`). Run them against your own stack to
  verify the mapping end to end. Raw internal test records are not published, and no results are
  fabricated here.
- Shared scenario coverage in both unit suites: normal ingestion, exception capture/re-raise, nested
  parents/threads, token/model/provider/metadata, batch splitting/ordering, auto flush (interval +
  batch size), flush/shutdown idempotency, network/timeout/429/5xx retries + Retry-After, exhaustion,
  401/403/400/413/422 terminal, partial success (terminal + retryable requeue), buffer overflow,
  feedback idempotency/404 wait/retry/terminal, disabled no-op, serialization failure, concurrency
  without duplicates/loss.
