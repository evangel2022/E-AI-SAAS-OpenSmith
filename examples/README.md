# OpenSmith SDK Examples

Realistic **simulated** support-agent workflows for both SDKs. They exercise nested
`agent` → `retriever` / `tool` / `llm` runs, a shared thread across two conversation turns,
inputs/outputs, metadata, tags, events, simulated token usage, model/provider fields, one
**handled tool error** (the failing tool run is `failed`; the parent agent recovers and
succeeds), and feedback.

> **No external AI call and no vendor LLM key is needed.** The "LLM" is an offline, deterministic
> mock (`MockLLM`); every simulated run is labelled `metadata.simulated = true`, model
> `mock-llm-v1`, provider `mock`. Token counts are simulated, not measured provider usage.
> Run durations include **explicitly simulated local sleeps** (labelled
> `metadata.simulated_latency_ms`), not network or model time.

Only an OpenSmith project-scoped ingest API key (`osm_live_...`) is required. The SDK packages are
**not published** in v0.1.0; build/install them from this repository.

> **Release status:** the current tree is the OpenSmith v0.1.1 **hardened
> Release Candidate** (controlled pilot / private evaluation; not a
> public-release GO). See
> [release/v0.1.1/README.md](../release/v0.1.1/README.md) for public
> verification and known limitations. These examples are development demos,
> not a production integration or certification.

## Python — `examples/python/agent_demo.py`

```powershell
# from the repository root
python -m pip install -e sdks/python
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:18080"   # web origin; .../api/v1 also accepted
$env:OPENSMITH_API_KEY  = "osm_live_..."
python examples/python/agent_demo.py
```

Optional: `OPENSMITH_THREAD_ID` (fixed thread id; generated when unset),
`OPENSMITH_DEMO_DELAY_MS` (base simulated delay in ms; default `80`; `0` disables all sleeps).
At the default 80 ms base: retriever ≈ 30 ms, tool ≈ 40 ms, mock LLM ≈ 120–150 ms per call.

## TypeScript — `examples/typescript/agent-demo.ts`

```powershell
# build the SDK, then install the example (uses "opensmith-sdk": "file:../../sdks/typescript")
cd sdks/typescript; npm install; npm run build; cd ../..
cd examples/typescript; npm install
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:18080"
$env:OPENSMITH_API_KEY  = "osm_live_..."
npm run demo
# optional: npm run typecheck
```

The same `OPENSMITH_THREAD_ID` / `OPENSMITH_DEMO_DELAY_MS` environment variables apply.
Both demos print trace IDs, root run IDs, feedback IDs, SDK metrics and the shared thread ID so
you can find the traces in the Web UI or query the read API.

## What gets reported

For each turn: a `support-agent` root run with nested runs:

| Run | Type | Notes |
|---|---|---|
| `support-agent` | `agent` | Inputs: question + customer id; outputs: answer, order summary, policy doc IDs, `degraded`, `simulated`; events `agent.started`, `tool.fallback`, `agent.completed`. |
| `retrieve.return_policy` | `retriever` | Simulated in-memory KB lookup; outputs documents + count; event `retriever.hits`. |
| `lookup_order` | `tool` | Simulated local order store; returns `A-1001`. |
| `lookup_ticket_history` | `tool` | Always raises `ToolExecutionError` (simulated outage); run ends `failed` with a captured error and the agent catches it. |
| `llm.draft_reply` | `llm` | **Simulated** mock completion (`mock-llm-v1` / `mock`), inputs prompt, outputs text, simulated token usage, events `llm.request` / `llm.response`. |

Both turns share one `thread_id`; feedback is attached to each turn's root agent run (thumbs-up
`quality: 1`) with a clearly simulated comment. The demos wait (bounded) for the worker to persist
each run before feedback, reusing one idempotency key per submission.

## Swapping in a real model

The demos are structured so only `MockLLM` / `MockLLM.complete` needs replacing (see the docstrings in
each example):

1. Call your model provider inside the `llm` run.
2. Pass the real model/provider via `set_model(...)` / `setModel(...)` (or run options).
3. Report the provider's returned usage via `set_token_usage(...)` / `setTokenUsage(...)`
   (`cached_tokens` is a subset of input, `reasoning_tokens` a subset of output — don't double count).
4. Remove the `simulated` metadata, `mock` model/provider names, and simulated latency sleeps (or keep
   the sleeps only if you deliberately want a demo); real durations then come from real calls.
5. Keep the agent/retriever/tool/llm nesting, `add_event`/`addEvent`, error handling and feedback as-is.

No vendor SDK is a dependency of either example or SDK. The SDK only reports trace data; any
agent framework or model provider runs in your environment and is not called or bundled by the
SDK itself.

## Real-backend E2E scripts (not examples, but useful next)

- Python: `sdks/python/scripts/e2e_python.py` (or `pytest sdks/python/tests/integration/test_real_backend.py -s`).
- TypeScript: `cd sdks/typescript && npm run e2e` (uses the built `dist/`).
- Both are gated by `OPENSMITH_BASE_URL` + `OPENSMITH_API_KEY`; optionally set
  `OPENSMITH_PROJECT_ID` + `OPENSMITH_SESSION_COOKIE` for read-API verification. They print JSON
  including trace/run/thread/batch/job/feedback IDs and never print the key or cookie.

See [`sdks/python/README.md`](../sdks/python/README.md), [`sdks/typescript/README.md`](../sdks/typescript/README.md)
and [`sdks/PROTOCOL_CONFORMANCE.md`](../sdks/PROTOCOL_CONFORMANCE.md).

## Real local model (Ollama) — v0.1.1

Unlike the simulated demos above, [`examples/local_model/`](local_model/) makes **real**
inference calls to a locally installed Ollama runtime (no cloud vendor, no model downloads) and
reports the actual model responses and provider-reported token usage through the Python SDK.

- [`examples/local_model/local_provider.py`](local_model/local_provider.py) — `LocalOllamaProvider`:
  OpenAI-compatible `/v1/chat/completions` non-streaming + streaming
  (`stream_options.include_usage: true`), `system`/`user`/`assistant` multi-turn messages,
  `token_usage_source="provider_reported"` for real Ollama usage (explicit `estimated` heuristic
  fallback if usage is absent), durations/timings, and typed failures for unavailable service,
  timeout, HTTP error, malformed response and interrupted streams.
- [`examples/local_model/e2e_local_model.py`](local_model/e2e_local_model.py) — real E2E example:
  creates/reuses the dedicated project `v0.1.1 Local Model E2E`, runs real `qwen2.5:7b` calls
  (non-stream, stream, multi-turn) and a real `llama3.1:8b` call, plus clearly segregated
  **fault-injection** traces (unreachable real endpoint + controlled localhost stub), then verifies
  the read API, PostgreSQL and Dashboard.
- [`examples/local_model/fault_stub.py`](local_model/fault_stub.py) — controlled stub used for
  fault injection only; **not a model**, no inference (`provider="fault-injection-stub"`).
- [`examples/local_model/README.md`](local_model/README.md) — full usage, architecture and honesty
  rules.

Local inference is labelled **`LOCAL_INFERENCE`**: the backend `cost_estimate` is
`status:"unpriced"`, `cost_type:"LOCAL_INFERENCE"`, `estimated_cost:null` (never `$0`),
`price_source:"Local Ollama inference — no cloud provider bill"`. It is never counted as a cloud
bill or added to the Dashboard cost sum. The bundled local entries (`provider:"ollama"`,
`qwen2.5:7b` / `llama3.1:8b`) live in `backend/app/pricing.json`.

```powershell
# real E2E only (Ollama on 127.0.0.1:11434, OpenSmith v0.1.1 on 127.0.0.1:18080;
# set OPENSMITH_ADMIN_EMAIL / OPENSMITH_ADMIN_PASSWORD for an initialized stack)
backend/.venv/Scripts/python.exe examples/local_model/e2e_local_model.py

# offline tests (70) + backend pricing tests (24, opensmith_test_local) + live E2E
backend/.venv/Scripts/python.exe tests/v011/local_model/run_live_e2e.py
```

Verified v0.1.1 result: **727 checks passed, 0 failed; 11 traces / 22 runs** in the final
re-verification after the API security rebuild (2026-12-24T11:03Z; earlier run archived as
history in the dedicated project). Raw run logs and internal reports are not published; see
[`examples/local_model/README.md`](local_model/README.md) for the detailed scope, evidence class
and known limitations. Cloud provider execution is **NOT_RUN** for this local-model work;
`LOCAL_INFERENCE` does not validate cloud billing/auth/stability.
