# OpenSmith — TLS termination (v0.1.1, local self-signed validation / reverse-proxy guide)

This directory contains a **tested local TLS setup** for OpenSmith v0.1.1 and the
operator runbook for putting TLS in front of the Web tier. It was validated with a
**self-signed certificate on an isolated stack** (11/11 local checks passed).
**Public HTTPS**
(public DNS/domain, CA-issued certificate, ACME/Let's Encrypt, external firewall)
is **NOT_RUN** and is not claimed; raw validation evidence is not published.
This is a local test harness, not a production certificate workflow. For the
production-shaped Caddy + ACME edge see
[`../https/README.md`](../https/README.md) (public CA/domain validation is still
BLOCKED/NOT_RUN), and for release status/verification see
[`../../release/v0.1.1/README.md`](../../release/v0.1.1/README.md).

OpenSmith's application containers still speak plain HTTP internally; TLS is
terminated by an nginx container in front of them. The Web container no longer
publishes a host port in the TLS overlay, so the terminator is the only external
entry point.

## Files

| File | Purpose |
|---|---|
| `nginx-tls.conf.template` | nginx config (envsubst template): :80 → 301 HTTPS; :443 TLSv1.2/1.3 + HTTP/2; HSTS on HTTPS only; `/api/` proxied **directly** to `api:8000` with `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto: https`, `X-Forwarded-Host`, `X-Forwarded-Port`, `X-Request-ID`; `/` → `web:80`; `/tls-healthz`; 5 MiB body cap; unbuffered API responses for NDJSON export |
| `docker-compose.tls.yml` | Overlay: adds `tls` (nginx:1.29-alpine); sets `OPENSMITH_COOKIE_SECURE=true` + `OPENSMITH_TRUST_PROXY_HEADERS=true` on api/worker; removes the Web host port (`ports: !reset []`); mounts certs read-only from `${OPENSMITH_TLS_CERTS_DIR}` (set it explicitly to a protected directory; the local-test default is a git-ignored scratch path); mounts the template to `/etc/nginx/templates/default.conf.template` |
| `generate-cert.sh` | Generates a **self-signed local test** certificate (`fullchain.pem`, `privkey.pem` mode 600 on native Linux fs). Never prints the key. Refuses keys inside tracked repo paths, `backups/`, reserved internal directories and `.git/`. Supports `--out-dir`, `--days`, `--cn`, `--force`. |

Private keys are never committed. Store certificates outside the repository in a
protected directory and point `OPENSMITH_TLS_CERTS_DIR` at it. The generator's
default output is a git-ignored scratch path for local tests only; do not use it
for real keys.

## Local test (what was validated)

```bash
# from the repository root (WSL/Linux with openssl; or any OpenSSL 1.1.1+ shell)
export OPENSMITH_TLS_CERTS_DIR="$HOME/.config/opensmith/tls-dev"
mkdir -p "$OPENSMITH_TLS_CERTS_DIR"
bash deploy/tls/generate-cert.sh --out-dir "$OPENSMITH_TLS_CERTS_DIR"
docker compose -f docker-compose.yml -f deploy/tls/docker-compose.tls.yml up -d

# Local TLS stack with non-privileged ports, loopback only:
#   OPENSMITH_TLS_HTTP_PORT=29081 OPENSMITH_TLS_HTTPS_PORT=29443
#   OPENSMITH_TLS_BIND=127.0.0.1 OPENSMITH_WEB_BIND=127.0.0.1
#   OPENSMITH_WEB_PORT=29080 OPENSMITH_API_PORT=29000 OPENSMITH_POSTGRES_PORT=55435
#   COMPOSE_PROJECT_NAME=opensmith-v011-tls OPENSMITH_PG_VOLUME=opensmith_v011_tls_pg
#   OPENSMITH_NETWORK=opensmith_v011_tls_net
# (Use an isolated Compose project/volume/network and spare ports so the test
#  stack cannot attach to your main data or ports.)
```

Open **https://localhost:29443/** (or `https://127.0.0.1:29443/`). The browser
shows a certificate warning because the certificate is self-signed; for local
curl/Python checks use `--cacert "$OPENSMITH_TLS_CERTS_DIR/fullchain.pem"` / `verify="..."` —
do **not** use `-k` for positive checks.

Expected behaviour (all verified in the local validation run):

- `http://…:29081/` and `/api/...` → `301` `Location: https://<host>:29443<path+query>`
  (no HSTS, no cookies on the redirect).
- HTTPS SPA + `/api/v1/*` → 200; `Set-Cookie`: `opensmith_session` `HttpOnly; Secure; SameSite=lax` and
  `opensmith_csrf` `Secure; SameSite=lax` (not HttpOnly); exactly one
  `Strict-Transport-Security: max-age=31536000; includeSubDomains` header on HTTPS.
- TLS 1.2 / 1.3 accepted; TLS 1.0 / 1.1 rejected with a protocol-version alert;
  plain HTTP sent to the TLS port → nginx `400`; TLS handshake to the HTTP port fails.
- Real client IP: the terminator overwrites `X-Real-IP` with `$remote_addr` and
  appends to `X-Forwarded-For`; a client-spoofed `X-Real-IP` is ignored and the
  audit `login_success` row records the terminator peer address. `/api/` bypasses
  the Web tier exactly so these headers are not overwritten.
- Fail closed: a missing or corrupt certificate makes the `tls` container exit /
  restart with an nginx `[emerg] cannot load certificate …` error; **both** the
  HTTPS port and the HTTP redirect port stop serving (no plaintext fallback).
  Restoring a valid cert and recreating the container recovers.

Run the automated validation:

```bash
# starts an isolated Compose project; requires an environment with the project's
# test dependencies (Docker Compose, Python 3.11+) and free loopback ports
python tests/v011/tls/run_tls_validation.py
```

Raw validation output is not part of the public repository.

## Production shape (NOT_RUN here)

1. Put a **CA-issued** certificate chain at `<certs>/fullchain.pem` and its key at
   `<certs>/privkey.pem` (e.g. Let's Encrypt via certbot/acme.sh, or your CA).
   Use a directory on a POSIX filesystem owned by root with the key mode 600
   (not a scratch/local-test directory on a workstation; do not use WSL drvfs
   for production keys).
2. Set:
   ```
   OPENSMITH_TLS_BIND=0.0.0.0
   OPENSMITH_TLS_HTTP_PORT=80
   OPENSMITH_TLS_HTTPS_PORT=443
   OPENSMITH_TLS_CERTS_DIR=/etc/opensmith/tls
   OPENSMITH_WEB_BIND=127.0.0.1        # belt-and-braces: web has no host port in the overlay anyway
   ```
   `OPENSMITH_COOKIE_SECURE=true` and `OPENSMITH_TRUST_PROXY_HEADERS=true` are set
   by the overlay for api/worker. Keep api (`127.0.0.1:${OPENSMITH_API_PORT}`) and
   postgres (`127.0.0.1:${OPENSMITH_POSTGRES_PORT}`) on loopback; firewall only
   80/443. Do not expose the Web container's host port.
3. `docker compose -f docker-compose.yml -f deploy/tls/docker-compose.tls.yml up -d`
4. Replace the certificate before expiry and recreate the `tls` container.
   Renewal/ACME automation, OCSP/CRL, HSTS preload, WAF and multi-node/HA are
   **not** provided or tested.

Changing the bind-mounted nginx template or certificate files requires
`docker compose … up -d --force-recreate tls` (or `docker compose restart tls`);
Compose does not track bind-mounted content. Changing `docker-compose.tls.yml`
itself triggers a normal recreate.

## Important notes / limitations

- **Do not claim production TLS from the local run.** Public DNS, CA-issued
  certs, browser warning-free trust, and external network access are NOT_RUN.
- `OPENSMITH_TRUST_PROXY_HEADERS=true` is safe only while the API is reachable
  only via loopback/the terminator (the terminator overwrites `X-Real-IP` and
  `X-Forwarded-For` is appended). If you expose the API port directly, set
  `OPENSMITH_TRUST_PROXY_HEADERS=false` and put the API behind loopback/firewall.
- HSTS is emitted by the terminator on HTTPS only (`max-age=31536000;
  includeSubDomains`, no `preload`); HTTP redirect responses carry no HSTS. The
  API also emits HSTS when `OPENSMITH_COOKIE_SECURE=true`; the terminator hides
  that copy on `/api/` and emits a single HSTS header itself.
- The `web` container is reachable only inside the Compose network in the TLS
  overlay; its own nginx still serves `/api/` for plain-HTTP local development
  (where the Web tier's internal proxy sets `X-Forwarded-Proto: http`).
- The terminator does not add CSP to `/api/` (the API sends its own security
  headers); the SPA CSP comes from the Web tier as before.
- `depends_on` makes the terminator start after postgres/api/web are healthy; if
  the API is recreated, the terminator resolves `api` through Docker's embedded
  DNS (`resolver 127.0.0.11 valid=10s`).
- Verified only with `nginx:1.29-alpine` on Docker Desktop's Linux daemon, single
  node, IPv4 loopback; IPv6-only, other nginx versions, non-Docker deployments
  and mTLS were not tested.
- For local certificate generation under WSL `/mnt/e`, POSIX modes are not
  enforced (drvfs reports 777); the key is protected by the Windows ACL of
  the containing directory. Use a native Linux path for real keys.
- Test helper files under `tests/v011/tls/` (`docker-compose.echo.yml`,
  `echo.conf`) are **only** for the header-propagation probe and must never be
  deployed; `OPENSMITH_TLS_API_UPSTREAM` exists to point the terminator's API
  upstream at that probe during validation (default `api:8000`).
