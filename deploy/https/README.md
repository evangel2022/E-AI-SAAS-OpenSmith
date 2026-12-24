# OpenSmith — production HTTPS edge (Caddy + automatic ACME)

This directory is the **production HTTPS deployment automation** for OpenSmith
v0.1.1. It terminates TLS with [Caddy 2.11.9](https://caddyserver.com/) in front
of the API and Web containers, obtains and renews a publicly-trusted certificate
from Let's Encrypt (ACME) automatically, redirects HTTP to HTTPS, emits HSTS on
HTTPS only, and forwards client-IP / scheme headers that the API trusts.

> **Status — read first.** Real-domain / real-CA HTTPS validation is **BLOCKED**
> in this release: no public domain, DNS control, reachable public 80/443 or
> ACME account/email was available, and no DNS or certificate purchases were
> made. What *was* validated is the **same Caddyfile + Compose overlay running
> locally with Caddy's internal CA on `localhost` over loopback 80/443**
> (`tests/public-release/https/run_local_validation.py`). That is a local
> configuration/behaviour test, **not** real CA or real-domain validation. See
> [release/v0.1.1/README.md](../../release/v0.1.1/README.md) for release
> status, public verification materials and known limitations; raw internal
> validation reports and evidence are not published. Public-release GO is
> **NO_GO** and public CA/domain HTTPS remains **BLOCKED/NOT_RUN**.
>
> The older `deploy/tls/` (nginx + self-signed certificate) remains a **local
> self-signed test harness only** — do not use it for public HTTPS and do not
> read its results as production TLS. This directory is the supported path for
> real public HTTPS.

---

## 1. Topology

```
client ──HTTP :80──► Caddy ──308──► https://<domain><path+query>
client ──HTTPS :443─► Caddy ──/api/*──► api:8000   (FastAPI; loopback 127.0.0.1:OPENSMITH_API_PORT only)
                                └─/*──────► web:80     (SPA nginx; no host port in this overlay)
Caddy: ACME (HTTP-01 + TLS-ALPN-01), TLS 1.2/1.3, HSTS, security headers; admin API loopback :2019 inside container
api/worker: OPENSMITH_COOKIE_SECURE=true, OPENSMITH_TRUST_PROXY_HEADERS=true
postgres: 127.0.0.1 only, unchanged
```

- `/api/*` (REST, auth, CSRF-protected writes, NDJSON export, OTLP/HTTP) goes
  **directly** to the API container, bypassing the Web tier, so the API receives
  Caddy's observed client IP and `X-Forwarded-Proto: https` and the Web tier
  cannot overwrite them.
- `/` (SPA, assets) goes to the Web container, which keeps its own CSP,
  `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
  `Permissions-Policy`, COOP/CORP and asset caching. The edge does not strip or
  duplicate those headers; it only sets HSTS (exactly one value) and removes
  `Server` / `X-Powered-By`.
- `web` no longer publishes a host port in this overlay, so Caddy is the only
  external entry point. `api` and `postgres` remain loopback-only.
- **No WebSocket** in the product: there is no WebSocket endpoint to proxy.
  Model streaming is chunked HTTP SSE from the local model provider (Ollama),
  which does not traverse this edge. The API's NDJSON export streams chunked
  through Caddy with response buffering disabled (`flush_interval -1`); that is
  what the local verification checks.

## 2. Files

| File | Purpose |
|---|---|
| `Caddyfile` | Production edge config: Automatic HTTPS/ACME (Let's Encrypt prod by default, staging via `OPENSMITH_ACME_CA`), automatic HTTP→HTTPS redirect, HSTS `max-age=31536000; includeSubDomains` (no `preload`), 5 MiB request-body cap, `/_edge/healthz`, `/api/*`→`api:8000`, `/`→`web:80`, `X-Real-IP` overwrite + `X-Forwarded-Proto/Host/Port`, no buffering. |
| `docker-compose.https.yml` | Overlay: adds `caddy` (pinned `caddy:2.11.9-alpine` image by default, `OPENSMITH_CADDY_IMAGE` override), sets `OPENSMITH_COOKIE_SECURE=true` + `OPENSMITH_TRUST_PROXY_HEADERS=true` on api/worker, removes the Web host port (`ports: !reset []`), persists ACME account/certs in named volumes. |
| `https.env.example` | Required/optional environment variables (domain, ACME email, CA, image, bind/ports, volume names). Copy into the untracked root `.env` or export them. |
| `preflight.py` | Pre-launch checks: domain syntax, ACME email, DNS A/AAAA (optional expected IP), ACME directory reachability, optional TCP 80/443. Stdlib only. Does **not** prove domain control or issue certs. |
| `ops.sh` | Bash ops helper: `validate`, `ps`, `status`, `logs`, `reload`, `recreate`, `backup`, `verify`. |
| `tests/public-release/https/verify_https.py` | Full post-launch verification: cert chain/expiry/SAN/issuer, TLS 1.2/1.3 accept + TLS 1.0/1.1 reject, redirect, HSTS, cookie flags, CSRF, API, Python SDK, TypeScript SDK, real OTel OTLP/HTTP, NDJSON export streaming. `--mode public` (system trust, no `-k`) or `--mode local` (Caddy internal CA; local test only). |
| `tests/public-release/https/run_local_validation.py` | Local-only end-to-end validation of this directory: static Caddyfile/Compose validation, isolated stack on loopback 80/443, internal-CA verify run, header-echo probe, fail-closed probes, teardown. |
| `tests/public-release/https/docker-compose.local.yml` | TEST-ONLY local overlay (localhost, loopback 80/443, internal CA, echo upstream). Never deploy. |

## 3. What the operator must provide (currently missing → BLOCKED)

| Resource | Why it is needed | Notes |
|---|---|---|
| **Public domain** (e.g. `opensmith.example.com`) | Caddy issues a certificate for the exact hostname(s); the certificate SAN must match the URL. | Add one or more names via `OPENSMITH_SITE_ADDRESS`; no wildcard support in this config (Caddy would need a DNS-01 provider build). |
| **DNS A/AAAA control** | Records must point at the host running Caddy before ACME validation can succeed. | `A` (IPv4) and/or `AAAA` (IPv6). TTL / propagation wait. **No DNS changes were made by this workstream.** If using an IPv6 record, the host must also accept traffic on `[::]:80/443`. |
| **Inbound TCP 80 and 443** (public IP, NAT/port-forward, firewall/security group) | Let's Encrypt validates via HTTP-01 (`:80`) or TLS-ALPN-01 (`:443`), and clients use `:443`. | Keep both open. No HTTP/3/UDP 443 needed (HTTP/3 is disabled in the Caddyfile). If a CDN/proxy sits in front, it must pass through ACME challenges or be set to DNS-only; Caddy needs to be the TLS terminator on 443. |
| **ACME email** (`OPENSMITH_ACME_EMAIL`) | ACME account contact and expiry/problem notices. | No commercial CA/account purchase is needed for Let's Encrypt. If a different ACME CA is mandated (e.g. internal/enterprise CA), set `OPENSMITH_ACME_CA`, or terminate at the org's own CA/load balancer outside this stack and point it at the loopback API/Web ports. |
| **Host with Docker + Compose** | Runs the existing stack + Caddy. | Ports 80/443 must be free (or forwarded to Caddy). Rootless/userns Docker and IPv6-only hosts were not tested. |
| **ACME rate-limit awareness** | Let's Encrypt production limits: 5 duplicate certs/week, 50 certs/registered domain/week, 5 failed validations/hour/account/hostname. | Use the staging procedure below for first-time debugging; then switch to production. |
| **Admin credentials for verification** | `verify_https.py` logs in over HTTPS and creates a temporary verification project. | `OPENSMITH_ADMIN_EMAIL` / `OPENSMITH_ADMIN_PASSWORD`; on an uninitialised stack the script can bootstrap the first admin instead. |

No domain, DNS, certificate, ACME account or public port was available in this
release environment; all were confirmed absent (see the HTTPS report §2).

## 4. Install / launch

### 4.1 Configure

Add to the untracked root `.env` (copy from `https.env.example`; keep the existing
DB/session secrets and ports):

```dotenv
OPENSMITH_SITE_ADDRESS=opensmith.example.com
OPENSMITH_ACME_EMAIL=ops@example.com
# Optional: staging dry-run (untrusted certs, no production rate-limit burn)
# OPENSMITH_ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory
# Optional: ECR Public mirror / digest pin (same official image)
# OPENSMITH_CADDY_IMAGE=public.ecr.aws/docker/library/caddy:2.11.9-alpine
```

`api`/`worker` get `OPENSMITH_COOKIE_SECURE=true` and
`OPENSMITH_TRUST_PROXY_HEADERS=true` from the overlay itself. Keep
`OPENSMITH_HTTPS_BIND=0.0.0.0`, ports 80/443; do not expose the API/Postgres
ports or Caddy's admin `:2019` publicly.

### 4.2 Preflight (DNS / ACME reachability)

```bash
python3 deploy/https/preflight.py \
  --domain opensmith.example.com --email ops@example.com \
  --expect-ip <public-IPv4-or-IPv6>
# run after DNS is in place; --check-ports after firewall/forwarding is ready
```

This checks DNS A/AAAA, public-address sanity, expected-IP match, and that the
ACME directory is reachable and looks valid. It does **not** prove you control
the domain or that the certificate is valid — run `verify_https.py` after launch.

### 4.3 Staging / dry-run (recommended first issuance)

```bash
# 1) switch to the Let's Encrypt staging directory
#    OPENSMITH_ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory in .env
docker compose -f docker-compose.yml -f deploy/https/docker-compose.https.yml up -d
docker compose -f docker-compose.yml -f deploy/https/docker-compose.https.yml logs -f caddy
# expect: "obtaining certificate" -> "certificate obtained successfully" with a STAGING issuer;
#         HTTP http://<domain>/ returns 308 to https://<domain>/, and HTTPS serves the app.
# Staging certificates are NOT publicly trusted: browsers/curl/verify_https.py public
# will reject the chain by design. Check issuance + redirect + headers here, e.g.:
openssl s_client -connect <domain>:443 -servername <domain> -showcerts </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates -ext subjectAltName
curl -sS -I http://<domain>/            # 308, Location: https://<domain>/
curl -sS --max-time 10 https://<domain>/_edge/healthz   # expected to FAIL verification (staging root)
# Do NOT run `verify_https.py --mode public` for staging and treat the chain failure as a product bug.

# 2) switch back to production and recreate Caddy:
#    remove/comment OPENSMITH_ACME_CA (defaults to Let's Encrypt production)
bash deploy/https/ops.sh recreate
bash deploy/https/ops.sh logs
# expect a new "certificate obtained successfully" for the production issuer.
```

Caddy keeps each issuer's certificates in the `opensmith_caddy_data` volume; after
switching CA it obtains a production certificate, and the staging one is no longer
selected. If issuance fails, read `ops.sh logs` — the container keeps running the
HTTP redirect/listener but HTTPS has no certificate (fail-closed; no plaintext
fallback).

### 4.4 Production launch

```bash
bash deploy/https/ops.sh validate        # docker compose config --quiet + caddy validate
docker compose -f docker-compose.yml -f deploy/https/docker-compose.https.yml up -d
bash deploy/https/ops.sh ps
bash deploy/https/ops.sh status          # loopback admin health + https://<domain>/_edge/healthz (system trust)
```

First run on an uninitialised database: either create the admin through the UI,
or let `verify_https.py` bootstrap one when `/api/v1/meta` reports
`bootstrap_required=true` (pass `--admin-email`/`--admin-password`). If the stack
is already initialised, pass existing admin credentials.

### 4.5 Verify real public HTTPS (system trust; no `-k`)

```bash
# from the repo root; needs requests + optional opentelemetry/Node for the OTLP/TS checks
export OPENSMITH_ADMIN_EMAIL='admin@example.com'
export OPENSMITH_ADMIN_PASSWORD='...'
python tests/public-release/https/verify_https.py \
  --mode public --base-url https://opensmith.example.com --http-url http://opensmith.example.com \
  --expect-version 0.1.1 --expect-issuer "Let's Encrypt" \
  --artifacts-dir ./https-verify-output
# or: OPENSMITH_ADMIN_EMAIL=... OPENSMITH_ADMIN_PASSWORD=... bash deploy/https/ops.sh verify
```

What the public run checks (51 checks, 1:1 with the local run, plus real trust):

- `C01–C05`: chain verified against the public CA bundle (certifi / requests
  default) **with hostname checking ON**; leaf not self-signed / not a local CA;
  not expired; remaining validity ≥ 14 days (`--min-validity-days`); issuer
  contains `--expect-issuer`; SAN covers the hostname.
- `C06–C07`: TLS 1.2 and TLS 1.3 accepted with verified handshakes; TLS 1.0 and
  1.1 rejected by the server with a protocol-version alert.
- `C08–C11`: HTTP→HTTPS redirect (308) preserves path+query, carries no
  HSTS/Set-Cookie; following it reaches HTTPS health; plain HTTP sent to the TLS
  port is rejected (no plaintext app).
- `C12–C19`: `/_edge/healthz`; SPA CSP/security headers preserved; HSTS exactly
  one value (`max-age=31536000; includeSubDomains`, no `preload` unless
  `--expect-preload`); no `Server`/`X-Powered-By`.
- `C20–C23`: API `/health` + `/meta` version; API HSTS exactly one value; API
  CSP/security headers preserved; unauthenticated `/auth/me` 401.
- `C24–C31`: bootstrap (if needed), login cookie flags (`opensmith_session`
  HttpOnly+Secure+SameSite=Lax; `opensmith_csrf` Secure, not HttpOnly), HSTS on
  login, session stored/sent over HTTPS, `/auth/me`, CSRF enforced (403 without
  token).
- `C32–C35`: project + ingest API key over HTTPS; API-key batch ingestion 202;
  run persisted and readable.
- `C36–C37`: Python SDK trace/run over HTTPS (`opensmith` from `sdks/python`),
  persisted.
- `C38–C39`: TypeScript SDK trace/run over HTTPS (`sdks/typescript/dist`),
  persisted.
- `C40–C41`: real OpenTelemetry SDK OTLP/HTTP `http/protobuf` export over HTTPS;
  span persisted with source `otlp`.
- `C42`: NDJSON export over HTTPS streams complete data with
  `Transfer-Encoding: chunked` and no buffering/truncation.

Side effects on the target stack (documented, non-destructive): the script
creates an archived project `https-verify-<UTCstamp>` with an ingest API key,
ingests one batch run + Python SDK run + TypeScript SDK run + OTLP span, exports
the project, then revokes the key, deletes the project data (typed confirmation)
and archives the project. OpenSmith has no hard project-delete endpoint, so the
empty archived project row remains. Run it in a maintenance window on a
production installation; `--skip-cleanup` keeps the data for inspection.

For the **local Caddy internal-CA test**, see §6; that mode is labelled
`LOCAL TEST ONLY` in every artifact and is never a substitute for §4.5.

## 5. Operations

### 5.1 Certificate renewal

Caddy renews in-process. `renew_interval` defaults to 10 minutes and the renewal
window is the last 1/3 of the certificate lifetime (about 30 days before expiry
for a 90-day Let's Encrypt certificate; ACME ARI is honoured). **No cron, no
systemd timer and no reload are needed for renewal.** ACME account and
certificates live in the `opensmith_caddy_data` named volume (`/data` inside the
container); `opensmith_caddy_config` holds the autosaved config (`/config`).
Losing the volume only forces re-issuance (subject to ACME rate limits) — back it
up as a secret.

Monitor expiry externally (e.g. from another host) by running the public
`verify_https.py` periodically, or:

```bash
openssl s_client -connect opensmith.example.com:443 -servername opensmith.example.com </dev/null 2>/dev/null \
  | openssl x509 -noout -issuer -dates -ext subjectAltName
```

`verify_https.py` fails when the leaf is expired or has fewer than 14 days left
(and reports the exact `notAfter`/days remaining).

### 5.2 Reload vs recreate

- **Caddyfile changed** (bind-mounted read-only): `bash deploy/https/ops.sh reload`
  runs `caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile` in the
  container (uses the loopback admin API). If reload fails, the old config keeps
  serving; fix and retry.
- **`.env` / image / Compose changed**: `bash deploy/https/ops.sh recreate`
  (`up -d --force-recreate caddy`). Caddy holds its certificates in the volume
  across recreation.
- **Caddy image update**: pin the new version, recreate Caddy, re-run
  `verify_https.py`; check `ops.sh validate` first.

### 5.3 Health & logs

- Container healthcheck: `wget http://127.0.0.1:2019/config/` (loopback admin
  API inside the container). This is liveness only; it does not prove public
  HTTPS/ACME.
- Public edge health: `https://<domain>/_edge/healthz` (responded by Caddy,
  verified chain, HSTS; not proxied).
- Application health: `https://<domain>/api/v1/health` (API).
- Logs: `bash deploy/https/ops.sh logs` — ACME issuance/renewal errors, TLS
  alerts, upstream errors. Caddy access logging is not enabled by default; add
  a `log` block if access logs are required (they may contain paths/query data;
  treat as sensitive).

### 5.4 Backup / restore (Caddy data)

```bash
bash deploy/https/ops.sh backup    # -> backups/caddy/caddy-volumes-<UTC>.tgz (mode 600)
```

The archive contains the ACME account key and certificate private keys — store
it encrypted/offline, never in Git. Restore while Caddy is stopped: extract the
archive over the `opensmith_caddy_data`/`opensmith_caddy_config` volumes (see the
command printed by `ops.sh backup`), then `ops.sh recreate`. The same volumes
should be included in host-level disaster-recovery backups; losing them does not
lose OpenSmith trace data (PostgreSQL is separate).

### 5.5 Rollback

`docker compose -f docker-compose.yml -f deploy/https/docker-compose.https.yml down`
(does not delete volumes without `-v`) and bring up the previous overlay/config.
If rolling back to plain HTTP (`deploy/tls` or base Compose), remember
`OPENSMITH_COOKIE_SECURE` must be false for plain-HTTP cookies to be sent (the
HTTPS overlay sets it true); do not silently downgrade a production site.

## 6. Local validation (what was actually run; NOT real CA/domain)

```powershell
# isolated local Compose project on loopback 80/443; Caddy internal CA;
# existing final images (no image rebuild/pull)
python tests/public-release/https/run_local_validation.py
```

- The **same** `deploy/https/Caddyfile` and `docker-compose.https.yml` are used;
  `docker-compose.local.yml` only overrides site=`localhost`, binds Caddy to
  `127.0.0.1:80/443`, points ACME at an unreachable local URL (no external ACME
  requests; `localhost` uses Caddy's internal CA) and adds the test-only nginx
  echo upstream.
- `caddy validate` + `caddy adapt` run against the production-shaped config
  (public domain `opensmith.example.com`, Let's Encrypt staging directory) with
  the official `caddy:2.11.9-alpine` image; missing domain/email and an invalid
  Caddyfile are proven to fail validation (fail-closed). No ACME request is made.
- The local Caddy internal-CA root is exported (public cert only; private keys
  stay in the Docker volume) to the run's local output directory; HTTPS without
  that root is proven to fail, and all positive checks use it explicitly (no
  `-k`, no `verify=False`).
- Exact counts, commands, JSON results and logs are written to the run's output
  directory; raw validation artifacts are not part of the public repository.
  This README and [release/v0.1.1/README.md](../../release/v0.1.1/README.md)
  summarize the scope and limitations.

**Not covered locally:** public DNS, external firewall/NAT, real ACME
issuance/challenge, CA-issued chain trust in browsers, real clock/expiry over
days, Let's Encrypt rate limits, CDN/proxy interplay, IPv6-only hosts, multi-node
high availability, WAF/DDoS protection, OCSP/CRL behaviour.

## 7. Security notes / limitations

- `OPENSMITH_TRUST_PROXY_HEADERS=true` is safe here because (a) the API stays
  bound to `127.0.0.1` and is reachable externally only through Caddy, and (b)
  Caddy overwrites `X-Real-IP` with the observed client / `{client_ip}` and sets
  `X-Forwarded-Proto: https`; incoming `X-Forwarded-*` from untrusted peers are
  ignored. **Do not expose the API port directly** while this is true. If the
  edge is itself behind a trusted CDN/L4 load balancer, configure Caddy
  `trusted_proxies` for that CDN's ranges and re-test — otherwise every client
  appears to be the CDN IP (rate limits/audit IPs wrong).
- HSTS is `max-age=31536000; includeSubDomains` and **not** `preload`. Before
  adding `preload`: confirm every subdomain is HTTPS-only, you control all of
  them, and you accept the preload-list requirements; preload is hard to undo.
  Add `; preload` to the Caddyfile header and pass `--expect-preload` to
  `verify_https.py` after confirmation. HSTS is emitted only on HTTPS; the HTTP
  redirect does not carry it (browsers that never saw HTTPS are not protected
  until the first HTTPS response).
- Cookies are `Secure` (set via `OPENSMITH_COOKIE_SECURE=true`), session cookie
  `HttpOnly`, CSRF double-submit cookie readable by the SPA; CSRF is still
  enforced server-side for state-changing requests.
- Request bodies are capped at 5 MiB at the edge with the API's smaller
  per-endpoint limits still enforced. A request declaring a larger
  `Content-Length` is rejected with `413 Request Entity Too Large` before
  proxying (verified with a headers-only TLS probe). A client that sends the
  full oversized body without waiting may see the connection closed/reset right
  after the 413; that is the edge closing the connection, not the app. API and
  Web still enforce their own CSP/security headers; Caddy only adds HSTS and
  strips `Server`/`X-Powered-By`.
- Caddy admin API (`localhost:2019`) is not published; keep it that way. Caddy
  volumes contain private keys/ACME account material — protect them.
- No WAF, edge rate limiting, mTLS, IP allow-listing, OCSP staple assertions or
  HA are provided. Caddy uses the OS trust store? No — ACME runs against the
  configured CA; clients must trust the issuing CA. Single Caddy instance +
  local Docker volume: multi-node deployments need a shared cert storage /
  external load balancer design, not tested.
- HTTP/3 (QUIC/UDP 443) is disabled to keep firewall requirements TCP 80/443.
- Caddy is tag-pinned (`caddy:2.11.9-alpine`) by default; for strongest supply
  chain, set `OPENSMITH_CADDY_IMAGE` to a digest-pinned image and re-run
  `ops.sh validate` + `verify_https.py`. The official image was pulled in this
  environment from the ECR Public mirror
  `public.ecr.aws/docker/library/caddy:2.11.9-alpine`
  (`sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0`)
  because Docker Hub was blocked; production can use `caddy:2.11.9-alpine` or
  that mirror.
- `deploy/tls/` (nginx self-signed) is a **local test harness**, not production
  HTTPS. Do not mix it with this overlay.

## 8. Troubleshooting

| Symptom | Likely cause / action |
|---|---|
| `caddy` container exits immediately | Missing/invalid `OPENSMITH_SITE_ADDRESS` or `OPENSMITH_ACME_EMAIL`, invalid Caddyfile, or port 80/443 in use. Run `ops.sh validate`; `docker compose ... logs caddy`. |
| ACME "challenge failed" / timeout | DNS not pointing at this host, NAT/firewall not forwarding 80/443, or a proxy/CDN intercepting. Verify with `preflight.py --expect-ip ... --check-ports`; check `ops.sh logs`; use staging CA while debugging to avoid production rate limits. |
| HTTPS handshake fails / no cert | Issuance has not succeeded yet or CA is unreachable. Check logs; HTTP redirect may still answer. No plaintext app fallback exists by design. |
| Browser warning but `openssl s_client` shows a cert | You are on staging CA or behind a TLS-intercepting proxy; production cert must be publicly trusted. |
| `verify_https.py public` fails `C01` chain | Wrong/untrusted issuer (staging?), DNS/SNI mismatch, clock skew, or a proxy re-terminating TLS. `C01` evidence shows the issuer/SAN/notAfter. |
| Cookies missing after login | `OPENSMITH_COOKIE_SECURE` not true, or you are testing over plain HTTP; the overlay pins it true. |
| 502 from Caddy | API/Web container unhealthy or recreated; `ops.sh ps`, `docker compose ... logs api web`. Caddy resolves `api`/`web` via Docker DNS. |
| `X-Real-IP` shows proxy/LB IP | Edge is behind a CDN/LB; configure Caddy `trusted_proxies` for trusted ranges and re-run the echo/local probe logic on that topology. |
| ACME/LE rate-limited | Wait for the window or use another configured CA; use staging for tests; reduce duplicate recreations (cert volume persists across recreates). |
| `ops.sh status` fails curl | Certificate not yet issued, DNS mismatch, or firewall; check `ops.sh logs`. |

## 9. Required before claiming public HTTPS

1. Provide the domain + DNS A/AAAA + public 80/443 + ACME email (or an org CA
   design) and a host.
2. Run staging (§4.3), then production (§4.4).
3. Run `verify_https.py --mode public --expect-issuer "Let's Encrypt"` against
   the real domain and archive the artifact; confirm `C01` issuer/SAN/expiry and
   all 51 required checks PASS.
4. Save external evidence: cert chain (`openssl s_client -showcerts`), DNS
   (`dig`), firewall reachability, `curl -I`, and a browser screenshot without
   certificate warnings. Update the HTTPS validation report status from
   **BLOCKED** to the observed result.
