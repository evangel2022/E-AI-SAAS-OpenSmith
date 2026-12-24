# OpenSmith

**Observe · Trace · Analyze · Feedback · Govern**

**See what your agents did. Understand every step.**

English | [简体中文](README.zh-CN.md)

`v0.1.1 · Hardened Release Candidate` · `Self-hosted` · `Apache-2.0`

**Author:** Lei Meng · **Contact:** [evangel2022@163.com](mailto:evangel2022@163.com)

![OpenSmith — self-hosted observability for LLM and agent runs](docs/assets/readme/hero.svg)

> **Release status — v0.1.1 hardened Release Candidate.** OpenSmith v0.1.1 is intended for **controlled pilots and private evaluation**. It is **not** a public production GO: real public HTTPS, an independent third-party penetration test, remote CI execution, registry/transparency signing, legal and trademark clearance, external KMS/real offsite DR, and production topology/soak validation remain open. Read [Status, limitations & roadmap](#status-limitations--roadmap) before deploying beyond a pilot.

**Jump to:** [Why OpenSmith](#why-opensmith) · [What ships](#what-ships-in-v011) · [Screenshots](#screenshots-demo-data) · [How it works](#how-it-works) · [Architecture](#architecture--deployment) · [Quick start](#quick-start) · [Configuration](#configuration-reference) · [Operations](#operations--data-protection) · [FAQ](#faq--troubleshooting) · [Docs](#documentation-map)

---

## Why OpenSmith

Agents rarely fail in one place. A retriever returns the wrong document, a tool times out and is silently swallowed, an LLM call quietly retries, and the final answer looks plausible. Without a record of the execution, you are left reading application logs and guessing.

OpenSmith is a **self-hosted observability and analytics layer for LLM and agent runs**. It turns an agent execution into an inspectable evidence trail — a trace with nested runs, payloads, errors, events, usage and cost, and feedback — so you can see what happened, find where it went wrong, and make the next version better.

It is deliberately **not** an agent framework, model gateway, prompt IDE, or hosted cloud. You keep your agent stack and your data.

| The real problem | What that feels like | What OpenSmith gives you |
|---|---|---|
| **The agent execution is a black box** | The final answer is visible; the steps, tool outputs, and intermediate context are not. | A complete **Trace → Run** tree with inputs, outputs, errors, events, metadata, tags, model/provider, tokens and estimated cost. |
| **Multi-step call chains are hard to debug** | A failure in a nested tool or LLM call is buried in logs; parent/child timing and order are unclear. | Parent/child links, automatic timing and exception capture, a run-tree inspector, and per-run views for nested `agent`, `llm`, `tool`, `retriever` and other steps. |
| **Runs produce data, not analytic evidence** | There is no consistent way to answer "What is failing? How slow is it? What does it cost?" | A dashboard computed from real database rows: trace/run counts, success and error rates, P50/P95 latency, latency histogram, token trends, model and run-type distributions, cost estimates, and recent runs. |
| **Every framework traces differently** | Instrumentation is tied to one framework or one vendor SDK. | Framework-agnostic **Python and TypeScript SDKs** with the same wire protocol, plus **OTLP/HTTP trace ingestion** for existing OpenTelemetry instrumentation. |
| **Quality improvement needs feedback** | Human review and programmatic ratings live in spreadsheets, chat, or nowhere. | Run-level **feedback** — thumbs up/down, numeric score, comment, custom keys — from people or code, visible beside the run. |
| **Governance has no visibility** | You cannot answer who can see what, what changed, how long data is kept, or how to get it out. | Org roles and project isolation, hashed project-scoped API keys, redaction and payload limits, shared rate limits, a minimal audit trail, per-project retention, NDJSON export, data deletion, and encrypted backup/restore. |

### Five verbs, one loop

| Verb | What it means in v0.1.1 |
|---|---|
| **Observe** | Instrument any agent with the Python or TypeScript SDK, or send existing OpenTelemetry traces over OTLP/HTTP. Runs are captured with timing, payloads, events, exceptions, model/provider, tokens and cost estimate. |
| **Trace** | A first-class **Trace → Run** model: one trace groups a run tree; a **thread** groups traces across a conversation or workflow. Child-before-parent and late events converge; a handled tool failure can sit inside a still-successful parent. |
| **Analyze** | Dashboard aggregates are computed from actual rows, with empty data shown as `—`/null rather than invented numbers. Explore latency, reliability, token usage, model/run-type mix and reference cost across `24h`, `7d`, `30d`, `all` or a custom range. |
| **Feedback** | Attach a rating, score, comment and custom keys to any run; submit from the console, the SDKs, or the API. Feedback is idempotent where an idempotency key is supplied and is shown on Trace Detail and Thread Detail. |
| **Govern** | **Visibility and guardrails, not automated policy:** roles, project isolation, key lifecycle, redaction, limits, audit events, retention, export/delete and encrypted backups. OpenSmith does **not** automatically enforce policies, remediate failures, or make decisions for you, and it is **not** a compliance certification. |

---

## What ships in v0.1.1

### Observe & trace

- **Python SDK** (`opensmith-sdk`, import `opensmith`): context-managed nested runs, automatic parent linking via contextvars, timing, exception capture, events, metadata, tags, token usage, model/provider, feedback, bounded async batching, retries, idempotent flush and shutdown. Python 3.10+.
- **TypeScript SDK** (`opensmith-sdk`): the same wire protocol and tracing model for Node.js 18+, with zero runtime dependencies, ESM + CJS + type declarations, and sync/async callbacks.
- **OTLP/HTTP** trace ingestion: protobuf and JSON; spans map to runs and keep OTLP trace/span IDs and attributes. Only **traces** are accepted — gRPC, OTLP metrics and OTLP logs are not supported.
- **Eight run types**: `llm`, `tool`, `agent`, `chain`, `retriever`, `embedding`, `reranker`, `custom`; lifecycle states `pending`, `running`, and terminal `succeeded`, `failed`, `cancelled`, `interrupted`.
- **Reliable ingestion**: the API validates, redacts and writes a durable job in PostgreSQL in the same transaction, then returns `202`. A separate Worker materializes runs, traces, threads and feedback; at-least-once delivery has idempotent effects, bounded retries, dead letters, lease recovery, partial batch success and out-of-order tolerance.
- **Threads**: traces sharing a `thread_id` are ordered into one conversation/workflow timeline with runs, usage, cost and feedback.
- **Projects**: project-scoped data, keys and retention; a project selector scopes the console and dashboard.

### Analyze

- **Dashboard**: trace and run counts, success/error rate (succeeded or failed over all terminal runs; cancelled/interrupted are terminal but not failures), average and P50/P95 latency, cumulative latency histogram, token totals and breakdowns, model and run-type distribution, reference cost estimate, and recent runs.
- **Cost is an estimate, not a bill.** It is computed from reported usage and the bundled reference price table. `REFERENCE_ESTIMATE` is an estimate; `UNPRICED` is shown as unpriced and never counted as `$0`; local Ollama runs are labelled `LOCAL_INFERENCE` and excluded from cloud-cost sums. Treat every number as an estimate for engineering decisions, not an invoice.
- **Honest numbers**: when there are no terminal runs, rates and latency are empty rather than fabricated; data-quality bases are exposed alongside the aggregates.

### Feedback

- Run-level **thumbs up/down, numeric score, comment and custom keys**.
- Sources: `user`, `human`, and `programmatic`; API-key writes are forced to `programmatic`.
- Available from the Web console, both SDKs and the API; feedback is idempotent with an idempotency key and is visible on Trace Detail, Thread Detail and in read APIs.

### Govern — visibility, access control and operational controls

| Building block | What v0.1.1 actually provides |
|---|---|
| **Roles & isolation** | Organization roles `owner`, `admin`, `member`; members can read project data and export, while owners/admins manage projects, keys, org settings and destructive actions; data is scoped by organization and project. |
| **API keys** | Project-scoped `osm_live_...` keys with the `ingest` scope; shown in full once; stored as a hash; only prefix and last four characters are displayed later; rotate and revoke. Keys authenticate ingestion/OTLP/feedback, not Web administration. |
| **Redaction & limits** | Built-in sensitive-key/PII-field redaction plus `OPENSMITH_REDACT_KEYS`; long strings truncated with a visible marker; per-run, batch, OTLP, feedback and nginx-body size limits. |
| **Shared rate limits** | PostgreSQL-backed fixed-window limits survive API restarts: login failures (default 10 per 300 s per client IP + email), ingestion (6000/min per key), OTLP (1200/min per key), feedback (600/min), query (1200/min per user), export (60/min per user); `429` with `Retry-After` and `X-RateLimit-*`. |
| **Audit trail** | Minimal append-only `audit_events` for auth, administration and destructive actions; queryable by owners/admins through `GET /api/v1/organizations/{org_id}/audit-events` with pagination/filtering. There is no audit console page in v0.1.1. |
| **Retention, export & delete** | Per-project `retention_days` (1–3650, or unset to keep), Worker maintenance, streaming NDJSON export, and project-data deletion with typed confirmation. Retention is best-effort, not secure erasure; backups are not rewritten. |
| **Backup & recovery** | Encrypted `.osmbackup` backups by default (AES-256-CBC + HMAC-SHA256, PBKDF2-HMAC-SHA256 600,000 iterations) with a separate 256-bit key; manifest row counts; wrong key or tampered file rejected before the database is touched; restore verifies counts and `/ready`. |
| **Health & HTTPS path** | `/api/v1/health` (liveness), `/api/v1/ready` (database, migration head, Worker heartbeat), Worker health check, and a production Caddy + automatic ACME edge in `deploy/https/` for when you have a real domain. Real public-CA HTTPS is not validated in this RC. |

**Not implemented in v0.1.1:** automatic governance or auto-remediation, a policy engine, SSO/SCIM, MFA, fine-grained RBAC, alerting, evaluation datasets, prompt management, HA/multi-replica deployment, ClickHouse, object storage for large multimodal attachments, or enterprise compliance certification. See [Status, limitations & roadmap](#status-limitations--roadmap).

### Local models & the web console

- **Real local-model example (Ollama)**: `examples/local_model/` calls a local Ollama runtime over its OpenAI-compatible API — non-streaming and streaming, multi-turn, provider-reported vs explicitly estimated usage, timeouts and fault traces — and reports results through the Python SDK. The bundled entries cover `qwen2.5:7b` and `llama3.1:8b`; **no model is downloaded by OpenSmith** and no cloud provider is required.
- **Web console** (React + TypeScript + Vite + Tailwind, dark-first with a light theme): Login / first-run Bootstrap, **Dashboard**, **Trace Explorer** (search, status/run-type/model/thread/time filters, pagination), **Trace Detail** (run tree + inspector tabs for overview, inputs, outputs, error, events, metadata, usage, feedback), **Threads** and **Thread Detail**, **Projects**, **API Keys**, and **Settings** (profile, password, organization, appearance, platform/OTLP setup, data & danger zone).

---

## Screenshots (DEMO data)

These are real captures of the v0.1.1 Web console running on the hardened stack, using **synthetic DEMO data** seeded through the real ingestion API. The project name, users, run names, model labels, token counts, costs and feedback are demo fixtures — no customer data, real API keys or personal data is shown. The screenshots are illustrative, not a benchmark.

![Dashboard — traces, runs, reliability, latency, tokens, estimated cost, model mix and recent runs](docs/assets/readme/dashboard.png)

*Dashboard — real aggregates and trends over a selected project and time range. Metrics are computed from stored rows; unpriced runs are excluded from cost and counted explicitly.*

| Trace Explorer — search, filters and pagination | Trace Detail — run tree and inspector |
|---|---|
| ![Trace Explorer with synthetic DEMO data](docs/assets/readme/trace-explorer.png) | ![Trace Detail with synthetic DEMO data](docs/assets/readme/trace-detail.png) |

| Thread Detail — conversation timeline and feedback | API Keys — project-scoped, masked keys and lifecycle |
|---|---|
| ![Thread Detail with synthetic DEMO data](docs/assets/readme/thread-detail.png) | ![API Keys with synthetic DEMO data](docs/assets/readme/api-keys.png) |

| First-run login | Light theme |
|---|---|
| ![OpenSmith login screen](docs/assets/readme/login.png) | [Settings in light theme](docs/assets/readme/settings-light-theme.png) — the console is dark-first and supports a light theme. |

---

## How it works

![OpenSmith workflow diagram: instrument, ingest and queue, process and persist, explore and act](docs/assets/readme/workflow.svg)

1. **Instrument** — your agent runs and reports run events, spans or feedback through the Python/TypeScript SDK or an OTLP/HTTP exporter.
2. **Ingest & queue** — the FastAPI API authenticates the project key, validates the payload, redacts sensitive fields, applies rate and size limits, and writes a durable `ingestion_jobs` row plus the batch idempotency record in one PostgreSQL transaction. It returns `202 Accepted`.
3. **Process & persist** — the Worker claims jobs (`FOR UPDATE SKIP LOCKED`), upserts runs and feedback, recomputes trace aggregates and thread summaries, and runs timeout, retention and job-maintenance work. `202` means **durably queued, not yet queryable**.
4. **Explore & act** — the Web console reads the API to show the run tree, inputs/outputs, errors, events, tokens, cost estimate, analytics, threads and feedback. Agents and the console never write runs inline.

**Why this shape?** It separates *accepted* from *persisted*: ingestion stays fast and durable, transient Worker or database issues do not lose accepted work, and out-of-order events can be applied safely by ingestion sequence. Reliability is at-least-once with idempotent effects; duplicate `batch_id`/event IDs are deduplicated for the configured replay window (default 24 h). Retries are bounded and exhausted jobs become dead letters with a defined retention. The accepted status does not require Redis, Kafka, or a separate analytics store.

---

## Architecture & deployment

![OpenSmith deployment architecture: web, api, worker and PostgreSQL inside one Docker Compose host](docs/assets/readme/architecture.svg)

One Docker Compose stack on one host: a nginx/React **web** tier, a FastAPI **api**, an independent **worker**, and **PostgreSQL 16**. PostgreSQL is the only stateful service and holds both the durable ingestion queue and the observability data. Defaults are `8080` (web), `8000` (API, loopback only), and `5432` (PostgreSQL, loopback only); the validation `.env` used for this audit overrides them to `18080`, `18000`, and `55433`.

| Service | Image (built locally; not published to a registry) | Role | Host binding (default) | Health |
|---|---|---|---|---|
| `web` | `opensmith-web:0.1.1-public` from `frontend/` | nginx serves the SPA, reverse-proxies `/api/` to `api:8000`, adds security headers, caps bodies at 5 MiB | `${OPENSMITH_WEB_BIND:-0.0.0.0}:${OPENSMITH_WEB_PORT:-8080}` → `:80` | HTTP `/` and `/healthz` inside the container |
| `api` | `opensmith-api:0.1.1-public` from `backend/` (flattened by `deploy/api-flat/`) | FastAPI: auth/CSRF, projects/keys, ingestion, reads, analytics, export/delete, OTLP/HTTP; runs migrations on start | `127.0.0.1:${OPENSMITH_API_PORT:-8000}` → `:8000` | `GET /api/v1/health` |
| `worker` | same image as `api`; entrypoint `python -m app.worker` | Durable queue consumer: materializes runs/traces/threads/feedback, recomputes aggregates, timeouts, retention, heartbeat | none | `python -m app.worker --check` |
| `postgres` | `opensmith-postgres:0.1.1-public` from `deploy/postgres/` (PostgreSQL 16) | System of record + durable queue; volume `opensmith_pgdata` | `127.0.0.1:${OPENSMITH_POSTGRES_PORT:-5432}` → `:5432` | `pg_isready` |

**Startup order:** `postgres` healthy → `api` starts and applies Alembic migrations → `api` healthy → `worker` and `web` start. The API container applies migrations to `head` before serving; the Worker and Web wait for it. Migration head in v0.1.1 is `0002_security_hardening` (after `0001_initial`). Fresh installs and in-place `0001 → 0002` upgrades are covered by backend tests. Do not run the Worker manually against an unmigrated database.

**Deployment boundary.** One stack per host. The Compose file fixes the project/volume/network names; a second stack on the same host can collide on names, ports or, worse, attach to the same data volume. For a disposable test or restore rehearsal, use an isolated host/VM or deliberately override `COMPOSE_PROJECT_NAME`, `OPENSMITH_PG_VOLUME`, `OPENSMITH_NETWORK` and the three ports (see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)). There are no Helm charts, multi-host deployments, managed PostgreSQL, or multiple API/Worker replicas in v0.1.1.

**Hardened images.** The three `*-public` images are built locally from pinned base digests with offline APK patches and pinned dependencies; they are recorded in the image lock and bound in the release bundle. They are **not** pushed to Docker Hub, GHCR, or any registry. Prebuilt image tarballs are separate release assets, not committed to Git. `docker compose up -d --build` is the reproducible source path; builds need network access to pull bases and install dependencies, while the running stack needs no outbound network.

**Migrations and operations:** `docker compose exec api alembic current|heads|history --verbose`; upgrades run automatically on API start; a supported rollback is restoring a pre-upgrade backup with the previous release, not relying on `alembic downgrade`. Full runbook: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## Quick start

A fresh install using `.env.example` defaults opens at **<http://localhost:8080>** (API at `http://127.0.0.1:8000/api/v1`, PostgreSQL at `127.0.0.1:5432`). If your `.env` uses other ports — the validated demo stack in this audit uses **18080 / 18000 / 55433** — substitute your `OPENSMITH_WEB_PORT` below.

### Requirements

| Requirement | Notes |
|---|---|
| **Docker Desktop / Docker Engine with Compose v2** | Verify with `docker compose version`. Compose v1 (`docker-compose`) is not supported. |
| **Operating system** | **Windows 11 + WSL2** and **Linux/WSL (Ubuntu 20.04)** are the validated paths. **macOS is not validated**; other OSes/architectures are not validated. Images are built for `linux/amd64`. |
| **PowerShell 7+** | `pwsh` is required for `scripts/quickstart.ps1`, `backup.ps1`, `restore.ps1`; Windows PowerShell 5.1 is not sufficient. Node.js is also needed for the PowerShell backup crypto helper. |
| **bash + OpenSSL or Python 3** | For `scripts/quickstart.sh`, `backup.sh`, `restore.sh` on Linux/WSL. |
| **Host ports** | Free `8080`, `8000` (loopback) and `5432` (loopback) by default — or change them in `.env`. |
| **A modern browser** | For the Web console. |
| **Resource guidance** | v0.1.1 makes **no certified minimum sizing or capacity claim**. Plan a single host for your own ingestion volume and retention, and watch PostgreSQL size/WAL, connections, Worker queue depth, host disk, and backup/export storage. No HA or 24×7 SLA is offered; run a pilot and measure on your workload. |
| **For development only** | Python 3.11+ (3.12 recommended for backend parity), Node.js 22+ for frontend, Node.js 18+ for the TypeScript SDK. |

### 1. Clone and configure

```bash
git clone https://github.com/evangel2022/E-AI-SAAS-OpenSmith.git
cd E-AI-SAAS-OpenSmith
```

The easiest path is the quickstart script — it creates `.env` from `.env.example` **only if `.env` is missing**, generating a random 64-hex-character `OPENSMITH_SECRET_KEY` and 48-hex-character `POSTGRES_PASSWORD`. An existing `.env` is reused untouched.

```powershell
# Windows 11 — PowerShell 7+
./scripts/quickstart.ps1
```

```bash
# Linux / WSL
bash scripts/quickstart.sh
```

Prefer manual control? Copy `.env.example` to `.env` and replace both required secrets with random values you generate locally; never commit `.env`:

```bash
cp .env.example .env
# Replace in .env:
#   POSTGRES_PASSWORD     URL-safe random, e.g.  openssl rand -hex 24
#   OPENSMITH_SECRET_KEY  at least 32 random chars, e.g.  openssl rand -hex 32
#   OPENSMITH_COOKIE_SECURE=true   once you serve over HTTPS
docker compose up -d --build
```

Windows PowerShell: `Copy-Item .env.example .env`, then edit the same two values (or use `quickstart.ps1`, which generates them). `POSTGRES_PASSWORD` must be URL-safe because it is interpolated into the database URL; changing it later does not change an already-initialized volume. Use the exact secrets already in `.env` for an existing volume.

Both quickstart scripts run `docker compose up -d --build`, wait for `web` and `worker` health (up to 4 minutes), and print the Web URL. `-NoBuild` (PowerShell) starts existing images; `-Foreground` runs attached. First build can take several minutes and needs network access.

### 2. Verify health and readiness

```bash
docker compose ps
curl -sS http://localhost:8080/api/v1/health
curl -sS http://localhost:8080/api/v1/ready
docker compose exec api alembic current
```

- `docker compose ps` should show `postgres`, `api`, `worker` and `web` running and healthy. Allow 20–40 s for start periods.
- `/api/v1/health` is liveness only: API process responding, version and time, no database access.
- `/api/v1/ready` checks database connectivity, migration head and Worker heartbeat. It returns `503` when the database or migration check fails; if only the Worker heartbeat is stale/missing it returns **HTTP 200 with `status: "degraded"`**. A just-started Worker can show `degraded` for a few seconds. Worker status values are `ok`, `stale`, `unknown`.
- Migration head: `0002_security_hardening`.

```json
{
  "status": "ok",
  "version": "0.1.1",
  "checks": {
    "database": "ok",
    "migrations": "ok",
    "worker": {"status": "ok", "last_seen_at": "2026-12-24T14:00:55Z"}
  }
}
```

`/health` can be OK while `/ready` is degraded or `503`, and Docker's `restart: unless-stopped` reacts to container exit — not to an `unhealthy` status. Inspect the logs instead of assuming a restart will fix a hung Worker.

### 3. Bootstrap the first administrator

Open **<http://localhost:8080>** (or your Web port). Before any user exists, the console redirects to `/bootstrap` and asks for email, display name, password and organization name. Submitting creates:

- the first user, flagged as **instance administrator**;
- one organization, with that user as **owner**;
- a default workspace.

The API has no default login and no default credentials. Password rules: 10–200 characters. After the first user exists, bootstrap returns `409 bootstrap_completed`; there is no email verification or self-service password reset. Keep at least two administrator credentials safe. Further users are created by an instance administrator via `POST /api/v1/admin/users` (see [docs/API.md](docs/API.md)).

### 4. Create a project and an API key

1. In the console, open **Projects** and create a project (for example, `support-demo`). Ingestion requires a project.
2. Open **API Keys**, select that project, and choose **Create API key**.
3. Copy the full `osm_live_...` key **immediately** — it is shown once. Later only a prefix and the last four characters are displayed.
4. Put the key and Web origin into the producer's environment; never commit them:

```powershell
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:8080"   # 18080 for this audit's validation stack
$env:OPENSMITH_API_KEY  = "osm_live_your_project_key"
```

```bash
export OPENSMITH_BASE_URL=http://127.0.0.1:8080
export OPENSMITH_API_KEY=osm_live_your_project_key
```

API keys are scoped to the project and the `ingest` scope: they can send runs, OTLP spans and feedback, but cannot administer the console. Rotate or revoke keys in **API Keys**; rotate immediately revokes the old key. Keys are stored hashed — OpenSmith does not keep the full key.

### 5. Run an agent workflow

**Fastest check — the runnable Python demo.** From the repository root:

```bash
python -m pip install -e sdks/python
python examples/python/agent_demo.py
```

The demo runs a two-turn support-agent workflow with nested `agent → retriever / tool / llm` runs, a handled tool failure, simulated token usage and feedback. It is deliberately **simulated**: the mock model `mock-llm-v1` makes no external call, and simulated latency/tokens are labelled in metadata. It still performs real HTTP ingestion into **your** OpenSmith stack. See [examples/README.md](examples/README.md).

**Bring your own agent — minimal Python SDK pattern:**

```python
from opensmith import OpenSmith

client = OpenSmith(
    base_url="http://127.0.0.1:8080",       # or omit to use OPENSMITH_BASE_URL
    api_key="osm_live_your_project_key",    # or omit to use OPENSMITH_API_KEY
)

with client.trace("support-turn", thread_id="thread-42") as trace:
    with trace.run(
        "support-agent",
        run_type="agent",
        inputs={"question": "Where is my order A-1001?"},
    ) as agent:
        with trace.run(
            "llm.draft_reply",
            run_type="llm",
            model="your-model",
            provider="your-provider",
        ) as llm:
            # Call your model here, then record what actually happened.
            answer = "Your order has shipped and should arrive in 2 business days."
            llm.set_outputs({"text": answer})
            llm.set_token_usage(input_tokens=120, output_tokens=48)

        agent.add_event("agent.completed", {"ok": True})
        agent.set_outputs({"answer": answer})

client.flush()                                                    # send pending runs
client.feedback(agent.id, "quality", score=1, comment="grounded and helpful")
client.shutdown()                                                 # flush, stop reporter, close HTTP
```

Nested `with trace.run(...)` blocks auto-link parents; an exception escaping a block marks that run `failed` and records type/message/stack, while a parent that catches it can still succeed. `flush()` and `shutdown()` are required before process exit. Full API: [sdks/python/README.md](sdks/python/README.md).

**TypeScript / Node.js** — build the SDK from the repository (it is not published to npm), then install the example or depend on it via `file:`:

```powershell
cd sdks/typescript; npm ci; npm run build; cd ../..
cd examples/typescript; npm install
$env:OPENSMITH_BASE_URL = "http://127.0.0.1:8080"
$env:OPENSMITH_API_KEY  = "osm_live_your_project_key"
npm run demo
```

```ts
import { OpenSmith } from "opensmith-sdk";

const client = new OpenSmith({
  baseUrl: "http://127.0.0.1:8080",
  apiKey: "osm_live_your_project_key",
});

let rootRunId: string | undefined;
await client.trace({ name: "support-turn", threadId: "thread-42" }, async (trace) => {
  await trace.run({ name: "support-agent", runType: "agent", inputs: { question: "Where is my order?" } }, async (agent) => {
    rootRunId = agent.id;
    await trace.run({ name: "llm.draft_reply", runType: "llm", model: "your-model", provider: "your-provider" }, async (llm) => {
      llm.setOutputs({ text: "Your order has shipped." });
      llm.setTokenUsage({ inputTokens: 120, outputTokens: 48 });
    });
    agent.setOutputs({ answer: "Your order has shipped." });
  });
});

await client.feedback(rootRunId!, { key: "quality", score: 1, comment: "grounded and helpful" });
await client.shutdown();
```

Full API: [sdks/typescript/README.md](sdks/typescript/README.md). Both SDKs are **not published to PyPI/npm** in v0.1.1; install from the repository or a local build. Use the distribution name `opensmith-sdk` — do not install an unrelated bare `opensmith` package.

**Existing OpenTelemetry instrumentation — OTLP/HTTP:**

```bash
export OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:8080/api/v1/otlp"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"
export OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer osm_live_your_project_key"
```

The exporter appends `/v1/traces`, so OpenSmith receives `POST /api/v1/otlp/v1/traces`. Send to the **Web origin**, not directly to the API port. OTLP/HTTP with protobuf or JSON traces is supported; gRPC, metrics and logs are not. Each span maps to a run and keeps its OTLP trace/span identity, attributes and resource metadata. See [docs/API.md](docs/API.md) §7.

**Real local inference — Ollama example:** with Ollama already running on `127.0.0.1:11434` and `qwen2.5:7b` / `llama3.1:8b` already present, `examples/local_model/` exercises real non-streaming, streaming and multi-turn calls plus fault traces through the Python SDK, and verifies the read API and dashboard. OpenSmith does not download models. Full prerequisites and honesty notes: [examples/local_model/README.md](examples/local_model/README.md).

### 6. See the trace

Open **Trace Explorer** (or the **Dashboard** for the selected project) and refresh after a moment. Ingestion is asynchronous: a `202` response means the job is durably queued, and the Worker persists it shortly after. If data does not appear:

- confirm the API key belongs to the project selected in the console;
- check `/ready` and `docker compose logs --tail=100 worker api`;
- widen the Dashboard range — it defaults to **24h**, and filters use UTC `start_time` while the UI displays local time;
- wait for the Worker heartbeat to turn `ok`.

---

## Configuration reference

`.env` is read by Docker Compose and is git-ignored. Copy `.env.example`, replace placeholders, and never commit real secrets. The table shows defaults from `.env.example` / Compose; the full annotated list — including backend-only and tooling variables — is in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

| Variable | Default | Purpose / security note |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | `opensmith` | Compose project name. |
| `OPENSMITH_WEB_BIND` | `0.0.0.0` | Host bind for Web. Set to `127.0.0.1` behind a local TLS proxy or firewall it. |
| `OPENSMITH_WEB_PORT` | `8080` | Public Web origin (SPA + `/api` + OTLP proxy). The audit `.env` uses `18080`. |
| `OPENSMITH_API_PORT` | `8000` | Loopback-only direct API port; SDKs/OTLP should normally use the Web origin. |
| `OPENSMITH_POSTGRES_PORT` | `5432` | Loopback-only PostgreSQL port for operations tooling. The audit `.env` uses `55433`. |
| `POSTGRES_USER` / `POSTGRES_DB` | `opensmith` / `opensmith` | Database role and database name. |
| `POSTGRES_PASSWORD` | **required** | URL-safe random value (e.g. 48 hex chars). Only applied when the volume is first initialized. |
| `OPENSMITH_SECRET_KEY` | **required** | At least 32 random characters; signs session tokens. Changing it invalidates existing sessions. Keep a copy outside the repo. |
| `OPENSMITH_ENV` | `production` | Runtime label; production rejects the built-in development secret. |
| `OPENSMITH_COOKIE_SECURE` | `false` | Set `true` whenever browsers reach OpenSmith over HTTPS; with `true` over plain HTTP login cannot stick. |
| `OPENSMITH_TRUST_PROXY_HEADERS` | `true` | Trust `X-Real-IP`/first `X-Forwarded-For` for login throttling and audit IP attribution. Safe behind the shipped nginx (which overwrites them); set `false` if the API is directly reachable without a sanitizing proxy. |
| `OPENSMITH_MAX_PAYLOAD_BYTES` | `262144` | Sanitized per-run payload cap (256 KiB); larger events are rejected with `payload_too_large` or OTLP partial success. |
| `OPENSMITH_MAX_BATCH_BYTES` / `OPENSMITH_MAX_BATCH_EVENTS` | `1048576` / `500` | Batch body and event caps. |
| `OPENSMITH_OTLP_MAX_BODY_BYTES` | `4194304` | OTLP request body cap (4 MiB). |
| `OPENSMITH_JOB_MAX_ATTEMPTS` | `8` | Retry attempts before a retryable ingestion failure becomes a dead letter. |
| `OPENSMITH_RUN_TIMEOUT_SECONDS` | `86400` | Non-terminal runs older than 24 h are marked `interrupted` (`run_timeout`). |
| `OPENSMITH_RETENTION_SCAN_SECONDS` | `300` | Worker maintenance cadence. |
| `OPENSMITH_JOB_RETENTION_HOURS` | `24` | Prunes succeeded jobs and batch replay records; also the default replay-dedupe window. |
| `OPENSMITH_RATE_LIMIT_INGEST_PER_MINUTE` / `_OTLP_` / `_FEEDBACK_` | `6000` / `1200` / `600` | Shared per-key/per-identity fixed-window limits. |
| `OPENSMITH_RATE_LIMIT_QUERY_PER_MINUTE` / `_EXPORT_` | `1200` / `60` | Per-Web-user query and export limits. |
| `OPENSMITH_REDACT_KEYS` | empty | Extra comma-separated sensitive key names to redact, in addition to the built-in list. |
| `OPENSMITH_PRICES_PATH` | empty | Optional custom reference price table mounted into **both** `api` and `worker`; an invalid table can dead-letter cost jobs. Leave unset for the bundled table. |

**Fixed limits not settable through `.env`:** nginx request cap **5 MiB**, single-run create/patch **512 KiB**, feedback **64 KiB**. Login throttle default is **10 failed attempts per 300 s** per client IP + normalized email. `OPENSMITH_LOGIN_MAX_ATTEMPTS` and some other backend settings are accepted only when running the backend directly or through a Compose override, not via the shipped `x-backend-env`; see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §3.5.

**Security notes:** use URL-safe database passwords; do not expose `OPENSMITH_API_PORT` or `OPENSMITH_POSTGRES_PORT` publicly; keep `OPENSMITH_COOKIE_SECURE=true` with HTTPS and a trusted edge; keep `.env`, backup keys, and `.osmbackup` files out of Git; do not paste `docker compose config` output (it renders secrets) into issues. For any non-local deployment, read [SECURITY.md](SECURITY.md) and [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §12–§13 first; the supported production TLS path is [deploy/https/README.md](deploy/https/README.md), which is **not validated against a real public CA/domain** in this release.

---

## Operations & data protection

### Logs, stop and restart

```bash
docker compose logs -f api worker web postgres
docker compose logs --tail=200 api worker
docker compose ps
docker compose restart worker
docker compose down                         # stop; KEEPS opensmith_pgdata and all data
```

> **Never run `docker compose down -v` on an instance you care about.** It removes the `opensmith_pgdata` volume and **erases the entire database** — users, projects, keys, traces, feedback and audit rows. The same applies to `docker volume rm opensmith_pgdata` and Docker Desktop volume cleanup/reset. Back up first and test restores on a disposable stack. The Compose file does not configure Docker log rotation; configure `json-file` limits or an external log driver for long-running instances, and keep backups/exports off the Docker VM disk.

Nothing deletes data on stop, image rebuild, or uninstall. Export/delete and retention are explicit operator actions.

### Backup and restore (encrypted by default)

v0.1.1 backups are **AES-256-CBC + HMAC-SHA256** envelopes (PBKDF2-HMAC-SHA256, 600,000 iterations) with a JSON manifest: app version, Alembic revision, per-table row counts and dump SHA-256. The **key is separate** from the backup; losing it makes encrypted backups unrecoverable. Choose an explicit protected key path **outside the repository** (as in the examples below); never store the key beside the backup or in Git.

```powershell
# Windows — PowerShell 7+, Node.js required for the crypto helper
./scripts/generate-backup-key.ps1 -OutFile "$env:USERPROFILE\opensmith-secrets\backup-key"   # once; store a copy in a password manager
./scripts/backup.ps1 -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"                 # -> backups/opensmith-<UTC>.osmbackup
./scripts/restore.ps1 -File .\backups\opensmith-<UTC>.osmbackup -KeyFile "$env:USERPROFILE\opensmith-secrets\backup-key"
```

```bash
# Linux / WSL — bash + OpenSSL + Python 3
./scripts/generate-backup-key.sh --out "$HOME/.opensmith-backup-keys/backup-key"
./scripts/backup.sh --key-file "$HOME/.opensmith-backup-keys/backup-key"
./scripts/restore.sh ./backups/opensmith-<UTC>.osmbackup --key-file "$HOME/.opensmith-backup-keys/backup-key"
```

- `backup.*` runs `pg_dump -Fc` against the live `postgres` service; a consistent snapshot is taken while API and Worker keep running. Output defaults to `backups/opensmith-<UTC>.osmbackup`; pass an out directory to keep copies off the host. `-Plaintext`/`--plaintext` is for local compatibility only and warns loudly.
- `restore.*` is **destructive and replaces all database data**. It validates the file and key *before* stopping `api`/`worker`; wrong key and tampered/truncated files fail closed. It prompts `RESTORE` (`-Force`/`--force` bypasses), stops API/Worker, runs `pg_restore --clean --if-exists --no-owner --single-transaction`, restarts, waits for `/ready`, and compares restored row counts with the manifest. Same-version restores are the supported path; restoring a v0.1.0 plaintext backup does not preserve v0.1.1 audit/rate-limit rows. Restore is not a selective merge. Test on a disposable stack first.
- Backups contain the whole database, including user emails, password hashes, API-key hashes, trace payloads and audit rows; treat them as highly sensitive. They do not contain `.env`, `OPENSMITH_SECRET_KEY` or the backup key. Backups are not rewritten when data is deleted or retention removes it.
- `generate-backup-key.*` refuses paths inside `backups/`, reserved internal directories, `.git/` or any non-ignored working-tree path. Its default is a git-ignored scratch path; for real keys use an explicit protected path outside the repository and store the key separately.

Full procedure, recovery from a lost volume, and isolated-stack rehearsal: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §8. The public signature bundle also records a notices-bundle tree hash; see [Release verification & signing](#release-verification--signing).

### Export, delete and retention

- **Export:** **Settings → Data & danger zone** → export project data as streaming NDJSON (`GET /api/v1/projects/{project_id}/export`). It includes trace/run records, feedback and export metadata; it does **not** include API-key hashes or session tokens. Export rate limit: 60/min per user.
- **Delete:** **Settings → Data & danger zone** → delete project data permanently, with typed confirmation. The API cancels queued ingestion for the project, deletes traces/runs/feedback, and returns counts. Deletion does not rewrite existing backups; late in-flight jobs may need a second delete after the queue drains.
- **Retention:** set per project under **Projects** or via `PATCH /api/v1/projects/{id}` with `retention_days` = `1..3650` or `null` (keep indefinitely; default). The Worker runs maintenance at startup and every `OPENSMITH_RETENTION_SCAN_SECONDS` (default 300 s). Age is based on trace `start_time`, so a long-running trace can expire sooner than expected; deletion can lag up to one scan interval; queued jobs are not cancelled by retention; and deleted rows may persist in PostgreSQL pages/WAL, backups and Docker disk. It is **best-effort maintenance, not compliance-grade erasure or legal hold**.

### Update and rollback

1. **Back up first** (encrypted), copy the `.osmbackup` and `.env` off-host, and store the backup key separately. Record the current source revision, `docker compose ps` and `alembic current`.
2. Read [CHANGELOG.md](CHANGELOG.md); update the source; compare `.env.example` with your `.env` for new variables.
3. `docker compose up -d --build`; the API applies pending migrations on start.
4. Verify `/ready`, logs, login, dashboard, a test trace and another backup.
5. If migrations or health fail, stop restarting against a half-migrated database: capture logs, restore the pre-upgrade backup with the previous release, and start that release. `alembic downgrade` is not a general rollback plan and is not exercised by this runbook. PostgreSQL major upgrades are not automated.

---

## Development & tests

Contributor workflow and conventions: [CONTRIBUTING.md](CONTRIBUTING.md). The commands below are the repository's documented checks; the audit did not modify application/runtime/dependency code and did not run the full suite in this README pass. The results in the table are **test evidence from the release-hardening run on the final `*-public` images** — not a certification, guarantee, or third-party security assessment.

```bash
# Backend — real PostgreSQL 16 on a DEDICATED TEST database.
# The suite drops/recreates that database's public schema: NEVER point this at real data.
docker run --rm -d --name opensmith-test-pg \
  -e POSTGRES_USER=opensmith -e POSTGRES_PASSWORD=opensmith_test_password \
  -e POSTGRES_DB=opensmith_test -p 127.0.0.1:55432:5432 postgres:16-alpine
cd backend && python -m venv .venv
# Windows: .venv\Scripts\activate    POSIX: source .venv/bin/activate
pip install -r requirements-dev.txt
# Windows PowerShell: $env:TEST_DATABASE_URL = "postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test"
export TEST_DATABASE_URL=postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test
pytest

# Frontend
cd frontend && npm ci
npm run dev            # proxies /api to http://127.0.0.1:8000 by default; set VITE_API_PROXY_TARGET for another API port
npm run typecheck && npm run test:run && npm run build

# SDKs
cd sdks/python && pip install -e ".[dev]" && pytest
cd ../typescript && npm ci && npm run build && npm test
```

| Evidence area | Result recorded for the v0.1.1 hardened images | Scope / caveat |
|---|---|---|
| Backend | **241 passed** | pytest against real PostgreSQL 16 test DB; ~477 s. |
| Frontend | typecheck 0 errors; **81/81** Vitest; build OK | Component/logic tests; real-browser acceptance is separate. |
| Python SDK | **97 passed**, 1 skipped | Mock/local HTTP tests; not a cloud-provider test. |
| TypeScript SDK | **91 passed**; typecheck + build | Local mock HTTP server. |
| OTLP live | **8/8** | Real OTLP/HTTP exporter path. |
| Local model | **727/727 checks** | Real Ollama calls with `qwen2.5:7b` and `llama3.1:8b`; not cloud-provider billing/stability. |
| Chromium browser acceptance | **9/9** on final images | Synthetic seeded DEMO data. The full Chromium/Firefox/WebKit matrix was exercised on the earlier RC, not re-run on the final hardened base. |
| Internal security regression | 17/17; 81/81 (incl. API restart); 273/273 main + 273/273 isolated | Internal tests only; **not** an independent penetration test or certification. |
| Reliability & DR | Worker crash recovery: 4,000 runs, 58.4 s, 0 dead letters/duplicates; DR **65/65** checks | Single drills; measured RPO 3.51 s / RTO 37.78 s on one synthetic 39-row drill — observations, not SLA promises. |
| Local HTTPS | 51/51 verifier + 44/44 runner | Caddy internal CA on loopback; **not** public CA/domain validation. |
| Signing / SBOM | 35/35 verification; 20/20 negative tests; 10/10 SBOM valid | Detached offline local-key signatures; no registry-attached signatures, Rekor, OIDC or SLSA. |
| Image vulnerability scan | API **0C/0H**; Web **0C/0H** + 1 Medium (`zlib`); PostgreSQL **0C/0H**; API/PostgreSQL each 1 Unknown (`krb5`) | Trivy 0.77.0, DB `2026-12-24T07:22:07Z`. **Newest-DB rescan is pending**; not proof about later CVEs. |

**Not claimed:** remote GitHub Actions execution (workflow exists; no hosted run evidence), 24×7 soak, HA/failover, production load/throughput targets, cloud-provider cost accuracy, or independent security certification. Real-stack browser acceptance, backup/restore and runtime checks are not run in hosted CI.

---

## FAQ & troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `docker compose up` fails: `Set POSTGRES_PASSWORD in .env` / `Set OPENSMITH_SECRET_KEY in .env` | Required variable missing or empty in `.env` | Copy `.env.example` to `.env`, fill both with random values (or use the quickstart scripts). Do not use placeholder strings for a real deployment. |
| `bind: address already in use` for 8080 / 8000 / 5432 | Another process or stack owns the port | Find and stop the owner (`netstat -ano | findstr :8080` on Windows; `lsof -i :8080` on Linux), or change `OPENSMITH_WEB_PORT` / `OPENSMITH_API_PORT` / `OPENSMITH_POSTGRES_PORT` in `.env` and run `docker compose up -d`. |
| API logs: `password authentication failed for user "opensmith"` | `POSTGRES_PASSWORD` in `.env` differs from the password the existing `opensmith_pgdata` volume was initialized with (e.g. changed later) | Restore the original URL-safe password in `.env`, or `ALTER ROLE` inside PostgreSQL and update `.env` to match, then restart API/Worker. Recreating the volume fixes it **only by deleting data** — back up first. |
| `/ready` returns 503 or “database unavailable” | PostgreSQL not healthy, wrong password, wrong URL-escaped password, disk/volume problem, or migration mismatch | `docker compose ps postgres`; `docker compose logs postgres api`; check disk with `docker system df`; confirm `POSTGRES_PASSWORD` is URL-safe hex. If migrations fail, capture logs and restore the matching pre-upgrade backup rather than repeatedly restarting. |
| API is up but `/ready` says `degraded` / Worker stale or unhealthy | Worker crashing, still starting, or unable to reach the database; heartbeat older than 30 s; migrations not applied | `docker compose logs --tail=200 worker`; `docker compose exec worker python -m app.worker --check`; `docker compose restart worker`; confirm `alembic current` shows `0002_security_hardening`. Docker health status does not auto-restart a hung Worker. |
| Web shows “Cannot reach the OpenSmith API” / nginx 502 | API not healthy/reachable, proxy/upstream issue, or stale browser cache | `curl http://localhost:8080/api/v1/health`; `docker compose ps`; `docker compose logs api web`; confirm the Web port mapping. nginx re-resolves the API after a container recreate within ~10 s; hard-refresh if it persists. |
| Login succeeds but immediately returns to login | `OPENSMITH_COOKIE_SECURE=true` while browsing plain HTTP, cookies blocked, or clock skew | Use HTTPS when `OPENSMITH_COOKIE_SECURE=true`, or set it to `false` for local HTTP testing. Confirm the browser accepts cookies for the origin. |
| Agent ingest / OTLP returns `401 invalid_api_key` or `403` | Wrong, revoked, rotated or incomplete key; key from another project; missing `ingest` scope; wrong endpoint | Copy the full `osm_live_...` key at creation; check the project; rotate/update the producer's env. For OTLP use the **Web** origin and `/api/v1/otlp` with `http/protobuf`; gRPC is unsupported. For Web admin actions, members are read-only and API keys cannot administer. |
| `413` / `429` / `payload_too_large` / `rate_limited` | Request exceeds nginx 5 MiB, OTLP 4 MiB, batch 1 MiB, single-run 512 KiB, feedback 64 KiB or per-run 256 KiB; or a shared rate limit was hit | Reduce batch/span/payload size or raise the relevant `OPENSMITH_*` limit (nginx needs a custom build above 5 MiB). For `429`, honor `Retry-After` and back off with jitter; tune `OPENSMITH_RATE_LIMIT_*`. A rejected request is not queued. |
| `202` accepted but no trace in the UI | Worker has not persisted yet, Worker is down, wrong project, or the data is outside the selected time range | Wait a few seconds and refresh; check `/ready` and the Worker logs; select the project that owns the API key; widen Dashboard range (`24h` default; filters use UTC `start_time`). Check queue depth via [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §10. |
| Dashboard shows `—`/null or `unpriced` cost | No terminal runs in range; cancelled/interrupted excluded from latency; no reported usage or unknown model | This is expected data semantics, not a bug. Ingest terminal runs with reported usage, use a priced model or a custom `OPENSMITH_PRICES_PATH`, and read `data_quality`/`cost_basis` in the API. Unpriced is never treated as `$0`. |
| Backup or restore fails with wrong-key / tampered / row-count errors | Key mismatch; encrypted file modified/truncated; legacy plaintext without explicit opt-in; schema/release mismatch; `/ready` failed after restore | Encrypted restores need the original key; plaintext requires explicit legacy flag. Wrong-key (exit 3), tamper (exit 4) and refusal (exit 2) happen before DB mutation. Exit 6 means inspect `/ready`, API logs and restored counts; restore into a matching release with a fresh backup. Never bypass the manifest check. |
| All logins fail / admin password lost | No self-service or email reset in v0.1.1 | Keep at least two admin credentials safe. An instance admin with access can create users via `POST /api/v1/admin/users`; otherwise restore a backup taken while you had access. Database-level intervention only if qualified and backed up. |
| Windows script errors (`Convert.ToHexString`, execution policy) | Windows PowerShell 5.1 or execution policy | Use PowerShell 7+ (`pwsh -File ./scripts/quickstart.ps1`) or the bash scripts in WSL/Git Bash, or the manual Compose steps. |
| Data disappeared after `docker compose down` and up | Volume was removed (`down -v`, `docker volume rm`, Docker Desktop reset), or a different project/volume was used | Check `docker volume ls` for `opensmith_pgdata`; restore the latest backup. **Never use `down -v` on a real instance.** |

More detailed diagnostics — queue/dead-letter SQL, restore rehearsals, TLS and proxy troubleshooting — are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) §15. When asking for help, include `docker compose ps`, redacted logs, `/health` and `/ready`; **never include `.env`, API keys, cookies, passwords or real trace payloads.**

---

## Status, limitations & roadmap

### Current status

**v0.1.1 is a hardened Release Candidate for controlled pilot / private evaluation — not a public production GO and not a certified product.** Engineering hardening is substantially complete and verified in scope; external gates and authorization items remain. No independent third-party security certification, no 24×7 SLA, and no legal/trademark clearance is claimed or implied.

| Open gate | Status in this RC |
|---|---|
| Real public HTTPS (domain + CA/ACME) | **NOT_RUN / BLOCKED** — no public domain, DNS, ingress or ACME account was available. Caddy auto-ACME config and an internal-CA end-to-end test pass; that is not public-CA validation. |
| Independent third-party penetration test | **NOT_RUN / BLOCKED** — internal security regression only; no vendor, contract or authorization. Internal results do not substitute for an independent test. |
| Remote CI (GitHub Actions) | **NOT_RUN** — the workflow exists and was statically/locally validated; no hosted run evidence is claimed. |
| Registry signatures, Rekor, OIDC/Fulcio, SLSA | **NOT_RUN / BLOCKED** — only detached **offline local-key** cosign signatures over the manifest and image descriptors. No registry-attached signatures, no transparency entry for release materials, no OIDC identity, no SLSA. |
| Legal, trademark & notice clearance | **NOT OBTAINED** — engineering review only, not legal approval. `OpenSmith` name conflicts exist (see below); notice bundle is companion-delivered, not baked into frozen images. |
| External KMS / real offsite DR | **NOT_RUN** — local encrypted-key vault and simulated offsite tested; no external KMS/HSM/Vault, no real third-party offsite, no scheduler. RPO/RTO figures come from one drill and are not promises. |
| Production topology, real client IP, CDN/WAF, soak | **NOT_RUN** — single-host Docker Desktop/local topology only; no HA, no production load/soak, no real remote-IP validation. |
| Newest vulnerability DB rescan | **OPEN** — scans used the available Trivy DB dated `2026-12-24T07:22:07Z`; fresh-DB rescan was network-limited. 0 Critical/0 High is valid only for that database. |
| Authorized commit/tag/push/publication | No public registry, package registry or hosted release was published as part of the audit. |

### Limitations and non-goals

- **Not an agent runtime or framework.** OpenSmith does not execute agents, host models, manage prompts, evaluate datasets, or enforce policies. It observes and stores what you instrument. Cloud-provider billing accuracy, provider auth and provider stability are not validated; the bundled local-model evidence is Ollama-only.
- **Governance is visibility + guardrails.** There is no automatic governance, auto-remediation, policy engine, SSO/SCIM, MFA, fine-grained RBAC, alerting, legal hold, or compliance certification (e.g. no SOC 2 / ISO 27001 / GDPR attestation). Audit coverage is minimal and API-only; `audit_events` is not a tamper-evident ledger.
- **Data limits.** Retention is best-effort and based on `start_time`; deletes and retention do not rewrite backups and are not guaranteed secure erasure; no large multimodal attachment storage; no ClickHouse or object store. OTLP metrics/logs and gRPC are unsupported. No Prometheus/Grafana integration or OTLP metrics export is built in; use the console, read API, `/health` and `/ready`.
- **Deployment limits.** Single host, one stack per host, linux/amd64, no HA/multi-replica, no managed PostgreSQL, no Kubernetes/Helm, no macOS or other-cloud validation, no production topology/soak. Default Compose has no log rotation. Resource use scales with retained payloads and retention; there is no capacity certification.
- **Browser / UX limits.** Chromium acceptance passed 9/9 on the final images; the earlier Firefox/WebKit matrix was not re-run on the final hardened base. macOS Safari, Edge, mobile devices and a formal accessibility audit are not validated. There is no email verification or self-service password reset.
- **Name, brand and license.** `OpenSmith` is used by other public projects; this project is not affiliated with them, and no trademark rights are claimed or cleared. Do not publish or install bare `opensmith` packages or use the `github.com/opensmith` handle for this project; the intended SDK distribution name is `opensmith-sdk` (import `opensmith`). No legal opinion has been obtained. Engineering license/notice work is not legal approval; companion notices and gaps are documented in [deploy/notices/README.md](deploy/notices/README.md).

### Security scan residual (available DB)

Trivy 0.77.0 against the available DB `2026-12-24T07:22:07Z`: **0 Critical / 0 High** on the API, Web and PostgreSQL images; Web has **1 Medium** (`zlib`), and API/PostgreSQL each have **1 Unknown** (`krb5`). The newest-DB rescan is pending. These are engineering scan results, not a security certification. Dev-only npm findings are not shipped in runtime images. See [SECURITY.md](SECURITY.md) for the security model, reporting and operator hardening.

### Release verification & signing

The public verification bundle lives in [`release/v0.1.1/`](release/v0.1.1/README.md): deterministic release manifest, detached offline cosign signatures (local ECDSA P-256 key; public key included), per-image descriptors, CycloneDX SBOMs for the final images and bases, and source-file / companion-notices tree hashes. The manifest and signatures may be re-issued as final notices are folded in; always use the files in the bundle rather than a hardcoded hash. It can be verified from a clean checkout with Python 3.10+ and cosign v3.1.7, without any private key or internal reports:

```bash
python scripts/public-release/signing/verify_public_release.py --repo-root .
```

The bundle is **not** registry-attached, not Rekor-logged, not keyless/OIDC and not SLSA-attested; it proves integrity under the release key, not independent build provenance. Two throwaway test-key blobs reached the public Rekor log during tooling discovery; they bind no release material, and the release signatures are offline (0 tlog entries). Included image tarballs are not in Git; provide them separately with `--tars-dir` if you want to verify their hashes/digests. The companion third-party notice bundle is at [deploy/notices/](deploy/notices/README.md): the **final consolidated notice document** is [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md), with scope, OS-package appendix and known gaps in [deploy/notices/README.md](deploy/notices/README.md). The frozen images were **not** rebuilt to embed it, and the old notice inside the images describes pre-hardening images. Some OS-package notices are metadata-only; do not treat the bundle as legal clearance.

### Roadmap

Direction, not a delivery commitment; no dates are promised.

- **v0.1.1 — Hardening Release Candidate (this release):** local Ollama integration, shared PostgreSQL rate limits, minimal audit trail, expanded redaction, encrypted backup/restore, TLS/HTTPS automation, Linux/WSL and cross-browser evidence, SBOM/license audit and hardened base images.
- **v0.2 — Evaluation engineering:** datasets/examples, evaluators and experiments that reference runs by `(project_id, run_id)`, with feedback as the existing run-linked signal. No evaluation tables exist in v0.1.1.
- **v0.3 — Agent engineering & governance:** prompt/version management and governance capabilities linked to runs, building on feedback and evaluation. No prompt or rule tables are pre-built in v0.1.1.

Longer-term interests, explicitly not delivered: SSO/SCIM and fine-grained RBAC, MFA, alerting/cost budgets, HA and managed deployment, large multimodal attachment storage, and ClickHouse/distributed analytics.

---

## Documentation map

| Document | What it covers |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Full operations runbook: requirements, ports, every env var, migrations, logs, encrypted backup/restore, export/delete/retention, queue/dead letters, upgrades, TLS and troubleshooting. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Design goals, runtime topology, data model, ingestion reliability, component boundaries and non-goals. |
| [docs/API.md](docs/API.md) | HTTP contract: authentication/CSRF, run/trace/thread/feedback APIs, ingestion, OTLP mapping, limits, redaction, cost and analytics semantics. |
| [sdks/python/README.md](sdks/python/README.md) · [sdks/typescript/README.md](sdks/typescript/README.md) | SDK install, tracing API, feedback, batching/retries/flush, configuration and tests. |
| [examples/README.md](examples/README.md) · [examples/local_model/README.md](examples/local_model/README.md) | Simulated support-agent demos and the real Ollama local-model example. |
| [deploy/https/README.md](deploy/https/README.md) | Production Caddy + ACME HTTPS edge: overlay, preflight, operations, verification and what remains blocked. |
| [deploy/notices/README.md](deploy/notices/README.md) · [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md) | Companion third-party license/notice bundle, OS-package appendix and known gaps. |
| [release/v0.1.1/README.md](release/v0.1.1/README.md) | Public release verification bundle: manifest, signatures, SBOMs, hashes, trust boundary, verify command. |
| [SECURITY.md](SECURITY.md) | Vulnerability reporting, security model, operator hardening, known limitations. |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [CHANGELOG.md](CHANGELOG.md) | Contribution workflow and release history. |
| [LICENSE](LICENSE) | Apache License 2.0. |

Public issues and pull requests are welcome after publication; report vulnerabilities privately as described in [SECURITY.md](SECURITY.md), not in a public issue with exploit details.

---

## Author & contact

**Designed and built by Lei Meng.**

Questions, pilot feedback, or collaboration: **[evangel2022@163.com](mailto:evangel2022@163.com)**

For security vulnerabilities, please follow [SECURITY.md](SECURITY.md) rather than sending exploit details to the public contact. OpenSmith is an independent open-source project; no affiliation with other projects using the OpenSmith name is claimed or implied.

## License

OpenSmith is licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Copyright 2026 OpenSmith Contributors.

Third-party dependencies remain under their respective licenses; the final consolidated notice document is [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md), with scope and known gaps in [deploy/notices/README.md](deploy/notices/README.md). License and notice work in this release is engineering preparation, **not legal advice or legal approval**; review both before redistribution.

---

[Back to top](#opensmith) · [简体中文](README.zh-CN.md) · **Author:** Lei Meng · **Contact:** [evangel2022@163.com](mailto:evangel2022@163.com)
