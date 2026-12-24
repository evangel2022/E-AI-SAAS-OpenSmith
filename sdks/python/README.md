# opensmith-sdk — Python SDK

Python SDK for **OpenSmith v0.1.0** — trace LLM / agent runs to an OpenSmith backend.
It implements the wire contract in [`docs/API.md`](../../docs/API.md)
(`data_format_version: "1"`): batch run ingestion (`create` / `update` / `end`),
bounded async buffering, retries, feedback, and graceful flush/shutdown.

> **Not published to PyPI in v0.1.0.** Install from this repository only. The distribution name
> `opensmith-sdk` is reserved for OpenSmith; the import package is `opensmith` (never install the
> unrelated bare `opensmith` PyPI project for this SDK). TypeScript parity lives in
> [`sdks/typescript`](../typescript/README.md); see [`sdks/PROTOCOL_CONFORMANCE.md`](../PROTOCOL_CONFORMANCE.md).

- Python **>= 3.10**
- Runtime dependency: `httpx>=0.24,<1` (no vendor AI SDKs, no transitive telemetry)
- License: Apache-2.0 (see [LICENSE](LICENSE))

## Install

From the repository root (editable, recommended for v0.1.0):

```powershell
python -m pip install -e sdks/python
# with test tooling:
python -m pip install -e "sdks/python[dev]"
```

Building a wheel/sdist locally (`pip install build && python -m build sdks/python`) also works; the
package is **not** published. Check the import:

```python
import opensmith
print(opensmith.__version__)  # 0.1.0
```

## Quick start

```python
import opensmith
from opensmith import OpenSmith

client = OpenSmith(
    base_url="http://127.0.0.1:18080",   # web origin, or an already-suffixed .../api/v1 URL
    api_key="osm_live_...",              # project-scoped API key with the ingest scope
)

with client.trace("support-turn", thread_id="thread-42") as trace:
    with trace.run(
        "support-agent",
        run_type="agent",
        inputs={"question": "Where is my order?"},
        model="gpt-4o-mini",
        provider="openai",
    ) as agent:
        agent.add_event("agent.started", {"channel": "web"})

        with trace.run("llm.draft", run_type="llm", model="gpt-4o-mini", provider="openai") as llm:
            llm.set_inputs({"messages": [{"role": "user", "content": "Where is my order?"}]})
            # ... call your model here ...
            llm.set_outputs({"text": "It ships today."})
            llm.set_token_usage(input_tokens=120, output_tokens=48, cached_tokens=32)

        with trace.run("lookup_order", run_type="tool", inputs={"order_id": "A-1001"}) as tool:
            try:
                # ... call your tool here ...
                raise RuntimeError("simulated tool outage")
            except RuntimeError:
                # The tool run is captured as failed with type/message/stack; the parent
                # agent can catch the exception and continue (it will still succeed).
                pass

        agent.set_outputs({"answer": "It ships today.", "degraded": True})

# Flush then submit feedback for the root run. feedback() flushes pending events itself,
# so an explicit flush is optional but recommended before reading results.
client.flush()
client.feedback(agent.id, "quality", score=1, comment="helpful")
client.shutdown()          # flushes, stops the reporter thread, closes HTTP; idempotent
```

`OpenSmith(...)` also works as a context manager (`with OpenSmith(...) as client:` calls
`shutdown()` on exit). `client.close()` is an alias for `shutdown()`.

A realistic, clearly-marked **simulated** support-agent example (nested
agent/retriever/tool/llm runs, two turns on one thread, one handled tool error, feedback) is in
[`examples/python/agent_demo.py`](../../examples/python/agent_demo.py). Its steps include
**explicitly simulated local sleeps** so run durations / latency charts are meaningful by default
(retriever ≈30 ms, tool ≈40 ms, mock LLM ≈120–150 ms at the default 80 ms base; labelled
`metadata.simulated_latency_ms`); set `OPENSMITH_DEMO_DELAY_MS=0` to disable them. They are not
network or model time, and no unit test sleeps.

## Configuration

| Option | Default | Meaning |
|---|---|---|
| `base_url` | env `OPENSMITH_BASE_URL` | Web origin (`http://host:18080`) or API base (`http://host:18080/api/v1`). A trailing `/api/v1` is never doubled; a path prefix is kept. Required when enabled. |
| `api_key` | env `OPENSMITH_API_KEY` | Project-scoped `osm_live_...` key, sent as `Authorization: Bearer`. Required when enabled. Never appears in repr/logs/errors. |
| `timeout` | `10.0` s | Per-request timeout. |
| `batch_size` | `100` | Max events per batch; values above `500` are clamped to `500` (server limit). |
| `flush_interval` | `1.0` s | Background flush interval. Reaching `batch_size` wakes the reporter immediately. |
| `max_buffer_size` | `2000` | Bounded in-memory event queue. When full, **new** events are dropped and counted in `metrics["dropped_events"]`; memory never grows unbounded. |
| `max_retries` | `5` | Retries **after** the first attempt (total attempts = `1 + max_retries`). `0` disables retries. |
| `retry_base_delay` | `0.25` s | Exponential backoff base: `min(base * 2**attempt, 60s) * U(0.5, 1.0)` jitter. |
| `enabled` | `True` | `False` makes the client a safe no-op: setters/context managers still run, **no HTTP and no threads**, `metrics` stay zero, `feedback()` returns `None`. |
| `on_error` | `None` | `Callable[[OpenSmithError], Any]` receiving typed background errors (buffer full, terminal batch failure, rejected event, ...). Exceptions raised by the callback are swallowed. |
| `feedback_not_found_retries` | `4` | Extra attempts when feedback gets `404 run_not_found` while the worker persists the run (bounded backoff, same idempotency key). Total feedback 404 attempts = `1 + this`. |
| `transport` | `None` | Advanced/testing only: an `httpx.BaseTransport` (e.g. `httpx.MockTransport`). |

The API key may also be provided via the environment. Invalid configuration raises
`OpenSmithConfigError`.

## Tracing API

### `client.trace(name=None, *, trace_id=None, thread_id=None) -> Trace`

Returns a context manager that groups runs under one trace and one thread.

- `trace.trace_id` (alias `trace.id`): 32 lowercase hex; generated when omitted.
- `trace.thread_id`: 1–128 chars of `[A-Za-z0-9_.:-]`; a UUID string is generated when omitted.
- `trace.run(name=None, run_type="agent", **run_options)` creates a nested `Run` for this trace.
- `trace.flush()` / `trace.feedback(run_id, ...)` delegate to the client.

Traces are **not** written directly (there is no trace write endpoint in v0.1.0); the backend
derives the trace aggregate from runs. `trace.name` is used as the default `name` for
`trace.run()` when the run name is omitted.

### `client.run(name, run_type="custom", **options) -> Run`

Use as `with client.run(...) as run:`. Inside an active `trace`, the run joins that trace/thread
and auto-links `parent_run_id` to the currently active run. Outside a trace a fresh 32-hex trace ID
and a UUID thread are generated (or pass `trace_id` / `thread_id` explicitly). A nested trace
(`with client.trace(...)` inside a run) starts isolated: its runs have no parent from the outer
trace, and the outer run context is restored afterwards.

`Run` options (also accepted by `trace.run(...)`):

| Option | Meaning |
|---|---|
| `name` | Required non-empty run name. |
| `run_type` | `llm`, `tool`, `agent`, `chain`, `retriever`, `embedding`, `reranker`, `custom` (default `custom`). |
| `run_id` / `trace_id` | Optional explicit IDs (validated). Generated 32-hex otherwise. |
| `parent_run_id` | Omit to auto-link to the active run; pass `None` to force a root run; pass an ID to link explicitly. |
| `thread_id` | Omit to inherit the trace/active run or generate a UUID; pass `None` to send `null`. |
| `inputs`, `outputs`, `metadata`, `tags`, `events`, `model`, `provider`, `token_usage`, `start_time` | Initial snapshots / values. |

Methods on `Run` (all return `self` where sensible; all raise `OpenSmithError` after the run ended):

| Method | Wire behaviour |
|---|---|
| `set_inputs(inputs)` | Replaces the inputs snapshot and **immediately** sends an `update` op `{"inputs": ...}` (the `end` op cannot carry inputs). |
| `set_outputs(outputs)` | Replaces the outputs snapshot; sent in the final `end` op. |
| `set_metadata(mapping)` | Shallow-merges metadata keys; the merged snapshot is sent in `end`. |
| `add_metadata(key, value)` / `add_metadata({"k": v})` | Adds one/several keys. |
| `set_tags(tags)` / `add_tags(*tags)` | Replace / append tags. |
| `set_token_usage(input_tokens=..., output_tokens=..., total_tokens=..., cached_tokens=..., reasoning_tokens=...)` | Accepts keyword args and/or a mapping. Values are non-negative ints; `total_tokens` defaults to `input_tokens + output_tokens`. Sent normalized (all five fields) in `end`. |
| `set_model(model, provider=...)` | Sets model and (optionally) provider. |
| `add_event(name, attributes=None, time=None) -> event_id` | Appends an event and **immediately** streams an `update` op; the same event (same `event_id`) is also included in `end` so the backend de-duplicates safely. |
| `update(patch=None, **fields) -> event_id` | Low-level escape hatch using wire field names; mirrors tracked fields into the local snapshot so `end` does not clobber them. |
| `end(status="succeeded", *, outputs=..., error=...) -> event_id \| None` | Explicitly end the run (e.g. to mark a non-exception failure). Idempotent: returns `None` if already ended; the context manager then sends nothing more. |
| `flush()`, `feedback(...)` | Delegate to the client; `run.feedback(...)` uses this run's ID. |
| `id`, `trace_id`, `parent_run_id`, `thread_id`, `name`, `run_type`, `status`, `error`, `started_at`, `ended_at`, `duration_ms` | Read-only inspection. `duration_ms` is wall-clock/performance elapsed locally; the backend computes its stored `duration_ms` from `start_time`/`end_time`. |

Context manager behaviour:

- Enter sends `create` with `status: "running"`, `source: "sdk"`, `start_time`, and initial snapshots.
- Normal exit sends `end` with `status: "succeeded"`, `end_time`, outputs, metadata, tags, token usage, events, model/provider.
- An exception escaping the `with` block is captured as
  `{"type", "message", "stack"[, "code"]}` (`code` is added when the exception has a str/int `.code`),
  the run ends with `status: "failed"`, and the **original exception is re-raised** (`__exit__` returns
  `False`). A child failure that the parent catches leaves the parent free to succeed.
- Runs auto-link parents through `contextvars`, so parent links are correct for nested `with` blocks
  and `asyncio` tasks. A run created in a new `threading.Thread` should pass `parent_run_id`
  explicitly (contextvars are not copied to new threads).

### Explicit lower-level lifecycle (queued, ordered)

For manual control without context managers (still delivered through the same ordered batch queue;
call `flush()`/`shutdown()` to send):

```python
ref = client.create_run("manual", "chain", inputs={"x": 1})       # {"id","trace_id","thread_id","event_id"}
client.update_run(ref["id"], metadata={"stage": "draft"}, token_usage={"input_tokens": 7})
client.end_run(ref["id"], "succeeded", outputs={"final": True}, token_usage={"output_tokens": 3})
client.flush()
```

> **Ordering guarantee:** the SDK enqueues and sends `create` → `update` → `end` in FIFO order, and
> the backend serializes ingestion jobs **per run** by ingestion sequence (`last_job_seq`), so an
> earlier update cannot overwrite data from a later event even when worker jobs are processed out
> of order. Verified live against v0.1.0: one batch containing
> `create → update(outputs={"partial": true}) → end(outputs={"final": true})` deterministically
> stores `outputs == {"final": true}` (same for the TypeScript SDK). The `end` event's final
> outputs therefore win over an earlier update; higher-sequence late updates after `end` remain
> allowed by contract (first terminal status still wins). Context-managed runs do not rely on this
> for correctness — their live `update` ops carry only `inputs`/`events`, which `end` never includes.

- `create_run(name, run_type="custom", *, run_id=None, trace_id=None, parent_run_id=None, thread_id=..., start_time=None, end_time=None, status="running", inputs=..., outputs=..., error=..., metadata=..., tags=..., events=..., model=..., provider=..., token_usage=...)`
  — enqueues a `create` event. `thread_id` defaults to a generated UUID, `trace_id` to a generated
  32-hex ID, `parent_run_id` to `None` (no auto-linking in this low-level API). Terminal statuses
  may be sent at create (atomic spans); `end_time` defaults to `start_time` for them. Full
  `token_usage` is normalized (total computed when omitted).
- `update_run(run_id, patch=None, **fields)` — enqueues an `update` event. Allowed patch fields:
  `name`, `status`, `start_time`, `end_time`, `inputs`, `outputs`, `error`, `metadata`, `tags`,
  `events`, `model`, `provider`, `token_usage`. `token_usage` is sent **partial** so the backend's
  shallow merge keeps prior values.
- `end_run(run_id, status="succeeded", *, end_time=None, outputs=..., error=..., metadata=..., tags=..., events=..., model=..., provider=..., token_usage=...)`
  — enqueues an `end` event; `status` must be terminal. `token_usage` is sent partial (shallow-merged
  by the backend).

## Feedback

```python
client.feedback(
    run_id,
    key="quality",                 # default "quality"
    score=1,                       # any finite number; at least one of score / non-empty comment
    comment="helpful",
    source="programmatic",         # API keys force "programmatic" server-side
    created_by_label="demo",       # optional
    metadata={"channel": "test"},  # optional
    idempotency_key=None,          # auto UUID when omitted
)
```

- Separate `POST /api/v1/feedback` (not part of the batch queue). Returns the parsed
  `{"feedback": Feedback, "deduplicated": bool}` envelope (first submit → 201/`false`; same key →
  200/`true`), or `None` when the client is disabled.
- **Flushes first:** `feedback()` synchronously drains pending run events before POSTing, because the
  backend ties feedback to a persisted run.
- **Worker lag:** the backend returns `404 run_not_found` until its worker persists the run.
  `feedback()` retries that specific 404 with bounded backoff (`feedback_not_found_retries`, default 4
  extra attempts, same idempotency key). Other 404 codes are terminal. After the bound, the
  original `OpenSmithAPIError` (404) is raised. The example/E2E scripts add a further bounded outer
  wait before giving up.
- Retries (same policy as batches): network errors, timeouts, `429`, `5xx`, honoring `Retry-After`
  (seconds or HTTP-date, capped at 60 s) and exponential backoff + jitter. `401`, `403`, `400`,
  `413`, `422`, `409`, other `4xx` are terminal. Exhaustion raises `OpenSmithRetryExhaustedError`
  with the last error as `.cause`.
- `run.feedback(key=None, score=None, comment=None, *, ...)` is equivalent with `run_id=run.id`.
- The body always carries `idempotency_key`; the same value is also sent as the `Idempotency-Key`
  header (the backend prefers the body and accepts the header as fallback).
- Feedback errors are raised to the caller (not routed to `on_error`); they never include the API key.
- `source` default is `"programmatic"`; with an API key the backend forces `programmatic`.

## Delivery, retries and failure semantics

Events are appended to a bounded `deque`; a daemon reporter thread flushes every `flush_interval` or
immediately when `batch_size` events are buffered. Requests are serialized (`_send_lock`), so
background sends and explicit `flush()` calls can never send the same event twice. `flush()` waits
for an in-flight batch and then drains until the queue is empty.

- **Batch envelope:** `POST {base}/runs/batch` with
  `{"data_format_version": "1", "batch_id": "<uuid>", "events": [...]}`,
  `Authorization: Bearer <key>`, `Content-Type: application/json`.
  `batch_id` is fresh per batch attempt cycle and reused across retries; each event carries a unique
  UUID `event_id` that is preserved on retry.
- **Ordering:** events are popped FIFO and batches are sent sequentially, so `create` → `update` →
  `end` ordering per run is preserved. Retryable per-event rejections are re-queued at the front with
  the same `event_id`, ahead of later events.
- **Retryable:** network/transport errors, timeouts, HTTP `429`, HTTP `5xx` (whole batch; same
  `batch_id` + events), and per-event `rejected[].error.code` in
  `retryable`, `retry_later`, `internal_error`, `server_error`, `service_unavailable`, `unavailable`,
  `temporarily_unavailable`, `database_unavailable`, `not_ready`, `rate_limited`,
  `too_many_requests`, `timeout`, `request_timeout`, `429`, `500`, `502`, `503`, `504` (and any code
  starting with `retry`). Per-event retries are bounded by `max_retries` as well.
- **Terminal:** `401`, `403`, `400`, `413`, `422`, other non-429 `4xx`; malformed/partial per-event
  rejections with non-retryable codes; JSON serialization failures (`OpenSmithSerializationError`).
  On terminal batch failure the batch's events are counted in `rejected`, surfaced once through
  `on_error` (+ `last_error`), and dropped; whole-batch HTTP errors carry `event_ids`. On retry
  exhaustion a `OpenSmithRetryExhaustedError` is emitted (with `.attempts`, `.cause`, `.event_ids`).
- **Partial success:** a `202` may list both `accepted` and `rejected`. Any event not listed in
  `rejected` is treated as accepted (the accepted list is informational), so accepted events are
  never replayed. Each terminal rejected item produces an `OpenSmithAPIError` (`status_code=202`,
  `code`, `event_id`, `op`, `run_id`, `index`, `details`) via `on_error` and `last_error`. Retryable
  rejected items are re-queued alone with their original `event_id`.
- **Retry-After:** parsed as seconds or HTTP-date, clamped to `[0, 60]` s; when present it replaces
  the jittered backoff for that retry. Backoff: `min(retry_base_delay * 2**attempt, 60s) * U(0.5, 1.0)`.
- **`flush()`** is synchronous; safe concurrently with producers/background reporter; returns when
  the queue is drained or each batch hit a terminal outcome.
- **`shutdown()`** flushes, stops the reporter thread, closes the HTTP client and is idempotent/thread-safe.
  After shutdown, new events are dropped and counted in `dropped_events`; `feedback()` raises
  `OpenSmithError`.
- **`atexit`:** an enabled client registers a weakref-based `atexit` callback that calls `shutdown()`;
  errors are swallowed. Explicit `shutdown()`/context-manager exit is still recommended.
- **Process forking is not supported** (no fork handlers); create clients after forking.

### Metrics and last error

```python
client.metrics  # {"accepted": 0, "rejected": 0, "dropped_events": 0, "retries": 0, "batches_sent": 0}
client.dropped_events   # buffer-overflow drops
client.pending_events   # events currently buffered
client.last_error       # most recent OpenSmithError surfaced from background reporting
```

- `accepted`: events accepted (or treated as accepted in a 202).
- `rejected`: events terminally rejected / batches terminally failed on delivery (including retry
  exhaustion and serialization failure).
- `dropped_events`: events dropped because the bounded buffer was full (or produced after shutdown).
- `retries`: retry attempts performed (whole-batch retries + per-event requeues + feedback retries,
  including `404 run_not_found` waits).
- `batches_sent`: batch HTTP requests attempted (including retries; excludes batches that failed
  JSON serialization before any request).

`metrics` is a thread-safe snapshot. `on_error` is called outside internal locks and its exceptions
are swallowed; the SDK never logs API keys or request headers.

### Errors

| Class | When |
|---|---|
| `OpenSmithError` | Base type; also generic SDK errors (e.g. feedback after shutdown, mutating an ended run). |
| `OpenSmithConfigError` | Invalid configuration / invalid SDK arguments (also subclasses `ValueError`). |
| `OpenSmithAPIError` | Non-2xx HTTP response, or a terminal per-event rejection in a 202 batch (`status_code=202`, `event_id`, `op`, `run_id`, `index`, `details`; whole-batch failures expose `event_ids`). |
| `OpenSmithNetworkError` | Transport failure (connection refused/reset, DNS, ...). |
| `OpenSmithTimeoutError` | Request exceeded `timeout` (subclass of `OpenSmithNetworkError`, `code="timeout"`). |
| `OpenSmithRetryExhaustedError` | Retryable operation still failed after `max_retries` (`attempts`, `last_error`/`cause`, `event_ids`, `code="retries_exhausted"`). |
| `OpenSmithBufferFullError` | An event was dropped because the buffer was full (`event_id`, `op`, `capacity`). |
| `OpenSmithSerializationError` | An event/feedback payload could not be JSON-serialized; affected batch dropped (not retried). |

All errors are truncated to 500 characters and never contain the API key, request headers or raw
payloads. `repr(client)` shows `api_key='***'`; the raw key is stored privately and is not a public
attribute.

## Optional default-client helpers

```python
import opensmith

with opensmith.use_client(client):          # also usable as a decorator: @opensmith.use_client(client)
    with opensmith.trace("my-trace", thread_id="t-1") as trace:
        with opensmith.run("agent", run_type="agent") as run:
            ...
        opensmith.feedback(run.id, "quality", 1, "ok")
```

`opensmith.get_client()` returns the active default client or raises `OpenSmithConfigError`.

## Examples, tests and real-backend E2E

```powershell
# Unit tests (httpx.MockTransport; no backend/network required)
cd sdks/python
python -m pytest                 # 97 tests; the gated integration test is skipped without env

# Simulated support-agent demo (needs only an OpenSmith project ingest key; no LLM key)
cd ../..
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:18080"
$env:OPENSMITH_API_KEY  = "osm_live_..."
python examples/python/agent_demo.py

# Real-backend SDK E2E: two turns on one thread, handled tool error, explicit lifecycle,
# feedback + idempotent replay; prints trace/run/thread/batch/event/job/feedback IDs as JSON.
python sdks/python/scripts/e2e_python.py
# Optional read-API verification (session cookie auth; GET is CSRF-exempt):
$env:OPENSMITH_PROJECT_ID = "<project uuid>"
$env:OPENSMITH_SESSION_COOKIE = "opensmith_session=..."
python sdks/python/scripts/e2e_python.py --verify

# Same scenario through pytest (auto-skips unless OPENSMITH_BASE_URL + OPENSMITH_API_KEY are set):
python -m pytest sdks/python/tests/integration/test_real_backend.py -s
```

The E2E script exits `2`/prints `SKIPPED` when the env is absent (nothing uploaded), `0` on success
and `1` on failure. It never prints the API key or session cookie. Without a session cookie it
prints IDs for manual verification via the read API/SQL.

## Swapping the simulated model for a real one

The demo's `MockLLM` makes **no external call**. To use a real model, replace the
`MockLLM.complete(...)` body with your provider call and:

1. pass the real model/provider through `run.set_model(real_model, provider)` (or run options);
2. report the provider's returned usage with `run.set_token_usage(input_tokens=..., output_tokens=...,
   cached_tokens=..., reasoning_tokens=...)` — token counts are reported usage, not measured by OpenSmith;
3. drop the `simulated: true` metadata and the `mock` model/provider names;
4. keep the `agent` / `llm` / `tool` / `retriever` run structure, `add_event`, and feedback as-is.

No vendor SDK is imported by this package; bring your own client.

## Limitations / notes (v0.1.0)

- No read/query APIs in the SDK (ingestion + feedback only); use the HTTP API or Web UI to inspect data.
- Synchronous API only (no `asyncio` client). `contextvars` support means nested `with` blocks inside
  `async def` work for parent linking.
- Trace-level metadata/tags are not sent (there is no trace write endpoint); they are derived by the
  backend from runs.
- `duration_ms` on `Run` is computed locally for convenience; the stored duration is derived by the
  backend from `start_time`/`end_time` (the SDK does not send an extra `duration_ms` field, matching
  the wire contract).
- Redaction, truncation, size limits and media omission are enforced by the backend; the SDK does not
  alter payloads other than assigning IDs/timestamps and normalizing token usage. A batch exceeding
  server limits (500 events / 1 MiB) is finalized by `batch_size <= 500`; oversized per-event
  payloads are rejected per event and surfaced via `on_error`.
- `shutdown()` is not fork-safe; no async Python reporter (daemon thread only).
- The SDK does not automatically retry `400`/`413`/`422` batches — those are terminal, as required.
- Packages are **not published** to PyPI/npm for v0.1.0.

## Development

```powershell
cd sdks/python
python -m pip install -e ".[dev]"
python -m pytest -q
```

Test layout: `tests/test_lifecycle.py` (lifecycle/nesting/threads/errors), `tests/test_delivery.py`
(batching/auto flush/flush+shutdown/bounded buffer/ordering/concurrency/serialization),
`tests/test_retry.py` (network/timeout/429/5xx/Retry-After/exhaustion/terminal/partial success),
`tests/test_feedback.py` (payload/idempotency/404 wait/retries/validation),
`tests/test_misc.py` (disabled/config/env/repr/use_client), and
`tests/integration/test_real_backend.py` (gated real backend).

See [`sdks/PROTOCOL_CONFORMANCE.md`](../PROTOCOL_CONFORMANCE.md) for the Python ↔ TypeScript mapping.
