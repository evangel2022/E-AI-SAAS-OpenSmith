# OpenSmith SDKs (v0.1.1)

Two zero-vendor-dependency SDKs for the OpenSmith ingestion protocol (`data_format_version: "1"`,
normative contract in [`docs/API.md`](../docs/API.md)). Both are **not published** to PyPI/npm in
v0.1.1 — build/install them from this repository. The v0.1.1 release is a hardened
Release Candidate, not a public-release GO; see
[release/v0.1.1/README.md](../release/v0.1.1/README.md).

| Path | Package | Runtime | Entry points |
|---|---|---|---|
| [`python/`](python/README.md) | `opensmith-sdk` (import `opensmith`) | Python >= 3.10, `httpx>=0.24,<1` | `OpenSmith`, `Trace`, `Run`, `use_client` helpers |
| [`typescript/`](typescript/README.md) | `opensmith-sdk` | Node >= 18, native `fetch`, zero runtime deps | `OpenSmith`, `Trace`, `Run`, ESM + CJS + types |

Shared docs:

- [`PROTOCOL_CONFORMANCE.md`](PROTOCOL_CONFORMANCE.md) — Python ↔ TypeScript wire mapping, retry/
  terminal/partial-success semantics, option/API mapping, intentional differences.
- [release/v0.1.1/README.md](../release/v0.1.1/README.md) — public release verification bundle,
  current status and known limitations. Raw internal SDK verification records are not part of the
  public repository; run the commands below to validate your own build.
- [`../examples/README.md`](../examples/README.md) — simulated support-agent demos (Python +
  TypeScript), simulated-latency note and real-model swap instructions.

Capabilities in both SDKs: nested `agent`/`llm`/`tool`/`retriever`/... runs with automatic
parent linking; thread propagation across turns; inputs/outputs/metadata/tags/events/token usage/
model/provider; exception capture + re-raise; feedback with idempotency, flush-first and bounded
`404 run_not_found` wait; bounded event buffer; batched background reporting; retries with
exponential backoff + jitter and `Retry-After`; 401/403/400/413/422 terminal; partial-success
handling; `flush()`/idempotent `shutdown()`; metrics and typed errors; disabled no-op mode.

## Quick commands

```powershell
# Python
python -m pip install -e sdks/python
python -m pytest sdks/python/tests            # 97 unit + 1 gated integration (skipped without env)

# TypeScript
cd sdks/typescript
npm install; npm test; npm run typecheck; npm run build
npm pack                                       # local tarball; not published

# Simulated examples (only an OpenSmith ingest key is needed; no LLM key)
python examples/python/agent_demo.py
cd examples/typescript; npm install; npm run demo

# Real-backend E2E (gated by env; see VERIFICATION.md)
python sdks/python/scripts/e2e_python.py
cd sdks/typescript; npm run e2e
```

Real E2E env: `OPENSMITH_BASE_URL`, `OPENSMITH_API_KEY`; optional read-API verification with
`OPENSMITH_PROJECT_ID` + `OPENSMITH_SESSION_COOKIE`. Both scripts print trace/run/thread/batch/job/
feedback IDs and never print the key or cookie. Example env: `OPENSMITH_DEMO_DELAY_MS` (default 80;
simulated local sleeps for meaningful latency charts; `0` disables).
