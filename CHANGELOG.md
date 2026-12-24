# Changelog

All notable changes to OpenSmith are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims
to follow [Semantic Versioning](https://semver.org/).

> **Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
> pilot / private evaluation. Public-release GO is **NO_GO**: independent
> third-party penetration testing, public CA/domain HTTPS, remote GitHub Actions
> execution and legal/trademark approval are not complete. Public release
> verification materials are in [release/v0.1.1/README.md](release/v0.1.1/README.md).

## [Unreleased]

Nothing yet.

## [0.1.1] — 2026-12-24 — Release Candidate (hardening)

v0.1.1 hardens the v0.1.0 observability core and closes its audit-consistency
gaps. It is a **hardened Release Candidate**; public-release GO is **NO_GO**.
No GitHub Release, PyPI/npm package or public container-registry publication
has been made. Public verification materials — offline-signed release manifest
and per-image descriptors, CycloneDX SBOMs, source/notice hashes — are in
`release/v0.1.1/`; the companion third-party notice bundle is in
`deploy/notices/`. Raw internal audit/test reports and evidence are not part of
the public repository.

### Added

- **Real local-model integration (Ollama):** `examples/local_model/` provider
  and E2E for existing `qwen2.5:7b` / `llama3.1:8b` models — OpenAI-compatible
  non-streaming + streaming, multi-turn messages, provider-reported vs
  explicitly estimated token usage, durations, timeouts/unreachable/invalid
  response/interrupted-stream fault traces, and `LOCAL_INFERENCE` cost
  semantics. No models downloaded or modified.
- **`cost_type`** on run `cost_estimate`: `REFERENCE_ESTIMATE`,
  `LOCAL_INFERENCE`, or `UNPRICED`; bundled local Ollama entries (unpriced, no
  cloud bill, never $0). Existing priced/unpriced/mock behaviour preserved.
- **PostgreSQL-backed shared rate limits:** login failures (10/300 s by
  IP+email; success clears bucket), per-API-key ingestion/OTLP/feedback, and
  per-user query/export limits; `429` + `Retry-After` + `X-RateLimit-*`;
  survives API restart and works across API instances. Config via
  `OPENSMITH_RATE_LIMIT_*` / `OPENSMITH_TRUST_PROXY_HEADERS`.
- **Alembic `0002_security_hardening`:** `rate_limit_buckets` and append-only
  `audit_events`; in-place upgrade from `0001_initial` verified with data
  preserved. `0001` is unchanged.
- **Minimal audit trail:** 12 action families (bootstrap, login
  success/failure/throttled, logout, password change, project create/update,
  API key create/rotate/revoke, project data delete, org rename, admin user
  create, feedback delete) with no secrets; owner/admin-only
  `GET /organizations/{org_id}/audit-events` with pagination/filtering.
- **Encrypted backups by default:** cross-platform AES-256-CBC + HMAC-SHA256
  (PBKDF2-HMAC-SHA256 600k) `.osmbackup` envelope containing custom-format
  dump + manifest (app version, migration, row counts, dump SHA-256); separate
  key file/env; key generator refuses unsafe locations; wrong key/tamper
  rejected before DB touch; post-restore row-count + `/ready` checks; legacy
  plaintext restore only with explicit opt-in. PowerShell and bash formats are
  interchangeable; WSL↔Windows cross-restore tested.
- **TLS local validation path:** `deploy/tls/` self-signed reverse-proxy config
  and certificate generation; HTTPS, `Secure` cookies, HTTP→HTTPS redirect,
  HSTS, proxy headers and missing/invalid-cert failure behavior exercised on
  an isolated stack. Public CA/domain HTTPS remains NOT_RUN.
- **Cross-browser / Linux / supply-chain evidence:** Chromium 160, Firefox 162
  and WebKit 27.2 browser matrix; WSL Ubuntu-20.04 Docker/Compose deployment +
  `.sh` backup/restore; CycloneDX SBOMs, pip-audit/npm audit/Trivy scans,
  consolidated license audit and third-party license bundle; CI gates updated
  (remote GitHub Actions NOT_RUN; local workflow validation only).

### Changed

- Version bumped to `0.1.1` across backend, frontend, Python/TypeScript SDKs,
  examples, Compose tags and docs.
- `react-router-dom` upgraded `6.30.6 → 7.18.8` to close the production
  `react-router` ReDoS/open-redirect advisories (81 frontend tests, typecheck
  and build pass; `npm audit --omit=dev` = 0).
- Redaction now also covers DB URLs/connection strings/DSNs/JWT/bearer/
  proxy-authorization/x-api-key/api-key/secret_key and common PII fields
  (email, phone, address, SSN/national ID, DOB, IBAN, bank account); `email`
  values in payloads are `[REDACTED]` (acceptance fixture updated to assert the
  raw email is absent). Token usage fields are untouched.
- CSP: attempted `style-src 'self'; style-src-attr 'unsafe-inline'` was
  reverted after all three browsers blocked Radix's runtime scroll-lock
  `<style>` and modal scroll-lock broke; final CSP keeps
  `style-src 'self' 'unsafe-inline'`, `script-src 'self'`, `script-src-attr
  'none'` and adds `X-Permitted-Cross-Domain-Policies: none`.
- Backup scripts now default to encrypted `.osmbackup`; `-Plaintext` /
  `--plaintext` is an explicit opt-out; legacy restores require
  `-LegacyPlaintext` / `--legacy-plaintext` and drop v0.1.1-only tables before
  restoring a v0.1.0 dump.
- Compose supports isolated stacks via `COMPOSE_PROJECT_NAME`,
  `OPENSMITH_PG_VOLUME`, `OPENSMITH_NETWORK` (defaults unchanged) and passes
  the new rate-limit/proxy-trust env vars; `.env.example` updated.
- Frontend test async utility timeout raised to 10 s (assertions unchanged) to
  avoid load-induced flakes in debounced-search tests.
- API worker-thread limiter is sized for concurrency (`OPENSMITH_THREADPOOL_TOKENS`,
  default 200) after the 100-client load test exposed AnyIO threadpool ↔
  DB-pool starvation (30 idle-in-transaction connections, 500s); final load run
  passes with 0 client errors.
- README/SECURITY/DEPLOYMENT/API/ARCHITECTURE updated for v0.1.1; v0.1.1 audit
  claims distinguish local HTTP, local self-signed TLS, HTTPS cookies, HSTS
  and public HTTPS (NOT_RUN); local model validation is primary and does not
  imply cloud-provider validation.

### Fixed (security / audit closure)

- Closed the v0.1.0 backup-confidentiality audit gap (plaintext dumps were not
  encrypted); access permissions are no longer described as encryption.
- Closed the "in-memory login throttle / no ingestion limits / no audit log"
  and "unsafe-inline CSP not reviewed" gaps; remaining limitations documented.
- Fixed v0.1.0→v0.1.1 legacy plaintext restore conflict with FK-dependent
  `audit_events`/`rate_limit_buckets` (drop 0002 tables CASCADE on the explicit
  legacy path; API startup migrates 0001→0002).
- Test-suite corrections: `db_verify` accepts shared-job counts and 100
  concurrent-SDK traces (2 runs) alongside 5-run batch traces; migration head
  assertion now `0002_security_hardening`; T04 asserts redacted email;
  WebKit datetime-local uses human-speed typing fallback.
- Defect/risk closure details are summarized in the sections above; this
  changelog does not claim a zero-defect release. Known limitations remain
  documented in [README.md](README.md) and [SECURITY.md](SECURITY.md).

## [0.1.0] — 2026-12-24

First self-hosted observability release. Everything below is part of the open
core; no paid tier or official cloud is required.

### Added

- Organization / Workspace / Project / User / Membership model with
  self-hosted first-run admin bootstrap, Web login, session cookies + CSRF,
  owner/admin/member roles, organization member management, and project data
  isolation.
- Project API keys: one-time reveal, SHA-256 at rest, `ingest` scope,
  per-project binding, revoke and rotate.
- First-class Trace / Run model: nested parent links, run types (`llm`,
  `tool`, `agent`, `chain`, `retriever`, `embedding`, `reranker`, `custom`),
  lifecycle statuses (`pending`, `running`, `succeeded`, `failed`, `cancelled`,
  `interrupted`), inputs/outputs/error, events, tags, metadata, model/provider,
  token usage, and cost estimate.
- Durable PostgreSQL ingestion queue (`ingestion_jobs` / `ingestion_batches`)
  and independent Worker with lease recovery, bounded retries, dead letters,
  partial batch acceptance, idempotent replay, out-of-order parent/child and
  update-before-create handling, stale-run timeout handling, and retention
  cleanup.
- Versioned ingestion API (`data_format_version = "1"`): single create,
  patch/update, end, batch, feedback; documented idempotency, error envelope,
  limits and retry semantics.
- Python SDK (`opensmith-sdk`): trace/run context managers, nested runs, auto
  timing, exception capture, thread/model/provider/token metadata, feedback,
  bounded batch buffer, background async reporting, retries, partial success,
  `flush()` and `shutdown()`.
- TypeScript SDK (`opensmith-sdk`): equivalent trace/run nested API, feedback,
  bounded asynchronous batching, retries, flush/shutdown; independently
  tested against the real backend.
- OTLP/HTTP traces ingestion (protobuf + JSON, optional gzip) at
  `/api/v1/otlp/v1/traces`, with trace/span/parent IDs, span kind, status,
  events, raw attributes, selected GenAI semantic conventions, token usage,
  thread and idempotent re-export. gRPC, metrics and logs are explicitly out
  of scope.
- Web console: Dashboard (real metrics/trends/model + latency distributions),
  Trace Explorer (search, time/project/status/model/run-type/thread filters,
  pagination), Trace Detail (run tree, inspector, JSON payloads, error,
  events, token/cost, feedback), Threads, Projects, API Keys, Settings,
  dark-first theme with light mode, responsive layout.
- Cost estimates from reported token usage and a versioned bundled USD
  reference table, with currency, source, price version, estimation time and
  basis stored per run; unknown models remain explicitly unpriced. Actual
  provider bills are never claimed.
- Feedback: thumbs up/down, numeric score, comments, custom keys,
  user/human/programmatic sources, run-level, idempotent.
- Data controls: sensitive-key redaction, inline media omission, long-string
  truncation, payload/request limits, NDJSON project export, project data
  deletion (cancels queued jobs), per-project retention.
- Docker Compose deployment: PostgreSQL 16, FastAPI API, Worker, Nginx/React
  Web; health checks, migration-on-start, persistent volume, backup/restore
  scripts, quickstart scripts, troubleshooting docs.
- Open-source documents: README, Apache-2.0 LICENSE, CONTRIBUTING, CHANGELOG,
  ARCHITECTURE, API, DEPLOYMENT, THIRD_PARTY_NOTICES and SECURITY.

### Known limitations

See [README.md](README.md) and [SECURITY.md](SECURITY.md) for the current
limitations. Highlights:

- OTLP/HTTP traces only; no OTLP gRPC, metrics or logs.
- Inline multimodal attachments are omitted (metadata placeholder only); no
  object storage in v0.1.0.
- Cost is an estimate from a bundled reference price table, not a provider
  bill; USD only; unknown models are unpriced.
- Single organization membership per user in the Web flow; no SSO/SCIM,
  fine-grained project roles, or full enterprise IAM.
- No agent builder, prompt management, datasets/evaluation, alerting, or
  distributed analytics store; these are future-version directions.
- Name/brand conflicts exist in public registries; PyPI/npm publication is
  intentionally not performed in this release, and no trademark clearance or
  exclusivity is claimed. See [README.md](README.md).

> **Release boundary:** this changelog records the v0.1.0 working tree and the
> v0.1.1 hardened Release Candidate. v0.1.1 is not a public-release GO: no
> GitHub Release, tagged release, PyPI/npm publication or public container
> publication has been performed. Independent third-party penetration testing,
> public CA/domain HTTPS, remote CI execution and legal/trademark approval
> remain incomplete. Those actions require separate maintainer authorization;
> compare/tag links are intentionally omitted until a release is actually
> published.
