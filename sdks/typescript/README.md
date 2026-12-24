# opensmith-sdk — TypeScript / Node.js SDK

TypeScript SDK for **OpenSmith v0.1.0** — trace LLM / agent runs to an OpenSmith backend.
It implements the same wire contract as the Python SDK (`data_format_version: "1"`, see
[`docs/API.md`](../../docs/API.md)): batch run ingestion (`create` / `update` / `end`), bounded
async buffering, retries, feedback, and graceful flush/shutdown.

> **Not published to npm in v0.1.0.** Install from this repository / a local `npm pack` tarball
> only. The distribution name `opensmith-sdk` is reserved; the package is **not** the unrelated
> software on other registries. Python parity lives in [`sdks/python`](../python/README.md); see
> [`sdks/PROTOCOL_CONFORMANCE.md`](../PROTOCOL_CONFORMANCE.md).

- Node.js **>= 18** (native `fetch`, `AsyncLocalStorage`, `node:crypto`)
- **Zero runtime dependencies**; `@types/node`, TypeScript, tsup and vitest are dev-only
- Ship ESM + CJS + `.d.ts`; Apache-2.0 (see [LICENSE](LICENSE))

## Install / build

From the repository root:

```powershell
cd sdks/typescript
npm install
npm run build        # tsup -> dist/index.js (ESM), dist/index.cjs (CJS), dist/index.d.ts (+ .d.cts)
npm run typecheck
npm test             # vitest: 91 tests, local mock HTTP server, no real backend
npm pack             # creates opensmith-sdk-0.1.0.tgz (prepack builds; installable via npm install <tgz>)
```

Use from another project without publishing:

```jsonc
// package.json
{ "dependencies": { "opensmith-sdk": "file:../sdks/typescript" } }
```

```ts
import { OpenSmith } from "opensmith-sdk";      // ESM / TypeScript
// const { OpenSmith } = require("opensmith-sdk"); // CJS also works
```

## Quick start

```ts
import { OpenSmith } from "opensmith-sdk";

const client = new OpenSmith({
  baseUrl: "http://127.0.0.1:18080", // web origin, or an already-suffixed .../api/v1 URL
  apiKey: "osm_live_...",            // project-scoped ingest key
});

await client.trace({ name: "support-turn", threadId: "thread-42" }, async (trace) => {
  await trace.run(
    {
      name: "support-agent",
      runType: "agent",
      inputs: { question: "Where is my order?" },
      metadata: { channel: "web" },
    },
    async (agent) => {
      agent.addEvent("agent.started", { channel: "web" });

      await trace.run({ name: "llm.draft", runType: "llm", model: "gpt-4o-mini", provider: "openai" }, async (llm) => {
        llm.setInputs({ messages: [{ role: "user", content: "Where is my order?" }] });
        // ... call your model here ...
        llm.setOutputs({ text: "It ships today." });
        llm.setTokenUsage({ inputTokens: 120, outputTokens: 48, cachedTokens: 32 });
      });

      try {
        await trace.run({ name: "lookup_ticket_history", runType: "tool" }, async () => {
          throw new Error("simulated ticket-system outage");
        });
      } catch {
        // The tool run is marked failed with type/message/stack; the agent catches and continues.
      }

      agent.setOutputs({ answer: "It ships today.", degraded: true });
    },
  );
});

// feedback() flushes pending run events itself, then retries 404 run_not_found while the worker persists.
await client.feedback(agent.id, { key: "quality", score: 1, comment: "helpful" });
await client.shutdown(); // flushes, stops the timer; idempotent. Call it (or await client.flush()).
```

`client.run(options, callback)` is available for a top-level run outside an explicit trace; inside
an active trace it joins that trace and auto-links its parent. `trace.run(...)` and `client.run(...)`
both accept sync or async callbacks and return the callback's resolved value. Exceptions are
captured on the run (`status: "failed"`, `error: {type, message, stack[, code]}`), the `end` event is
sent, and the **original error is re-thrown**. Sync throws are handled the same way.

A realistic, clearly-marked **simulated** support-agent demo (nested agent/retriever/tool/llm runs,
two turns on one thread, one handled error, feedback) is in
[`examples/typescript/agent-demo.ts`](../../examples/typescript/agent-demo.ts). Its steps include
**explicitly simulated local sleeps** so run durations / latency charts are meaningful by default
(retriever ≈30 ms, tool ≈40 ms, mock LLM ≈120–150 ms at the default 80 ms base; labelled
`metadata.simulated_latency_ms`); set `OPENSMITH_DEMO_DELAY_MS=0` to disable them. They are not
network or model time, and no unit test sleeps.

## Configuration (`OpenSmithOptions`)

| Option | Default | Meaning |
|---|---|---|
| `baseUrl` | env `OPENSMITH_BASE_URL` | Web origin (`http://host:18080`) or API base (`.../api/v1`). A trailing `/api/v1` is never doubled; path prefixes are kept. Required when enabled. |
| `apiKey` | env `OPENSMITH_API_KEY` | Project-scoped `osm_live_...` key, sent as `Authorization: Bearer`. Stored in a JS `#private` field; never in `inspect`/JSON/errors/logs. Required when enabled. |
| `timeoutMs` | `10000` | Per-request timeout (AbortController). |
| `batchSize` | `100` | Max events per batch; clamped to `500` (server limit). |
| `flushIntervalMs` | `1000` | Background flush interval. Reaching `batchSize` schedules a drain immediately. |
| `maxBufferSize` | `2000` | Bounded event queue. When full, **new** events are dropped and counted in `droppedEvents`; memory never grows unbounded. |
| `maxRetries` | `5` | Retries **after** the first attempt (total = `1 + maxRetries`); `0` disables retries. |
| `retryBaseDelayMs` | `250` | Backoff base: `min(base * 2**attempt, 60_000ms) * U(0.5, 1.0)` jitter. |
| `enabled` | `true` | `false` = safe no-op: callbacks and setters still run, **no HTTP, no timer**, metrics stay zero, `feedback()` resolves `null`. |
| `onError` | – | `(error: OpenSmithError) => void` receiving background errors (buffer full, terminal batch failure, rejected event, ...). Sync throws and rejected promises from it are swallowed. |
| `feedbackNotFoundRetries` | `4` | Extra bounded attempts when feedback gets `404 run_not_found` (same idempotency key). |

There is no `transport`/fetch-injection option (unlike Python's testing-only `transport`); the SDK uses
native `fetch`, and the tests run a real local HTTP server. Invalid configuration throws
`OpenSmithConfigError`.

## Tracing API

### `client.trace(options?, callback)`

```ts
await client.trace({ name, traceId?, threadId? }, async (trace) => { ... });
await client.trace(async (trace) => { ... }); // options optional
```

- `trace.traceId` (alias `trace.id`): 32 lowercase hex; generated when omitted.
- `trace.threadId`: 1–128 chars of `[A-Za-z0-9_.:-]`; generated UUID when omitted.
- `trace.run(options, callback)` — nested run in this trace (see below).
- `trace.flush()` / `trace.feedback(runId, ...)` delegate to the client.
- Traces are derived by the backend from runs; nothing is written for the trace itself.

Nested traces are isolated: entering a new `client.trace(...)` inside an outer run resets the
current-run context so inner runs have no parent from the outer trace, and restores the outer run
context afterwards. Context is propagated with `AsyncLocalStorage`, so it follows `await` and
concurrent async work.

### `run(options, callback)` options

| Option | Meaning |
|---|---|
| `name` | Required non-empty run name. |
| `runType` | `llm`, `tool`, `agent`, `chain`, `retriever`, `embedding`, `reranker`, `custom` (default `custom`). |
| `runId` / `traceId` | Optional explicit IDs (validated); generated 32-hex otherwise. |
| `parentRunId` | Omit (`undefined`) to auto-link to the active run; `null` forces a root run; ID links explicitly. |
| `threadId` | Omit to inherit trace/active run or generate a UUID; `null` sends no thread. |
| `inputs`, `outputs`, `metadata`, `tags`, `events`, `model`, `provider`, `tokenUsage`, `startTime` | Initial snapshots / values. `events` accept `{name, attributes?, time?, eventId?}` (wire `event_id` also accepted). |

### `Run` methods

| Method | Wire behaviour |
|---|---|
| `setInputs(inputs)` | Replaces inputs and **immediately** queues an `update` op `{inputs}` (`end` cannot carry inputs). |
| `setOutputs(outputs)` | Replaces the outputs snapshot; sent in `end`. |
| `setMetadata(obj)` | Shallow-merges metadata; merged snapshot sent in `end`. |
| `addMetadata(key, value)` / `addMetadata({k: v})` | Add one/several keys. |
| `setTags(tags)` / `addTags(...tags)` | Replace / append (de-duplicated) tags. |
| `setTokenUsage(usage)` | Accepts camelCase (`inputTokens`, `outputTokens`, `totalTokens`, `cachedTokens`, `reasoningTokens`) or wire snake_case keys. Non-negative integers; `totalTokens` defaults to input + output. Normalized to all five wire fields in `end`. |
| `setModel(model, provider?)` | Sets model and optionally provider; omit provider to keep the current one. |
| `addEvent(name, attributes?, time?) -> eventId` | Appends an event and **immediately** queues an `update` op; the same event (same `event_id`) is also included in `end` for de-dup safety. |
| `update(patch) -> eventId` | Low-level explicit update using wire field names (`outputs`, `token_usage`, ...); mirrors tracked fields so `end` does not clobber them. |
| `end(status?, { outputs?, error? }) -> eventId \| null` | Explicitly end (e.g. non-exception failure); idempotent (`null` if already ended). |
| `flush()`, `feedback(...)` | Delegate; `run.feedback(...)` uses this run's ID. |
| `id`, `traceId`, `parentRunId`, `threadId`, `name`, `runType`, `status`, `error`, `startedAt`, `endedAt`, `durationMs`, `ended` | Read-only inspection. `durationMs` is local elapsed time; the backend derives its stored duration from `start_time`/`end_time`. |

On enter: `create` with `status: "running"`, `source: "sdk"`, `start_time`, initial snapshots. On
normal exit: `end` with `status: "succeeded"`, `end_time`, outputs, metadata, tags, token usage,
events, model/provider. On exception: captured error, `status: "failed"`, re-thrown.

### Explicit lower-level lifecycle (queued, ordered)

```ts
const ref = client.createRun({ name: "manual", runType: "chain", inputs: { x: 1 } });
// ref = { id, traceId, threadId, eventId }
client.updateRun(ref.id, { metadata: { stage: "draft" }, token_usage: { input_tokens: 7 } });
client.endRun(ref.id, "succeeded", {
  outputs: { final: true },
  tokenUsage: { outputTokens: 3 },
  events: [{ name: "manual.finished" }],
});
await client.flush();
```

> **Ordering guarantee:** the SDK enqueues and sends `create` → `update` → `end` in FIFO order, and
> the backend serializes ingestion jobs **per run** by ingestion sequence (`last_job_seq`), so an
> earlier update cannot overwrite data from a later event even when worker jobs are processed out
> of order. Verified live against v0.1.0: one batch containing
> `create → update(outputs={"partial": true}) → end(outputs={"final": true})` deterministically
> stores `outputs == {"final": true}` (same for the Python SDK). The `end` event's final outputs
> therefore win over an earlier update; higher-sequence late updates after `end` remain allowed by
> contract (first terminal status still wins). Context-managed runs do not rely on this for
> correctness — their live `update` ops carry only `inputs`/`events`, which `end` never includes.

- `createRun(options)` — `RunOptions` + optional `status` (default `running`; terminal allowed for
  atomic spans), `endTime`, `error`. Enqueues `create`. Defaults: new 32-hex `traceId`, UUID
  `threadId`, `parentRunId: null`, `source: "sdk"`; `tokenUsage` is normalized (total computed).
- `updateRun(runId, patch)` — wire-level patch keys: `name`, `status`, `start_time`, `end_time`,
  `inputs`, `outputs`, `error`, `metadata`, `tags`, `events`, `model`, `provider`, `token_usage`.
  `token_usage` is sent partial so the backend shallow-merges it. Returns `{eventId, runId}`.
- `endRun(runId, status?, options?)` or `endRun(runId, {status?, endTime?, outputs?, error?, metadata?, tags?, events?, model?, provider?, tokenUsage?})`
  — terminal status (default `succeeded`), `end_time` defaults to now, `token_usage` sent partial.
  Returns `{eventId, runId, status}`.

## Feedback

```ts
await client.feedback(runId, "quality", 1, "helpful", { createdByLabel: "demo", metadata: { channel: "test" } });
await client.feedback(runId, { key: "quality", score: 1, comment: "helpful" }); // object form
await run.feedback({ key: "quality", score: 1, comment: "helpful" });           // run id inferred
```

- Separate `POST /api/v1/feedback`. Resolves to `{ feedback: Feedback, deduplicated: boolean }`
  (first submit 201/`false`; same idempotency key → 200/`true`), or `null` when disabled.
- **Flushes first:** pending run events are drained before POSTing (the backend ties feedback to a
  persisted run).
- **Worker lag:** `404 run_not_found` is retried with bounded backoff (`feedbackNotFoundRetries`,
  default 4 extra attempts, same idempotency key); other 404 codes are terminal. After the bound the
  original `OpenSmithAPIError` (404) is thrown. Examples/E2E add a further bounded outer wait.
- Retries: network errors, timeouts, `429`, `5xx`, honoring `Retry-After` (seconds or HTTP-date,
  capped at 60 s) with exponential backoff + jitter. `401`, `403`, `400`, `413`, `422`, `409`, other
  `4xx` are terminal. Exhaustion throws `OpenSmithRetryExhaustedError` (`.attempts`, `.cause`).
- The body always carries `idempotency_key`; the same value is also sent as `Idempotency-Key`.
- Feedback errors reject the promise to the caller (not routed to `onError`); they never include the
  API key. Default `source` is `"programmatic"` (the backend forces programmatic for API keys).
- Validation (no score + no non-empty comment, bad key/score/source/metadata/idempotencyKey) throws
  `OpenSmithConfigError` before any network call.

## Delivery, retries and failure semantics

Events go into a bounded array. A `setInterval` timer (unref'd) drains on `flushIntervalMs`; reaching
`batchSize` schedules a drain immediately. Sends are serialized through an internal promise chain,
so the timer and concurrent `flush()` calls can never send the same event twice. `flush()` awaits an
in-flight send and keeps draining until the queue is empty.

- **Batch envelope:** `POST {base}/runs/batch` with
  `{"data_format_version":"1","batch_id":"<uuid>","events":[...]}`,
  `Authorization: Bearer <key>`, `Content-Type: application/json`, `User-Agent: opensmith-typescript/0.1.0`.
  A fresh `batch_id` is used per batch attempt cycle (reused on retries); each event has a unique UUID
  `event_id` preserved on retries.
- **Ordering:** FIFO batches sent sequentially; `create` → `update` → `end` order per run preserved.
  Retryable per-event rejections are re-queued at the front with the same `event_id`.
- **Retryable:** network/transport errors, timeouts, HTTP `429`, HTTP `5xx` (whole batch, same
  `batch_id` + events), and per-event `rejected[].error.code` in the same set as Python:
  `retryable`, `retry_later`, `internal_error`, `server_error`, `service_unavailable`, `unavailable`,
  `temporarily_unavailable`, `database_unavailable`, `not_ready`, `rate_limited`,
  `too_many_requests`, `timeout`, `request_timeout`, `429`, `500`, `502`, `503`, `504`, or any code
  starting with `retry`. Per-event retries are bounded by `maxRetries`.
- **Terminal:** `401`, `403`, `400`, `413`, `422`, other non-429 `4xx`; non-retryable per-event
  rejections; JSON serialization failures (e.g. circular objects, BigInt → `OpenSmithSerializationError`).
  Terminal batch failures count all batch events in `rejected`, surface once via `onError` (+
  `lastError`), and drop the batch. Retry exhaustion emits `OpenSmithRetryExhaustedError`
  (`.attempts`, `.cause`, `.eventIds`).
- **Partial success:** a 202 may contain `accepted` + `rejected`. Any event not listed in `rejected`
  is treated as accepted (accepted list is informational), so accepted events are never replayed.
  Terminal rejected items each produce an `OpenSmithAPIError` (`statusCode: 202`, `code`, `eventId`,
  `op`, `runId`, `index`, `details`) via `onError`/`lastError`; retryable rejected items are replayed
  alone with their original `event_id`.
- **Retry-After:** seconds or HTTP-date, clamped to `[0, 60]` s; overrides jittered backoff for that
  retry. Backoff: `min(retryBaseDelayMs * 2**attempt, 60_000) * U(0.5, 1.0)`.
- **`flush()`** returns a Promise that resolves when the queue is drained and all in-flight sends
  settle; safe concurrently with producers and the timer.
- **`shutdown()`** awaits a flush, stops the timer and rejects new events; idempotent (concurrent
  calls share one promise). After shutdown new events are dropped/counted in `droppedEvents` and
  `feedback()` rejects with `OpenSmithError`.
- **No `atexit` in Node:** the interval timer is unref'd so a forgotten client will not keep the
  process alive, but pending events can be lost on process exit. **Always `await client.flush()` /
  `await client.shutdown()`** before exiting (the examples/E2E do). Background failures are caught —
  no unhandled rejections from the timer, retry loop or `onError`.

### Metrics and last error

```ts
client.metrics        // { accepted, rejected, droppedEvents, retries, batchesSent }
client.droppedEvents  // buffer-overflow (or post-shutdown) drops
client.pendingEvents  // events currently buffered
client.lastError      // most recent OpenSmithError from background reporting, or null
client.closed         // true after shutdown
```

`accepted`, `rejected`, `droppedEvents`, `retries`, `batchesSent` have the same meaning as Python
(`batchesSent` = batch HTTP requests attempted, including retries). `metrics` returns a snapshot.

### Errors

`OpenSmithError` (base) · `OpenSmithConfigError` · `OpenSmithAPIError` (`statusCode`, `code`,
`details`, `eventId`, `op`, `runId`, `index`, `eventIds`) · `OpenSmithNetworkError` (`cause`) ·
`OpenSmithTimeoutError` (`cause`, `code="timeout"`) · `OpenSmithRetryExhaustedError` (`attempts`,
`lastError`, `eventIds`) · `OpenSmithBufferFullError` (`eventId`, `op`, `capacity`) ·
`OpenSmithSerializationError` (`eventIds`). `isOpenSmithError(value)` is exported for narrowing.

Messages are truncated to 500 chars; errors never contain the API key, request headers or raw
payloads. `inspect(client)` / `JSON.stringify(client)` never expose the key; the key lives in a
`#apiKey` private field and is also redacted from the custom inspect output.

## Examples, tests and real-backend E2E

```powershell
# Unit tests: vitest + a real local Node HTTP mock server (no backend, no external services)
cd sdks/typescript
npm test                # 91 tests across lifecycle/delivery/retry/feedback/misc
npm run typecheck
npm run build

# Simulated support-agent demo (needs only an OpenSmith project ingest key; no LLM key)
cd ../../examples/typescript
npm install             # installs the local opensmith-sdk via file:../../sdks/typescript
npm run demo
# or: npm run typecheck

# Real-backend SDK E2E (uses the BUILT ../dist/index.js; emits nested trace, feedback, explicit
# lifecycle; prints trace/run/thread/event/batch/job/feedback IDs as JSON)
cd ../../sdks/typescript
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:18080"
$env:OPENSMITH_API_KEY  = "osm_live_..."
npm run e2e

# Optional read-API verification (session cookie auth; GET is CSRF-exempt):
$env:OPENSMITH_PROJECT_ID = "<project uuid>"
$env:OPENSMITH_SESSION_COOKIE = "opensmith_session=..."
npm run e2e -- --verify
```

`scripts/e2e-real.ts` exits `2`/prints `SKIPPED` when the env is absent (nothing uploaded), `0` on
success and `1` on failure. It wraps `fetch` with a pass-through recorder to print each `batch_id`,
accepted `job_id`s, event IDs and feedback IDs for independent DB/API verification; it never prints
the API key or cookie. The recorder is best-effort and does not alter requests.

## Swapping the simulated model for a real one

The demo's `MockLLM` makes **no external call**. Replace `MockLLM.complete(...)` with your provider
call and:

1. pass the real model/provider to `setModel(realModel, provider)` or run options;
2. report the provider's returned usage with `setTokenUsage({ inputTokens, outputTokens, cachedTokens,
   reasoningTokens })` — reported usage, not measured by OpenSmith;
3. drop the `simulated: true` metadata and `mock` model/provider names;
4. keep the `agent` / `llm` / `tool` / `retriever` runs, `addEvent`, and feedback structure.

No vendor SDK is imported by this package; bring your own client.

## Limitations / notes (v0.1.0)

- No read/query APIs in the SDK (ingestion + feedback only); use the HTTP API or Web UI.
- Callback-based tracing API (no Python-style `with`); `AsyncLocalStorage` provides nested parent
  linking across `await` and `Promise.all`.
- Trace-level metadata/tags are not sent (no trace write endpoint); the backend derives them.
- `durationMs` on `Run` is local convenience; the stored duration is derived by the backend from
  `start_time`/`end_time` (no extra `duration_ms` field is sent).
- Redaction/truncation/size limits/media omission are enforced by the backend; the SDK does not alter
  payloads beyond IDs/timestamps and token-usage normalization. Oversized per-event payloads are
  rejected per event and surfaced via `onError`; `batchSize <= 500`.
- No Node `atexit`: call `flush()`/`shutdown()` before process exit; the timer is unref'd.
- `400`/`413`/`422` batches are terminal (no automatic retry).
- Packages are **not published** to npm/PyPI for v0.1.0.

## Development

```powershell
cd sdks/typescript
npm install
npm test
npm run typecheck
npm run build
```

Test layout: `tests/lifecycle.test.ts` (lifecycle/nesting/threads/errors/token metadata/explicit
lifecycle), `tests/delivery.test.ts` (batching/auto flush/flush+shutdown/bounded buffer/ordering/
concurrency/serialization), `tests/retry.test.ts` (network/timeout/429/5xx/Retry-After/exhaustion/
terminal/partial success), `tests/feedback.test.ts` (payload/idempotency/404 wait/retries/validation),
`tests/misc.test.ts` (disabled/config/env/inspect/key secrecy/unhandled rejections), plus
`tests/harness.ts` (local mock HTTP server).

See [`sdks/PROTOCOL_CONFORMANCE.md`](../PROTOCOL_CONFORMANCE.md) for the Python ↔ TypeScript mapping.
