# OpenSmith v0.1.1 — Real Local Model Example (Ollama)

A **real** local LLM integration for OpenSmith: it calls an already-installed
Ollama runtime, reports the actual model responses, provider-reported token
usage, and local-inference cost semantics through the Python OpenSmith SDK, and
verifies the data all the way to PostgreSQL and the Dashboard.

No model is downloaded, deleted or overwritten. No cloud provider is called.
`LOCAL_INFERENCE` is **not** a cloud bill: `estimated_cost` is always `null`
(never `$0`) and local runs never contribute to cloud cost sums.

## Files

| File | What it is |
|---|---|
| `local_provider.py` | `LocalOllamaProvider`: real Ollama via OpenAI-compatible `/v1/chat/completions`; non-stream + stream (`stream_options.include_usage`), multi-turn `system/user/assistant`, provider-reported token usage, explicit `estimated` fallback, durations/timings, typed errors, stream interruption handling. |
| `fault_stub.py` | Controlled localhost HTTP stub **for fault injection only** — not a model, no inference. Scenarios: `invalid_json`, `interrupted_stream`, `slow`, `http_500`, `malformed_usage`, `no_usage_stream`. |
| `e2e_local_model.py` | Real E2E example + verifier (4 real Ollama traces + 7 clearly segregated fault traces; read API, PostgreSQL and Dashboard checks). |
| `../../scripts/local_model/probe_ollama.py` | Read-only Ollama discovery + endpoint probe. |
| `../../tests/v011/local_model/` | Offline provider/fault/pricing tests and `run_live_e2e.py` runner. |

This README summarizes the v0.1.1 local-model validation. Raw run logs, history
and internal reports are not part of the public repository.

## Prerequisites

- Ollama running at `http://127.0.0.1:11434` with `qwen2.5:7b` and
  `llama3.1:8b` already installed (verified on Ollama 0.40.25; no `ollama pull`
  is performed by these scripts).
- OpenSmith **v0.1.1** stack at `http://127.0.0.1:18080` (or `OPENSMITH_WEB_URL`).
- Admin credentials via `OPENSMITH_ADMIN_EMAIL` / `OPENSMITH_ADMIN_PASSWORD`
  for an already-initialized stack (no credential file is shipped).
- Python deps: `backend/.venv` (httpx, pytest, psycopg, SQLAlchemy) or
  `pip install -e sdks/python httpx psycopg[binary] pytest`.
- The E2E reads `.env` for the live PostgreSQL connection (port 55433); it never
  prints the password. `--no-db` skips direct DB checks (not recommended).

## Run the full verification

```powershell
# from the repository root
backend/.venv/Scripts/python.exe tests/v011/local_model/run_live_e2e.py
# or: powershell -ExecutionPolicy Bypass -File scripts/local_model/run_v011_local_model.ps1
```

The runner executes, in order:

1. offline provider / stub-fault / pricing tests — 70 tests;
2. `backend/tests/test_local_pricing.py` against the dedicated test DB
   `opensmith_test_local` at `127.0.0.1:55432` — 24 tests;
3. `examples/local_model/e2e_local_model.py` against the live 0.1.1 stack — 727
   checks, 11 traces / 22 runs.

**Final re-verification** (2026-12-24T11:03:26–11:03:49Z, after the final API security
rebuild + migration 0002) repeated **727 checks passed, 0 failed** and 11 traces / 22
runs. The dedicated project retains the earlier run as history (22 traces / 44 runs
cumulative). Raw logs and archived run output are not published.

Runner logs and the JSON summary are written to the git-ignored local output
directory selected by `LOCAL_MODEL_E2E_ARTIFACTS` (not part of the public tree).

### Live E2E only

```powershell
backend/.venv/Scripts/python.exe examples/local_model/e2e_local_model.py
```

It creates/reuses the dedicated project **`v0.1.1 Local Model E2E`**, creates a
fresh ingest key (full key stays in memory; never printed or stored), runs the
scenarios, flushes the SDK and verifies via read API, direct PostgreSQL and
`/api/v1/dashboard`. Baseline/delta logic makes it repeat-safe. It never resets
acceptance/SDK projects. Prior runs leave traces in the dedicated project; if
you need a clean baseline, clear only that project's own data via the documented
API (`DELETE /api/v1/projects/{id}/data?confirm=<slug>`).

### Real vs fault injection (be precise)

- **Real inference** (`evidence_class="real-ollama"`, `simulated=false`,
  `fault_injection=false`): traces
  `local.real.qwen.nonstream`, `local.real.qwen.stream`,
  `local.real.qwen.multiturn`, `local.real.llama.nonstream`. Actual Ollama calls
  to `qwen2.5:7b` / `llama3.1:8b`; real outputs; real token usage
  (`token_usage_source="provider_reported"`).
- **Fault injection** (never presented as real inference):
  - `local.fault.unreachable`: the **real provider** is pointed at
    `http://127.0.0.1:1`; connection fails → `LocalProviderUnavailableError`;
    metadata `fault_injection=true, inference_performed=false,
    real_model_inference=false`. Zero tokens, no output.
  - `local.fault.stub.*`: `fault-injection-stub` HTTP server (canned bytes, not a
    model) for `invalid_json`, `interrupted_stream`, `slow_timeout`, `http_500`,
    `malformed_usage`, and `no_usage_stream`. Runs carry
    `model/provider="fault-injection-stub"`, `stub=true`,
    `real_model_inference=false`, `evidence_class="fault-injection-stub"`.
    - `interrupted_stream` records partial text `"Partial answer "`, 2 chunks and
      **estimated** partial tokens (31/4/35 in the verified run).
    - `no_usage_stream` succeeds with **estimated** tokens (30/4/34) and
      `token_usage_source="estimated"` — the only successful estimated run.
    - `slow_timeout`, `invalid_json`, `http_500`, `malformed_usage` produce
      `0` tokens.

## Using the provider directly

```python
from local_provider import LocalOllamaProvider

with LocalOllamaProvider(model="qwen2.5:7b", timeout=180) as provider:
    # non-streaming
    result = provider.chat(
        [
            {"role": "user", "content": "What is 2 + 2?"},
            {"role": "assistant", "content": "4"},
            {"role": "user", "content": "Add 3. Reply with the integer only."},
        ],
        system="Reply with a single integer and nothing else.",
        temperature=0.0,
        max_tokens=8,
    )
    print(result.text, result.token_usage, result.token_usage_source)

    # streaming: ordered deltas, real usage in the final chunk
    stream = provider.stream_chat(
        [{"role": "user", "content": "Name three benefits of tracing LLM calls."}],
        system="You are concise.",
        temperature=0.2,
        max_tokens=70,
    )
    chunks = [chunk.text for chunk in stream]
    final = stream.result
    assert "".join(chunks) == final.text
    print(final.token_usage, final.token_usage_source, final.provider_timings)
```

Attach it to OpenSmith (see `e2e_local_model.py` for the full helper):

```python
from opensmith import OpenSmith

client = OpenSmith(base_url="http://127.0.0.1:18080", api_key="osm_live_...")
with client.trace("local.real.qwen.nonstream", thread_id=thread_id) as trace:
    with trace.run("agent.local.qwen.nonstream", run_type="agent", inputs={...}) as agent:
        with trace.run("llm.local.qwen.nonstream", run_type="llm",
                       model="qwen2.5:7b", provider="ollama", inputs={...}) as run:
            run.add_event("llm.request", {"model": "qwen2.5:7b", "provider": "ollama"})
            result = provider.chat(messages, system=system, temperature=0.0, max_tokens=8)
            run.add_event("llm.response", {"finish_reason": result.finish_reason})
            run.set_outputs({"text": result.text})
            run.set_token_usage(result.token_usage)
            run.set_metadata(result.to_run_metadata())
        agent.set_outputs({"answer": result.text})
client.flush()
```

`result.to_run_metadata()` records `token_usage_source`, `token_usage_detail`,
`real_model_inference`, `local_inference`, `cost_type="LOCAL_INFERENCE"`,
`billing`, `duration_ms`, `time_to_first_chunk_ms`, `provider_timings`,
`chunk_count`, `request_message_roles` and more. Exceptions raised inside
`with trace.run(...)` are captured by the SDK as `failed` runs with
`error.type` / `error.message` / `error.stack` / `error.code` — e.g.
`LocalProviderUnavailableError` (`local_provider_unavailable`),
`LocalProviderTimeoutError` (`local_provider_timeout`),
`LocalProviderHTTPError` (`local_provider_http_error`),
`LocalProviderProtocolError` (`local_provider_protocol_error`),
`LocalProviderStreamInterruptedError` (`local_provider_stream_interrupted`).

## Token source and cost rules (short version)

- `token_usage_source="provider_reported"` only when Ollama returns complete,
  well-typed `usage` (real counts). Missing/partial usage → `"estimated"` with a
  documented `ceil(chars/4)` heuristic and `token_usage_detail`; malformed usage
  → protocol error. Estimated is never labelled provider-reported.
- Local runs: backend `cost_estimate` = `status:"unpriced"`,
  `cost_type:"LOCAL_INFERENCE"`, `estimated_cost:null`, `currency:"N/A"`,
  `price_source:"Local Ollama inference — no cloud provider bill"`, reason names
  `LOCAL_INFERENCE`, `billing_note` explains no cloud bill. No priced count, no
  cloud cost sum contribution.
- Streaming order: client chunks == `outputs.streamed_chunks` == index-sorted
  `llm.chunk` event deltas == final text. The persisted `events` array may append
late update events out of `seq` order under concurrent Worker threads; sort by
`attributes.index` (see Known limitations). `cost_estimate.estimated_at` is
volatile; semantic fields are stable.

## Discovery / probe

```powershell
backend/.venv/Scripts/python.exe scripts/local_model/probe_ollama.py --model qwen2.5:7b --out probe_ollama_qwen.json
backend/.venv/Scripts/python.exe scripts/local_model/probe_ollama.py --model llama3.1:8b --out probe_ollama_llama.json
```

The probe is read-only with respect to Ollama storage (only `GET /api/version|tags|ps`
plus tiny inference calls); no pull/create/delete.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `OPENSMITH_WEB_URL` | `http://127.0.0.1:18080` | E2E / runner |
| `OPENSMITH_ADMIN_EMAIL`, `OPENSMITH_ADMIN_PASSWORD` | not shipped; set explicitly for an initialized stack | E2E / runner |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | provider / probe / E2E |
| `OLLAMA_MODEL` | `qwen2.5:7b` | provider default / probe |
| `OLLAMA_TIMEOUT` | `120` (s) | provider default |
| `LOCAL_MODEL_PRIMARY`, `LOCAL_MODEL_SECONDARY` | `qwen2.5:7b`, `llama3.1:8b` | E2E |
| `LOCAL_MODEL_UNREACHABLE_URL` | `http://127.0.0.1:1` | E2E unreachable fault |
| `LOCAL_MODEL_E2E_PROJECT` | `v0.1.1 Local Model E2E` | E2E |
| `LOCAL_MODEL_E2E_ARTIFACTS` | git-ignored local output directory | E2E / runner |
| `LOCAL_MODEL_E2E_TIMEOUT` | `180` (s) | E2E real-call timeout |
| `LOCAL_MODEL_E2E_DB_URL` | built from `.env` | E2E direct PostgreSQL check |
| `LOCAL_MODEL_E2E_NO_DB` / `--no-db` | unset | skip direct DB check (not recommended) |
| `LOCAL_MODEL_TEST_DATABASE_URL` | unset (runner uses `…@127.0.0.1:55432/opensmith_test_local` and passes it as `TEST_DATABASE_URL` to the backend test subprocess) | runner for backend pricing tests; never `opensmith_test` |

## Known limitations

- Trace/thread aggregate `cost_type` from SQL-backed queries is `UNPRICED` for
  local-only traces (reason names `LOCAL_INFERENCE`); per-run is
  `LOCAL_INFERENCE`. Changing that needs `queries.py`/`dashboard.py` changes
  (outside this example's scope; not done).
- DB `events` array order is not guaranteed; use chunk `index` /
  `outputs.streamed_chunks`.
- Runtime context is Ollama's 4,096 default in these runs (not the model
  metadata max); long prompts, tools/function calling, vision, embeddings,
  structured output, concurrency and non-Windows hosts were not tested.
- Local inference does not validate cloud provider billing, auth or stability;
  cloud provider execution is NOT_RUN. Do not expose unauthenticated Ollama to
  untrusted networks.

The local-model validation covered Ollama 0.40.25 with `qwen2.5:7b` and
`llama3.1:8b` only; other models, tools/function calling, vision, embeddings,
structured output, concurrency, non-Windows hosts and cloud providers are
unsupported or **NOT_RUN**. No compatibility guarantee is made beyond the
tested scope.
