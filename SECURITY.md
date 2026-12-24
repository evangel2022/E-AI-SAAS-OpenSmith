# Security Policy

OpenSmith v0.1.1 is a **self-hosted** observability platform. This document
describes how to report vulnerabilities, the security model that the v0.1.1
implementation actually provides, the deployment hardening expected of an
operator, and the security limitations that are known and accepted for this
release. It is not a warranty or a compliance certification.

Related documents: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (design),
[docs/API.md](docs/API.md) (authentication, limits, redaction contract),
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) (operational hardening and runbook),
[CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md), and the
[v0.1.1 public release verification bundle](release/v0.1.1/README.md) (release
status, signed-manifest verification, SBOMs and release limitations).

**Release status:** v0.1.1 is a **hardened Release Candidate** for controlled
pilot / private evaluation. Public-release GO is **NO_GO**: independent
third-party penetration testing, public CA/domain HTTPS, remote GitHub Actions
execution, and legal/trademark approval are not complete. Internal audit,
review and test records are not part of the public repository; their absence
from the public tree is not evidence of security.

## Reporting a vulnerability

Please report security vulnerabilities **privately**. Do not open a public
issue, discussion or pull request containing exploit details, proof-of-concept
payloads, credentials, or customer data.

**Preferred channel.** Use the repository's private vulnerability reporting /
GitHub Security Advisory flow ("Report a vulnerability" on the repository's
Security tab) if it is enabled for the repository. If it is not available (for
example while the repository is private), contact the project maintainers
through the private channel by which you received or were granted access to
the project, or email the project contact listed in [README.md](README.md)
(`evangel2022@163.com`) with "security report" in the subject. **No dedicated
security email address or PGP key is published in v0.1.1**; do not send
vulnerability details to any other unverified address or to a third party. Do
not contact other projects or people who happen to use the OpenSmith name.

**What to include:**

- the affected version/commit and component (API, Worker, Web console, Python
  or TypeScript SDK, OTLP receiver, Compose file, scripts);
- a clear description of the issue and its security impact;
- minimal reproduction steps against a **test instance you own** or a
  disposable local stack, with the relevant configuration;
- any suggested fix or mitigation, and whether you would like credit.

**Do not include** real API keys, session cookies, passwords, `.env` contents,
production database dumps, or other people's trace data. Redact secrets and
personal data; use synthetic test data.

**Testing rules.** Act in good faith and avoid harm:

- Only test against your own instance or an instance for which you have
  explicit permission from its operator. Do not access, modify, or exfiltrate
  other users' or tenants' data.
- Do not run denial-of-service, resource-exhaustion or destructive tests
  against a shared instance; do not spam login or ingestion endpoints.
- Do not use social engineering, phishing, or attacks on the maintainers'
  accounts or infrastructure.
- Stop as soon as you have evidence of a vulnerability, and report it rather
  than expanding the impact.

**What to expect.** OpenSmith v0.1.1 is an early open-source release maintained
on a best-effort basis. There is **no bug bounty, no paid reward, and no
response-time SLA**. We will try to acknowledge a complete report, confirm the
issue, agree on a disclosure timeline, and credit reporters who wish to be
named. Please allow reasonable time for a fix before any public disclosure;
we will coordinate disclosure with you. Reports about already-documented
limitations below are welcome as hardening suggestions but may not be treated
as new vulnerabilities.

**Out of scope** (documented limitations, not vulnerabilities by themselves):
absence of MFA/SSO/edge WAF/public-CA TLS; the known limits of the in-app
fixed-window rate limits and minimal audit trail; a compromised host, Docker
daemon, database, or `.env`; malicious organization `owner`/`admin` or instance
administrator (they are trusted to access that organization's data); a user
with a valid API key exhausting resources within the documented limits;
third-party dependency issues that are only exploitable in the dependency and
do not affect OpenSmith; and reports that require a browser or OS already
compromised.

## Supported versions

| Version | Status | Notes |
|---|---|---|
| **0.1.x** (currently `0.1.1`) | Supported | Fixes are made on the current 0.1.x source and documented in [CHANGELOG.md](CHANGELOG.md). |
| Older than 0.1.1 | Not applicable | No earlier public release. |
| `unreleased` / `main` | Development only | No compatibility or support guarantee. |

v0.1.1 is the first release. There is no long-term-support branch, and no
security backports to older releases are promised. No PyPI/npm packages or
public container images are published in v0.1.1, so supported deployments are
built from this repository. Always deploy the latest available 0.1.x source and
read the release notes.

## Security model

### Scope and assumptions

OpenSmith is designed for **self-hosting by a trusted operator**. The security
model assumes:

- the host, Docker daemon, PostgreSQL data volume, `.env`, and backups are
  controlled by the operator and not accessible to untrusted parties;
- the operator completes first-run bootstrap before exposing the stack and
  assigns organization roles deliberately;
- organization `owner`/`admin`, instance administrators, and anyone with the
  database or host access are trusted for the data they can reach — there is no
  defense against a malicious administrator;
- users, API keys, and trace payloads coming from instrumented agents are
  untrusted input, handled under the validation, authorization, redaction and
  limit rules below;
- TLS termination, network access control, WAF/rate limiting, backup
  encryption, and OS patching are the operator's responsibility.

It is **not** a multi-tenant SaaS control plane, a security information and
event management system, or a compliance product.

### Two credential planes

| Credential | Used by | For | Never used for |
|---|---|---|---|
| Web session cookie `opensmith_session` + CSRF cookie/header | Browser / Web console and same-origin API calls | Reads, project/key/org management, export, delete, feedback as `user`/`human` | Ingestion, OTLP |
| Project API key `osm_live_…` | Agents, SDKs, OTLP exporters, programmatic feedback | Run ingestion (`/runs*`), OTLP traces, feedback as `programmatic` | Web management endpoints, login, project/key/user administration |

API keys are not accepted as Web administrator credentials; sessions are not
accepted for ingestion. Project API keys resolve exactly one project and carry
only the `ingest` scope in v0.1.1. An archived project rejects writes (including
OTLP and programmatic feedback) with `409 project_archived`.

### Sessions, CSRF and cookies

- Login creates a random session token (32 random bytes, URL-safe) and a
  random CSRF token. Only a **keyed hash** of the session token
  (`HMAC-SHA256` with `OPENSMITH_SECRET_KEY`) and a SHA-256 hash of the CSRF
  token are stored in `user_sessions`; the raw values live only in the browser
  cookies. A database read alone does not yield usable session tokens.
- Cookies: `opensmith_session` is `HttpOnly`, `SameSite=Lax`, `Path=/`, and
  `Secure` only when `OPENSMITH_COOKIE_SECURE=true`; `opensmith_csrf` is
  readable by the SPA, `SameSite=Lax`, same `Secure` rule. Session lifetime is
  `OPENSMITH_SESSION_TTL_SECONDS` (default 7 days); there is no separate idle
  timeout. Sessions are server-side rows and can be revoked.
- Logout revokes the current session (`revoked_at`) and clears both cookies.
  Changing the password revokes all **other** sessions of that user and keeps
  the current one. Replacing `OPENSMITH_SECRET_KEY` invalidates all existing
  sessions (the keyed hashes no longer match); users must log in again.
- **CSRF:** every unsafe method (`POST`, `PATCH`, `PUT`, `DELETE`) authenticated
  by the session cookie must send `X-CSRF-Token` equal to the `opensmith_csrf`
  cookie, and that value's hash must match the session's stored CSRF hash. A
  missing/mismatched token returns `403 csrf_failed`. API-key-authenticated
  calls are exempt (they are not cookie-authenticated). The SPA reads the CSRF
  cookie and adds the header.
- Login and bootstrap are unauthenticated endpoints (no session exists yet) and
  do not require CSRF; `SameSite=Lax` cookies limit cross-site cookie sending.
- No password reset, email verification, MFA or SSO exists in v0.1.1 (see
  limitations). Cookies are not encrypted; treat the session as bearer access
  until expiry or revocation.

### API keys

- Format `osm_live_` + a random token (`secrets.token_urlsafe(32)`, 256 bits of
  entropy). Only a prefix (`osm_live_` + first 8 characters) and the last four
  characters are displayed after creation; the **full key is shown exactly
  once** at creation or rotation. At rest the full key is stored only as its
  SHA-256 hash; key lookup compares the hash of the presented token. The
  unpeppered hash is acceptable for a high-entropy random key and means a
  database read does not reveal usable keys; it is not a password hash.
- Keys are bound to one project and must include the `ingest` scope (the only
  scope defined in v0.1.1; the API rejects unsupported scopes).
- Rotation creates a new key and immediately revokes the old one; rotating an
  already-revoked key returns `409`. Revocation is immediate and idempotent.
  Revoked or unknown keys get `401 invalid_api_key`; a valid key without
  `ingest` gets `403 api_key_scope`. `last_used_at` is updated on use.
- API keys **never** grant Web management access. They cannot read traces,
  manage projects/keys, or access user/org administration.
- No key expiry, IP allowlist, per-key custom quota/limit configuration, or
  fine-grained per-run permissions exist. Shared per-API-key request limits
  (ingest/OTLP/feedback, configured globally via `OPENSMITH_RATE_LIMIT_*`) do
  apply; they are not a per-tenant billing quota. A key is a bearer secret for
  its project's ingestion; keep it in a secret manager / environment, not in
  source or logs, and rotate it on suspicion or staff change. Use separate keys
  per agent/environment and separate projects for separate trust boundaries.

### Passwords and login throttling

- Passwords are 10–200 characters and stored as salted **scrypt**
  (`N=32768, r=8, p=1`, 16-byte random salt, 32-byte output) in the form
  `scrypt$N$r$p$salt$hash`; verification is constant-time. Unknown accounts are
  verified against a dummy hash so they take comparable CPU.
- Failed logins are throttled with **PostgreSQL-backed shared counters**: by
  default **10 failed attempts per 300-second fixed window**
  (`OPENSMITH_LOGIN_MAX_ATTEMPTS`, `OPENSMITH_LOGIN_WINDOW_SECONDS`), after
  which `429 login_throttled` is returned with `Retry-After` (even for the
  correct password until the window ends). A successful login clears only that
  bucket. The key is client IP + normalized email; client IP is `X-Real-IP`,
  else the first `X-Forwarded-For` hop when `OPENSMITH_TRUST_PROXY_HEADERS=true`
  (default, intended behind Compose nginx, which sets/overwrites those
  headers), else the socket peer. Counters survive API restarts and are shared
  across API replicas. Other accounts and other client IPs are unaffected.
- **Limits of the throttle:** it is per `(IP, email)`, a fixed window (a burst
  can straddle a boundary), and is not a global account lockout. There is no
  CAPTCHA, compromised-password check, password history, expiry or MFA. If the
  API is directly reachable, set `OPENSMITH_TRUST_PROXY_HEADERS=false` (or
  strip client-supplied forwarding headers at the edge) so IP attribution
  cannot be spoofed. Put a reverse-proxy/WAF/DDoS limit in front for
  internet-facing brute-force protection.
- Password policy: 10–200 characters, scrypt; new passwords must not be
  whitespace-only or equal to the account email (existing v0.1.0 accounts
  remain valid). No forced expiry.

### Authorization and project isolation

- Organizations contain workspaces and projects. Users join organizations via
  memberships with role `owner`, `admin` or `member`. **All members can read**
  every project in their organization (traces, runs, threads, dashboard,
  export); they can also submit `user`/`human` feedback on runs they can read.
- `owner` and `admin` can create/edit projects, archive them, manage API keys,
  delete feedback, delete project trace data, and rename the organization.
  `member` is read-only for management (403 `forbidden`).
- An **instance administrator** flag is separate from organization roles.
  Instance admins can create users + a membership in an organization via
  `POST /api/v1/admin/users`. They do not automatically gain project access,
  and their organization membership/role still governs their own project
  access. A user with no membership in the owning organization receives
  `404 project_not_found` (no existence leak), and malformed/unknown project
  IDs are also `404`.
- Project-scoped data is keyed by `(project_id, …)`; composite foreign keys in
  PostgreSQL enforce that runs, traces, threads, feedback and jobs cannot
  reference rows from another project. Queries and the Dashboard always scope
  to the caller's accessible projects; detail endpoints resolve IDs within the
  requested visible project. API keys resolve exactly one project.
- There is **no per-project membership, sharing link, cross-organization
  access, or delegated project role** in v0.1.1. Membership management is
  limited to what the API exposes: list members, rename organization, create a
  user with a role. There is no role-change, user-deactivation, user-deletion
  or membership-removal endpoint or UI.

### Bootstrap and instance administration

- `POST /api/v1/auth/bootstrap` works only while **no user exists**. It creates
  the first user (instance administrator + organization `owner`), one
  organization and a default workspace. It is serialized with a PostgreSQL
  advisory lock, returns `201` on success and `409 bootstrap_completed`
  afterwards; the API endpoint itself does not create a session. The Web
  bootstrap screen calls `/auth/login` immediately afterwards, so the first
  browser session is signed in as that administrator.
- **Bootstrap is unauthenticated by necessity.** Anyone who can reach the Web
  origin before the first user is created can claim the instance. Complete
  bootstrap immediately after first start, before exposing the port, or
  restrict access until it is done. Do not leave a freshly started stack
  reachable on an untrusted network.
- User creation is API-only in v0.1.1 (no user-management screen). The
  instance administrator is a powerful role: it can create owners/admins in
  organizations. Keep the first admin credential safe; there is no
  email-based recovery if it is lost (see limitations).

### Browser, transport and headers

- The SPA is same-origin with `/api/v1`; the API has **no CORS configuration**
  and is not intended to be called cross-origin from a browser. The session
  cookie is not readable by JavaScript; the CSRF cookie is intentionally
  readable. No auth tokens are placed in `localStorage`/`sessionStorage` by the
  app.
- Nginx adds a Content Security Policy (`script-src 'self'`,
  `script-src-attr 'none'`, `style-src 'self' 'unsafe-inline'`,
  `connect-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`),
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy`, `Permissions-Policy`, COOP/CORP, disables server tokens,
  denies dotfiles, and proxies `/api/` with a 5 MiB body cap. API responses add
  their own security headers and `Cache-Control: no-store`.
- **CSP residual:** v0.1.1 attempted `style-src 'self'; style-src-attr
  'unsafe-inline'`, but in real Chromium/Firefox/WebKit the Radix
  `react-remove-scroll-bar` runtime `<style>` was blocked and modal
  background-scroll lock broke; a one-hash allowlist is unstable because the
  injected CSS depends on scrollbar width. The final policy therefore keeps
  `style-src 'self' 'unsafe-inline'`. Inline scripts and inline event handlers
  remain forbidden. This is an accepted, documented residual risk, not a
  "zero unsafe-inline" claim.
- **TLS is not built into the core Web container; it still serves plain HTTP.**
  For any non-local or untrusted-network deployment, terminate TLS in front of
  the Web port, set `OPENSMITH_COOKIE_SECURE=true`, and restrict the Web port to
  the proxy. v0.1.1 adds `deploy/tls/` (self-signed reverse-proxy example +
  cert generation) and verified locally: HTTPS, `Secure` cookies, HTTP→HTTPS
  redirect, HSTS and invalid/missing-cert failure behavior on an isolated
  stack. **Public CA/domain HTTPS is NOT_RUN**; see
  [deploy/https/README.md](deploy/https/README.md) for the production-shaped
  Caddy + ACME edge (validated only with a local internal CA, not a real public
  CA/domain) and [deploy/tls/README.md](deploy/tls/README.md) for the local
  self-signed harness. Raw TLS validation evidence is not published. Add HSTS
  at the TLS proxy; plain-HTTP nginx static responses do not add HSTS. Without
  TLS, cookies, API keys and all trace data travel in plaintext.
- API and PostgreSQL are published on `127.0.0.1` only by Compose; the Web port
  is published on `0.0.0.0` by default. Bind or firewall it as appropriate.
  FastAPI's `/docs` and `/openapi.json` are served by the API process on the
  loopback API port; the Web proxy only forwards `/api/` and does not expose
  them.

### Data safety: redaction, limits, logs

Details and exact semantics are in [docs/API.md §8](docs/API.md#8-payload-safety-redaction-and-limits).

- **Sensitive-key redaction** (before enqueue): keys in `inputs`, `outputs`,
  `error`, `metadata` and `events` are matched case-insensitively on token
  boundaries against a built-in list (`password`, `passwd`, `secret`,
  `api_key`, `apikey`, `authorization`, `cookie`, `set-cookie`,
  `access_token`, `refresh_token`, `id_token`, `client_secret`,
  `private_key`, `credit_card`, `card_number`, `cvv`, `ssn`, `session_token`,
  `auth_token`); values are replaced with `"[REDACTED]"`. Extra keys can be
  added with `OPENSMITH_REDACT_KEYS`. Token-usage keys are never redacted.
  **This is best-effort key-name-based hygiene, not a DLP engine**: secrets
  embedded in free text, under unrecognized key names, in header strings, or
  in fields not covered by the list are **not** detected. Do not send secrets
  you do not want stored; extend `OPENSMITH_REDACT_KEYS` for your own key
  names; apply retention and access controls.
- **Inline media omission:** `data:` URIs and base64-looking strings longer
  than 4096 characters are replaced by an omission marker containing MIME type
  and estimated size; attachments are not stored. This is data minimisation
  and a limit, not a content scanner.
- **Truncation:** strings longer than `OPENSMITH_MAX_STRING_CHARS` (default
  65,536) are truncated with a visible `[truncated: N characters omitted]`
  marker. Oversized payloads are rejected rather than stored partially.
- **Limits:** per-run payload 256 KiB (after sanitization), batch 1 MiB / 500
  events, single-run body 512 KiB, feedback body 64 KiB, OTLP body 4 MiB, nginx
  request cap 5 MiB. Limits are enforced on the raw request stream and after
  redaction/truncation as applicable; malformed JSON and NaN/Infinity constants
  are rejected.
- **Logs:** request logs contain method, path (no query string), status,
  duration and request ID — not bodies, headers, cookies or API keys. Error
  handlers do not echo credentials. Worker logs contain job IDs, run/op,
  attempt counts and error text (which may include payload field names or
  validation messages, not full payloads). Trace *content* is stored in
  PostgreSQL and visible in the console/export; logs are not a payload store.
  Treat logs as sensitive operational data and configure log retention.
- **Job content:** successful jobs clear their payload; dead-letter and
  terminal jobs are cleared to `{}` (metadata, attempt count and `last_error`
  remain). Succeeded jobs and batch replay records are pruned after
  `OPENSMITH_JOB_RETENTION_HOURS` (default 24 h); dead letters after
  `OPENSMITH_DEAD_LETTER_RETENTION_HOURS` (backend default 30 days). Queued
  jobs temporarily contain the sanitized payload until processed. Manual job
  inspection is SQL-only; there is no job admin API.
- No encryption at rest or field-level encryption is provided by OpenSmith; the
  database stores trace content, user emails, password hashes, API-key hashes
  and session hashes. Rely on host/volume encryption and access controls.
  v0.1.1 backup scripts encrypt by default (see below); the v0.1.0 raw
  custom-format backups were **not encrypted** and remain plaintext legacy
  files requiring an explicit restore flag.

### Export, deletion, retention and backups

- **Export** (`GET /api/v1/projects/{id}/export`, any member) streams NDJSON
  containing project metadata, traces, runs, threads and feedback. It excludes
  password hashes, API-key hashes and session tokens. Export data includes
  trace payloads and user-authored feedback; treat downloads as sensitive.
- **Project data deletion** (`DELETE /api/v1/projects/{id}/data?confirm=<slug>`,
  owner/admin + CSRF) deletes the project's jobs, batches, feedback, runs,
  traces and threads, serialized with ingestion by a project row lock. The
  project and its API keys remain. Deletion is a database operation; it does
  not rewrite WAL, existing backups, or guarantee physical erasure, and new
  events enqueued after the transaction can create new data.
- **Retention** (`retention_days` per project, 1–3650 or `null`) is best-effort
  maintenance by the Worker, based on trace `start_time`, with scan-interval
  delay; queued jobs are not cancelled by retention. See
  [docs/DEPLOYMENT.md §9.3](docs/DEPLOYMENT.md#93-retention) for caveats.
- **Backups** are full custom-format `pg_dump` archives containing every user,
  email, password hash, API-key hash, session hash, trace payload, feedback and
  job row (plus audit/rate-limit tables in v0.1.1). The v0.1.1 scripts encrypt
  and authenticate the dump + a manifest by default: **AES-256-CBC +
  HMAC-SHA256**, PBKDF2-HMAC-SHA256 (600,000 iterations), `.osmbackup` envelope;
  the key is read from a separate key file or
  `OPENSMITH_BACKUP_KEY_FILE`/`OPENSMITH_BACKUP_KEY` and is never written into
  the backup or logged. Wrong key, tampering and truncation are rejected before
  API/Worker stop or DB changes; after restore table row counts are compared
  with the manifest and `/ready` is checked. Legacy plaintext (`-Plaintext` /
  `--plaintext` opt-out) requires explicit restore flags and has no manifest.
  Restoring is destructive; see
  [docs/DEPLOYMENT.md §8](docs/DEPLOYMENT.md#8-backup-and-restore). Raw
  backup/restore validation evidence is not published; test restores yourself
  on a disposable stack before relying on backups.
  Key custody/rotation, offsite copies and schedules remain operator duties;
  losing the key makes encrypted backups unrecoverable. `OPENSMITH_SECRET_KEY`
  and `.env` must be protected separately.
- **Minimal audit trail (new in v0.1.1):** append-only `audit_events` records
  12 security-relevant action families (bootstrap, login success/failure/
  throttled, logout, password change, project create/update, API key
  create/rotate/revoke, project data delete, org rename, admin user create,
  feedback delete) with actor, target, IP, timestamp and non-secret metadata.
  Owner/admin can read them via
  `GET /api/v1/organizations/{org_id}/audit-events` (member 403, other org
  404, paginated/filterable); member/owner role checks are tested. This is a
  **best-effort operational trail, not a tamper-evident/compliance audit log**:
  it is not an append-only DB privilege boundary, has no retention/rotation,
  does not log every read/export or `PATCH /auth/me`, and is not forensic-grade
  against a DB administrator. Ordinary request/Worker logs and row timestamps
  remain. Do not rely on it for legal/forensic evidence.

### Supply chain and deployment

- Dependencies are pinned in `backend/requirements.txt` (plus
  `requirements-dev.txt` for tests), `frontend/package-lock.json`, and the SDK
  lockfiles; the backend image builds from `python:3.12-alpine` (digest-pinned),
  the Web build uses `node:22-alpine` and serves with `nginx:1.30-alpine`
  (digest-pinned), and PostgreSQL is `postgres:16-alpine` (digest-pinned). The
  release API image is flattened from that runtime (see `deploy/api-flat/`).
  Licence/notice disclosures for the v0.1.1 hardened Release
  Candidate are in the companion bundle
  [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md),
  with OS package lists in [deploy/notices/OS_PACKAGES.md](deploy/notices/OS_PACKAGES.md)
  and license texts under `deploy/notices/licenses/`; the older
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) remains for history. These
  are engineering notices, **not legal advice or legal approval**. Pinning is
  not a vulnerability-tracking program; rebuild and review advisories for your
  deployment.
- Images are built locally from the repository; v0.1.1 has **no published
  registry, no registry-attached image signature, no Rekor transparency entry,
  no RFC3161 timestamp, no OIDC/Fulcio identity and no SLSA/in-toto
  attestation**. `release/v0.1.1/` ships a **detached offline signed release
  manifest** plus per-image descriptors, CycloneDX SBOMs and source/notices
  hashes; public verification is documented in
  [release/v0.1.1/README.md](release/v0.1.1/README.md). The signature proves
  integrity and control of the release key, not independent build provenance
  or legal approval. Dependency scans (pip-audit/npm-audit/Trivy) were
  point-in-time checks, not a continuous vulnerability-tracking program.
  `react-router-dom` was upgraded to 7.18.8 to clear production advisories;
  remaining npm findings are dev-only and not shipped. Base-image digests are
  recorded in `deploy/images.lock`; digest pinning is recommended, not enforced
  by CI. Build from a source revision you trust and rebuild/review advisories.
- The API/Worker image runs as a non-root user (uid 10001). Compose uses no
  privileged mode, no host network and no host bind mounts; the only persistent
  data is the `opensmith_pgdata` volume. The nginx and PostgreSQL containers run
  with their upstream images' defaults. Anyone who can run Docker or read the
  host/volume effectively has full access to OpenSmith data and secrets.
- The app's database role is `POSTGRES_USER`, which is the database owner and
  (by default of the official image) a superuser. Least-privilege database
  roles and TLS to PostgreSQL are not configured by Compose.
- The simulated demo does not call an external LLM; OpenSmith itself does not
  proxy model traffic. The optional v0.1.1 local-model example calls a local
  Ollama endpoint from the example process (not from the API/Worker); it is
  opt-in and does not download models. Trace content is stored only in your
  PostgreSQL and served by your instance; the core stack makes no outbound
  telemetry calls. Backup and export flows write only where you direct them.

## Known security limitations and non-goals

These are deliberate v0.1.1 boundaries, not a complete list of every possible
issue. Reporters should still tell us if one of these can be turned into a
concrete vulnerability beyond what is described.

| Area | v0.1.1 limitation |
|---|---|
| Identity | No MFA, SSO, SAML/OIDC, SCIM, self-service signup, email verification, or email-based password reset. No user-management UI; users are created only via the instance-admin API. No role change, user deactivation/deletion, or membership removal. No global account lockout/CAPTCHA; only the shared per-(IP,email) login throttle described above. |
| Authorization | Organization roles only (`owner`/`admin`/`member`). No per-project roles, sharing, guest access, or cross-org access. Every organization member can read and export every project in the organization and submit feedback; there is no read-only vs feedback-only distinction or field-level access. Instance administrators are trusted and can create users in organizations. |
| Sessions | No admin session list/revocation UI; no idle timeout; sessions are not rotated on privilege changes; CSRF token is not rotated per request; changing `OPENSMITH_SECRET_KEY` logs everyone out. |
| Abuse resistance | Shared PostgreSQL fixed-window limits exist for login failures, per-API-key ingestion/OTLP/feedback and per-user query/export (429 + Retry-After); they are not a distributed botnet/DDoS defense, allow up to ~2x burst at window boundaries, and login throttling is per-(IP,email) with trusted-proxy assumptions. No quota/billing limits, request concurrency limiting or CAPTCHA; a valid API key or account can still consume storage/CPU within per-request size and rate limits. Put edge WAF/DDoS protection in front for public exposure. |
| Transport | No built-in TLS in the core Web container or certificate management; local self-signed reverse-proxy TLS config was validated, but public CA/domain HTTPS is NOT_RUN; HSTS is added by the TLS proxy config (API adds HSTS when `OPENSMITH_COOKIE_SECURE=true`; plain-HTTP static nginx responses do not); no CORS (same-origin only); no mTLS. |
| Data protection | No field-level or at-rest encryption for the live DB; no external object store; inline media is omitted; no DLP; redaction is key-name-based only (expanded in v0.1.1 to DB URLs/DSNs/JWT/bearer/api-key/secret_key and common PII field names, but free-text secrets/PII are not detected); no secure-erasure guarantee for deletion/retention; backups are encrypted by default in v0.1.1 (key custody/offsite/schedules are operator-owned; v0.1.0 backups were plaintext); WAL/backups may retain deleted data. |
| OTLP | Traces over HTTP only (protobuf/JSON, optional gzip). No gRPC, metrics or logs; not "full OpenTelemetry compatible". All span/resource attributes are preserved after key-name redaction, so sensitive values under unrecognized attribute names can be stored. |
| Audit/compliance | Minimal best-effort `audit_events` trail for 12 action families (owner/admin read endpoint); not tamper-evident, no retention/legal hold, not every read/export covered, no formal security certification (e.g. SOC 2/ISO 27001), no DPA/compliance documentation, no independent third-party penetration test. Internal review was performed by the project but detailed review records are not published; absence of reported findings is not proof of security. |
| Availability | Single-host Compose: one API, one Worker, one PostgreSQL, one volume. No HA/failover, no backup automation/scheduling, no tested replica configuration, no claimed RPO/RTO. Encrypted backup/restore scripts were validated on an isolated stack, but host loss means downtime and possible data loss; offsite copies, schedules and test restores remain the operator's responsibility. |
| Code execution | OpenSmith v0.1.1 does not execute agent code, prompts, tools or user-supplied code, and does not embed an agent runtime. Agent frameworks and model providers run in your environment and are outside OpenSmith's trust boundary. The local Ollama example runs in its own example process and requires an operator-provided local model. |
| Brand | "OpenSmith" conflicts with existing names; no trademark clearance or exclusivity is claimed and legal review is not approved. No PyPI/npm/Docker publication in v0.1.1. Install only from this repository; beware lookalike packages or domains. See [README.md](README.md). |

## Deployment hardening checklist

The full checklist with commands is in
[docs/DEPLOYMENT.md §13](docs/DEPLOYMENT.md#13-hardening-checklist). At minimum:

- [ ] Generate random secrets with a CSPRNG for `OPENSMITH_SECRET_KEY` (≥32
      chars) and a URL-safe `POSTGRES_PASSWORD`; never commit `.env`; store a
      copy of `.env`/secret key securely and separately from backups.
- [ ] Complete first-run bootstrap immediately, from a trusted network, before
      exposing the Web port. Keep at least two administrator credentials safe.
- [ ] Put TLS in front of the Web port; set `OPENSMITH_COOKIE_SECURE=true`; use
      HTTPS only; add HSTS at the proxy; restrict `OPENSMITH_WEB_BIND` to the
      proxy/interface and firewall 8000/5432 from other hosts.
- [ ] Change default database credentials; consider a least-privilege DB role;
      never publish PostgreSQL; keep API/PostgreSQL on loopback.
- [ ] Use separate projects and separate API keys per agent/environment; do not
      share keys; rotate on exposure; revoke unused keys; keep keys out of
      source, logs and browser storage.
- [ ] Grant `owner`/`admin` sparingly; remember `member` can read/export all
      project data in the organization and submit feedback. Remove users from
      the database only through a deliberate, qualified procedure (no API).
- [ ] Generate and custody a separate backup key (never in Git/backup/report),
      use the default encrypted `.osmbackup` flow, restrict access, keep copies
      off-host, and rehearse a restore on a disposable stack; know that losing
      the key makes backups unrecoverable. Legacy plaintext backups must be
      re-encrypted or deleted according to policy.
- [ ] Configure Docker log rotation (Compose does not) and retention for
      backups/exports; monitor database size, queue depth, dead letters and
      `/ready`.
- [ ] Review redaction needs (`OPENSMITH_REDACT_KEYS`), avoid sending secrets or
      unnecessary PII, set per-project retention, and remember backups/WAL are
      not rewritten by deletion.
- [ ] Tune the shared in-app limits (`OPENSMITH_RATE_LIMIT_*`) for your traffic
      and add reverse-proxy/WAF/DDoS rate limits and access controls for the
      Web/API and OTLP endpoints; set `OPENSMITH_TRUST_PROXY_HEADERS=false` if
      the API is directly reachable. Review the minimal audit trail and ship
      logs to a separate protected store.
- [ ] Restrict host/Docker access to trusted operators; patch the host, Docker,
      base images and dependencies; rebuild images from a trusted revision.
- [ ] Read [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md),
      [release/v0.1.1/README.md](release/v0.1.1/README.md),
      [deploy/https/README.md](deploy/https/README.md),
      [deploy/tls/README.md](deploy/tls/README.md), and the
      [companion notice bundle](deploy/notices/THIRD_PARTY_NOTICES.md) before
      exposing an instance.

## Security testing and review

- v0.1.1 was reviewed internally by the project; detailed review records, the
  risk register and raw test evidence are not part of the public repository.
  The public scope, limitations and verification entry points are this file,
  [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md), [CHANGELOG.md](CHANGELOG.md) and
  [release/v0.1.1/README.md](release/v0.1.1/README.md). This file does not
  claim that no vulnerabilities exist.
- **No independent third-party penetration test, bug-bounty program, or
  formal audit/compliance certification was performed for v0.1.1.** The
  project is an early open-source release; treat it accordingly and do not
  describe it as "enterprise-grade" or certified.
- Dependency and licence disclosures are in the companion bundle
  [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md)
  (with [OS_PACKAGES.md](deploy/notices/OS_PACKAGES.md)), the historical
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), and the public CycloneDX
  SBOMs under `release/v0.1.1/sbom/`. They are engineering records, not legal
  advice or legal approval. Report dependency vulnerabilities to the upstream
  project and, if OpenSmith's use is affected, to us as well.

## Responsible disclosure

We support coordinated disclosure. Please give us a reasonable opportunity to
investigate and address the issue before publishing details; we will work with
you on timing and credit. We will not pursue action against researchers who
follow this policy in good faith, avoid harm, and report promptly. If you
believe a report has been handled poorly, ask the maintainers for escalation
through the same private channel.

## Brand, name and non-affiliation

OpenSmith is an independent project. It is not affiliated with, endorsed by, or
sponsored by any other project or product named OpenSmith or Open Smith. The
name conflicts with existing public projects and possibly with unregistered or
registered rights; no exclusivity or trademark clearance is claimed and
trademark clearance is pending and legal review is not approved. In v0.1.1 the
project publishes no packages or
container images, so install only from the source repository and verify what
you install. Details: [README.md](README.md); see also the engineering notices
in [deploy/notices/THIRD_PARTY_NOTICES.md](deploy/notices/THIRD_PARTY_NOTICES.md).
