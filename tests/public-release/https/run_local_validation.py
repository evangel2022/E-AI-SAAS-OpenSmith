#!/usr/bin/env python3
"""OpenSmith — LOCAL validation of the deploy/https production automation.

What this does (all on loopback, isolated Compose project `opensmith-prh-https`):
  1. Static/rendered validation of the production Compose override and Caddyfile
     (docker compose config; `caddy validate` + `caddy adapt` with a real-looking
     public domain and the Let's Encrypt staging directory; fail-closed checks for
     missing site address / invalid Caddyfile).
  2. Starts an ISOLATED stack from the existing v0.1.1 images (--no-build,
     --pull never; never touches the main stack 18080/18000/55433 or its
     images/volumes) with the SAME deploy/https Caddyfile + Compose override,
     overridden to site=localhost, loopback standard ports 80/443 (IPv4), and Caddy's
     INTERNAL CA (NOT a public CA, NOT real-domain validation).
  3. Exports the Caddy internal-CA root (public cert only; private keys stay in
     Docker volume), then runs tests/public-release/https/verify_https.py
     --mode local: cert chain/expiry/SAN/protocols, redirect, HSTS, cookies,
     CSRF, API, Python SDK, TypeScript SDK, real OTel OTLP/HTTP, NDJSON export.
  4. Runs the header-echo probe (real Caddy edge -> test-only nginx echo
     upstream) proving X-Real-IP overwrite and X-Forwarded-Proto/Host/Port, then
     restores the real API upstream.
  5. Runtime fail-closed checks: plain HTTP to the TLS port is rejected; TLS
     handshake to the redirect port fails; certificate is untrusted without the
     local CA root (no -k in positive checks); no plaintext app fallback.
  6. Tears the isolated project down (down -v) and records main-stack health
     before/after plus artifact SHA-256s.

Everything here is LOCAL_TEST_ONLY. It does not validate a public domain, a
CA-issued certificate, ACME issuance, external firewall/NAT, or public DNS.
Those remain BLOCKED until a real domain/DNS/ports/ACME email are provided and
verify_https.py --mode public is run.

Run with the QA venv (requests + httpx + opentelemetry + opensmith installed):
  tests/qa/.venv/Scripts/python.exe tests/public-release/https/run_local_validation.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
DEFAULT_ART = ROOT / "artifacts" / "public-release-hardening" / "https" / "local"
ISOLATED = {
    "COMPOSE_PROJECT_NAME": "opensmith-prh-https",
    "OPENSMITH_PG_VOLUME": "opensmith_prh_https_pg",
    "OPENSMITH_NETWORK": "opensmith_prh_https_net",
    "OPENSMITH_CADDY_DATA_VOLUME": "opensmith_prh_https_caddy_data",
    "OPENSMITH_CADDY_CONFIG_VOLUME": "opensmith_prh_https_caddy_config",
    "OPENSMITH_WEB_BIND": "127.0.0.1",
    "OPENSMITH_WEB_PORT": "29080",
    "OPENSMITH_API_PORT": "29000",
    "OPENSMITH_POSTGRES_PORT": "55436",
    "OPENSMITH_SITE_ADDRESS": "localhost",
    "OPENSMITH_ACME_EMAIL": "local-test@example.invalid",
    "OPENSMITH_HTTPS_BIND": "127.0.0.1",
    "OPENSMITH_HTTPS_HTTP_PORT": "80",
    "OPENSMITH_HTTPS_HTTPS_PORT": "443",
    "OPENSMITH_HTTPS_API_UPSTREAM": "api:8000",
    "OPENSMITH_HTTPS_TEST_API_UPSTREAM": "api:8000",
    "OPENSMITH_CADDY_IMAGE": os.environ.get("OPENSMITH_CADDY_IMAGE", "public.ecr.aws/docker/library/caddy:2.11.9-alpine"),
}
MAIN_WEB = "http://127.0.0.1:18080/api/v1/health"
MAIN_API = "http://127.0.0.1:18000/api/v1/health"
CADDY_IMAGE_PRIMARY = ISOLATED["OPENSMITH_CADDY_IMAGE"]

RESULTS: list[dict] = []
LOGS: Path
ART: Path
ENV: dict[str, str]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# Local test only: Docker Desktop publishes the loopback ports on 127.0.0.1 (IPv4)
# only; Windows resolves "localhost" to ::1 first and the connect attempt can
# stall for seconds before falling back. Force IPv4 for the localhost test host
# so requests/ssl/httpx/OTel reach the Caddy edge promptly. This never changes
# DNS or the Host/SNI/certificate hostname ("localhost"), and is never used by
# the public real-domain verification.
_ORIG_GETADDRINFO = socket.getaddrinfo


def _getaddrinfo_local_ipv4(host, port, family=0, type=0, proto=0, flags=0):  # type: ignore[no-untyped-def]
    if host in ("localhost", b"localhost"):
        return _ORIG_GETADDRINFO("127.0.0.1", port, socket.AF_INET, type, proto, flags)
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


socket.getaddrinfo = _getaddrinfo_local_ipv4


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def log(msg: str) -> None:
    print(msg, flush=True)


def record(cid: str, name: str, ok: bool | None, detail: str = "", *, required: bool = True,
           evidence: object | None = None) -> bool:
    status = "PASS" if ok is True else ("FAIL" if ok is False else "NOT_RUN")
    entry = {"id": cid, "name": name, "status": status, "required": required, "detail": str(detail)[:1600]}
    if evidence is not None:
        entry["evidence"] = evidence
    RESULTS.append(entry)
    log(f"{status:7s} {cid} {name}" + (f"  [{entry['detail'][:300]}]" if entry["detail"] else ""))
    return ok is True


def run(cmd: list[str], *, env_extra: dict[str, str] | None = None, log_name: str | None = None,
        timeout: int = 300, cwd: Path | None = None) -> dict:
    env = dict(ENV)
    if env_extra:
        env.update(env_extra)
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd or ROOT), env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        rc, out, err = 124, str(exc.stdout or ""), f"TIMEOUT after {timeout}s: {exc.stderr or ''}"
    dur = round(time.time() - t0, 2)
    result = {"cmd": cmd, "rc": rc, "out": out, "err": err, "duration_s": dur}
    if log_name:
        (LOGS / log_name).write_text(
            f"$ {' '.join(cmd)}\n# rc={rc} duration={dur}s at {now()}\n--- stdout ---\n{out}\n--- stderr ---\n{err}\n",
            encoding="utf-8")
    return result


def compose(*args: str, env_extra: dict[str, str] | None = None, log_name: str | None = None,
            timeout: int = 300, local_override: bool = True) -> dict:
    cmd = ["docker", "compose", "-f", "docker-compose.yml", "-f", "deploy/https/docker-compose.https.yml"]
    if local_override:
        cmd += ["-f", "tests/public-release/https/docker-compose.local.yml"]
    cmd += list(args)
    return run(cmd, env_extra=env_extra, log_name=log_name, timeout=timeout)


def health_of(service: str) -> str:
    r = compose("ps", "--format", "json", timeout=40)
    text = r["out"].strip()
    rows = []
    if text.startswith("["):
        try:
            rows = json.loads(text)
        except Exception:  # noqa: BLE001
            rows = []
    else:
        for line in text.splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
    for row in rows:
        if row.get("Service") == service:
            return row.get("Health") or row.get("State") or "unknown"
    return "absent"


def wait_health(services: tuple[str, ...], timeout: int = 240) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = {s: health_of(s) for s in services}
        if all(v == "healthy" for v in last.values()):
            return last
        time.sleep(3)
    return last


def main_stack() -> dict:
    out = {}
    for key, url in (("web", MAIN_WEB), ("api", MAIN_API)):
        try:
            r = requests.get(url, timeout=5)
            out[key] = {"status": r.status_code, "version": r.json().get("version") if r.headers.get("content-type", "").startswith("application/json") else None}
        except Exception as exc:  # noqa: BLE001
            out[key] = {"error": f"{type(exc).__name__}: {exc}"[:160]}
    return out


def ssl_probe(host: str, port: int, *, ca_file: str | None = None, verify: bool = False, timeout: float = 6.0) -> dict:
    try:
        ctx = ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
        if verify:
            ctx.check_hostname = True
            ctx.verify_mode = ssl.CERT_REQUIRED
        else:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ss:
                return {"handshake_succeeded": True, "version": ss.version(),
                        "cipher": ss.cipher()[0] if ss.cipher() else None}
    except Exception as exc:  # noqa: BLE001
        return {"handshake_succeeded": False, "error": f"{type(exc).__name__}: {exc}"[:240]}


def main() -> int:
    global ART, LOGS, ENV
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts-dir", default=str(DEFAULT_ART))
    ap.add_argument("--keep", action="store_true", help="do not tear down the isolated stack (debug)")
    ap.add_argument("--skip-cleanup", action="store_true")
    args = ap.parse_args()
    ART = Path(args.artifacts_dir)
    if not ART.is_absolute():
        ART = ROOT / ART
    LOGS = ART / "logs"
    if ART.exists() and not args.keep:
        shutil.rmtree(ART)
    LOGS.mkdir(parents=True, exist_ok=True)
    ENV = dict(os.environ)
    ENV.update(ISOLATED)
    started = now()
    meta: dict = {"schema": "opensmith-https-local-validation/1.0", "step": "init", "started_at": started,
                  "local_test_only": True, "nested_verify": None, "echo_probe": None,
                  "caddy_image": CADDY_IMAGE_PRIMARY, "images": {}, "main_stack_before": None, "main_stack_after": None}

    # ---------------- 0. preflight --------------------------------------------
    log("=" * 80)
    log("OpenSmith deploy/https LOCAL validation — Caddy internal CA, loopback, isolated project")
    log("LOCAL TEST ONLY — this is NOT real CA / real-domain / ACME validation.")
    log("=" * 80)
    meta["main_stack_before"] = main_stack()
    meta["git"] = {"head": run(["git", "rev-parse", "HEAD"], timeout=20).get("out", "").strip() or "(no commits)",
                   "branch": run(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=20).get("out", "").strip()}
    compose_images = []
    import re as _re0

    for _m0 in _re0.finditer(r"^\s+image:\s*(\S+)\s*$", (ROOT / "docker-compose.yml").read_text(encoding="utf-8"), _re0.M):
        if _m0.group(1) not in compose_images:
            compose_images.append(_m0.group(1))
    required_images = compose_images + ["nginx:1.29-alpine", CADDY_IMAGE_PRIMARY]
    meta["compose_images"] = compose_images
    for name in required_images:
        r = run(["docker", "image", "inspect", name, "--format", "{{.Id}} {{.Created}}"], timeout=40)
        meta["images"][name] = r["out"].strip() if r["rc"] == 0 else "MISSING"
    record("L00", "Preflight: required local images present (compose api/web/postgres + echo nginx + Caddy)",
           all(v != "MISSING" for v in meta["images"].values()), json.dumps(meta["images"]))
    record("L00b", "Main stack observed before (not touched)", "error" not in meta["main_stack_before"].get("web", {}),
           json.dumps(meta["main_stack_before"]), required=False)
    if "MISSING" in meta["images"].values():
        (ART / "local-validation.json").write_text(json.dumps({"meta": meta, "checks": RESULTS, "ok": False}, indent=2), encoding="utf-8")
        return 1

    # ---------------- 1. static: compose render + caddy validate/adapt ---------
    log("\n--- 1. static validation (production shape + local shape + fail-closed) ---")
    try:
        from ssl import _ssl  # type: ignore  # noqa: F401
    except Exception:  # noqa: BLE001
        pass
    prod_env = {
        "POSTGRES_PASSWORD": "placeholder-not-a-real-password",
        "OPENSMITH_SECRET_KEY": "placeholder-not-a-real-secret-key-0123456789abcdef0123456789abcdef",
        "OPENSMITH_SITE_ADDRESS": "opensmith.example.com",
        "OPENSMITH_ACME_EMAIL": "ops@example.com",
        "OPENSMITH_ACME_CA": "https://acme-staging-v02.api.letsencrypt.org/directory",
        "OPENSMITH_HTTPS_BIND": "0.0.0.0",
        "OPENSMITH_HTTPS_HTTP_PORT": "80",
        "OPENSMITH_HTTPS_HTTPS_PORT": "443",
    }
    prod_cfg = compose("config", env_extra=prod_env, log_name="01-compose-config-prod.log", timeout=90, local_override=False)
    (ART / "compose-https-prod-rendered.yml").write_text(prod_cfg["out"], encoding="utf-8")
    record("L01", "Production compose overlay renders (docker compose config)", prod_cfg["rc"] == 0,
           (prod_cfg["err"] or "ok")[-300:])
    # local shape: strip real secrets from the rendered evidence
    loc_env = dict(prod_env)
    loc_env.update({"OPENSMITH_SITE_ADDRESS": "localhost", "OPENSMITH_ACME_EMAIL": "local-test@example.invalid",
                    "OPENSMITH_ACME_CA": "http://127.0.0.1:9/directory", "OPENSMITH_HTTPS_BIND": "127.0.0.1",
                    "OPENSMITH_HTTPS_HTTP_PORT": "80", "OPENSMITH_HTTPS_HTTPS_PORT": "443"})
    loc_cfg = compose("config", env_extra=loc_env, log_name="01-compose-config-local.log", timeout=90)
    (ART / "compose-https-local-rendered.yml").write_text(loc_cfg["out"], encoding="utf-8")
    record("L02", "Local test overlay renders on top of the production overlay", loc_cfg["rc"] == 0,
           (loc_cfg["err"] or "ok")[-300:])
    prod_text = prod_cfg["out"]
    import re as _re

    _m = _re.search(r"^  web:\n(.*?)(?=^  [a-z0-9_-]+:|\Z)", prod_text, _re.S | _re.M)
    web_block = _m.group(1) if _m else ""
    checks = {
        "web has no published host port in HTTPS overlay": bool(web_block) and "published:" not in web_block and "ports:" not in web_block,
        "caddy publishes 80 and 443": ('published: "80"' in prod_text and 'published: "443"' in prod_text),
        "api + worker force OPENSMITH_COOKIE_SECURE true": prod_text.count('OPENSMITH_COOKIE_SECURE: "true"') >= 2,
        "api + worker force OPENSMITH_TRUST_PROXY_HEADERS true": prod_text.count('OPENSMITH_TRUST_PROXY_HEADERS: "true"') >= 2,
        "caddy mounts Caddyfile read-only": "target: /etc/caddy/Caddyfile" in prod_text and "read_only: true" in prod_text,
        "caddy data/cert volume mounted at /data": "target: /data" in prod_text,
    }
    for i, (name, ok) in enumerate(checks.items()):
        record(f"L03-{i}", f"Compose render: {name}", ok, "" if ok else "rendered config check failed")
    real_secrets = []
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(("POSTGRES_PASSWORD=", "OPENSMITH_SECRET_KEY=")):
                real_secrets.append(line.split("=", 1)[1].strip().strip('"').strip("'"))
    leaked = [s for s in real_secrets if s and s in prod_text]
    record("L04", "No real .env secrets in rendered evidence files",
           "placeholder-not-a-real-password" in prod_text and not leaked,
           f"placeholder env was used for rendering; real .env secrets found in evidence: {len(leaked)}")

    # caddy validate: production shape (public domain + staging CA) and fail-closed cases
    caddy_mount = f"{ROOT / 'deploy' / 'https' / 'Caddyfile'}:/etc/caddy/Caddyfile:ro"
    caddy_run_base = ["docker", "run", "--rm", "--entrypoint", "caddy", "-v", caddy_mount]

    def caddy_cmd(caddy_args: list[str], env_map: dict[str, str], log_name: str, timeout: int = 90) -> dict:
        cmd = list(caddy_run_base)
        for k, v in env_map.items():
            cmd += ["-e", f"{k}={v}"]
        cmd += [CADDY_IMAGE_PRIMARY] + caddy_args
        return run(cmd, log_name=log_name, timeout=timeout)

    cinfo = run(["docker", "image", "inspect", CADDY_IMAGE_PRIMARY], timeout=40)
    try:
        ci = json.loads(cinfo["out"])[0]
        meta["caddy_image_info"] = {"id": ci.get("Id"), "repo_digests": ci.get("RepoDigests"),
                                    "created": ci.get("Created"), "cmd": (ci.get("Config") or {}).get("Cmd"),
                                    "env_xdg": [e for e in ((ci.get("Config") or {}).get("Env") or []) if e.startswith("XDG_")]}
    except Exception as exc:  # noqa: BLE001
        meta["caddy_image_info"] = {"parse_error": f"{type(exc).__name__}: {exc}"}
    validate_env = {"OPENSMITH_SITE_ADDRESS": "opensmith.example.com", "OPENSMITH_ACME_EMAIL": "ops@example.com",
                    "OPENSMITH_ACME_CA": "https://acme-staging-v02.api.letsencrypt.org/directory"}
    val = caddy_cmd(["validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"], validate_env,
                    "02-caddy-validate-prod.log", timeout=90)
    record("L05", "caddy validate — production-shaped Caddyfile (public domain + Let's Encrypt staging CA)",
           val["rc"] == 0, (val["out"] + val["err"]).strip()[-400:])
    adapt = caddy_cmd(["adapt", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"], validate_env,
                      "02-caddy-adapt-prod.log", timeout=90)
    (ART / "caddy-adapt-prod.json").write_text(adapt["out"], encoding="utf-8")
    record("L06", "caddy adapt — production Caddyfile produces JSON config", adapt["rc"] == 0 and adapt["out"].strip().startswith("{"),
           f"rc={adapt['rc']} bytes={len(adapt['out'])}")
    adapted_ok = False
    try:
        aj = json.loads(adapt["out"])
        app = aj.get("apps", {}).get("http", {})
        servers = app.get("servers", {})
        srv_text = json.dumps(servers)
        srv_low = srv_text.lower()
        adapted_ok = ("opensmith.example.com" in srv_text and ":443" in srv_text
                      and "strict-transport-security" in srv_low
                      and "x-real-ip" in srv_low and "x-forwarded-proto" in srv_low and "request_body" in srv_low
                      and "api:8000" in srv_text and "web:80" in srv_text)
        meta["caddy_adapt"] = {"servers": list(servers), "hosts": "opensmith.example.com" in srv_text,
                               "tls443": ":443" in srv_text, "hsts": "Strict-Transport-Security" in srv_text,
                               "request_body": "request_body" in srv_text}
        meta["caddy_adapt"]["listen"] = sorted({s.get("listen", [None])[0] for s in servers.values() if isinstance(s.get("listen"), list) and s.get("listen")})
    except Exception as exc:  # noqa: BLE001
        meta["caddy_adapt"] = {"parse_error": f"{type(exc).__name__}: {exc}"}
    record("L07", "Adapted JSON contains site host, :443, HSTS, X-Real-IP/X-Forwarded-Proto, request_body, api/web upstreams",
           adapted_ok, json.dumps(meta.get("caddy_adapt", {}))[:400])

    # fail-closed: missing OPENSMITH_SITE_ADDRESS -> Caddy refuses to validate
    bad1 = caddy_cmd(["validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
                     {"OPENSMITH_ACME_EMAIL": "ops@example.com"}, "02-caddy-validate-missing-site.log", timeout=90)
    record("L08", "Fail-closed: caddy validate refuses config when OPENSMITH_SITE_ADDRESS is unset",
           bad1["rc"] != 0 and "OPENSMITH_SITE_ADDRESS" not in (bad1["err"] + bad1["out"]), 
           f"rc={bad1['rc']} err={(bad1['err'] + bad1['out']).strip()[-260:]}")
    badcf = ART / "caddy-invalid-test.Caddyfile"
    badcf.write_text(
        (ROOT / "deploy" / "https" / "Caddyfile").read_text(encoding="utf-8").replace(
            "\thandle /_edge/healthz {", "\tthis_is_not_a_caddy_directive\n\n\thandle /_edge/healthz {", 1),
        encoding="utf-8")
    bad2 = run(["docker", "run", "--rm", "--entrypoint", "caddy", "-v", f"{badcf}:/etc/caddy/Caddyfile:ro",
                "-e", "OPENSMITH_SITE_ADDRESS=opensmith.example.com", "-e", "OPENSMITH_ACME_EMAIL=ops@example.com",
                CADDY_IMAGE_PRIMARY, "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
               log_name="02-caddy-validate-invalid-config.log", timeout=90)
    record("L09", "Fail-closed: caddy validate rejects an invalid Caddyfile", bad2["rc"] != 0 and "this_is_not_a_caddy_directive" in (bad2["err"] + bad2["out"]),
           f"rc={bad2['rc']} err={(bad2['err'] + bad2['out']).strip()[-260:]}")
    missing_email = caddy_cmd(["validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
                              {"OPENSMITH_SITE_ADDRESS": "opensmith.example.com"}, "02-caddy-validate-missing-email.log", timeout=90)
    record("L10", "Fail-closed: caddy validate refuses config when OPENSMITH_ACME_EMAIL is unset",
           missing_email["rc"] != 0, f"rc={missing_email['rc']} err={(missing_email['err'] + missing_email['out']).strip()[-260:]}")

    caddyfile_text = (ROOT / "deploy" / "https" / "Caddyfile").read_text(encoding="utf-8")
    noncomment = "\n".join(line for line in caddyfile_text.splitlines() if not line.lstrip().startswith("#"))
    static_checks = {
        "HSTS max-age=31536000; includeSubDomains (no preload by default)": 'Strict-Transport-Security "max-age=31536000; includeSubDomains"' in noncomment and "preload" not in noncomment,
        "request body cap 5MiB": "max_size 5MiB" in caddyfile_text,
        "HTTP/1.1 + HTTP/2 only (no UDP/HTTP3 requirement)": "protocols h1 h2" in caddyfile_text and "h3" not in caddyfile_text.replace("HTTP/3", ""),
        "X-Real-IP overwritten with {client_ip}": caddyfile_text.count("header_up X-Real-IP {client_ip}") == 2,
        "X-Forwarded-Proto forced to https": caddyfile_text.count("header_up X-Forwarded-Proto https") == 2,
        "flush_interval -1 (no response buffering / streaming)": caddyfile_text.count("flush_interval -1") == 2,
        "no tls internal / self-signed / insecure_skip_verify / auto_https off": all(x not in caddyfile_text for x in ("tls internal", "insecure_skip_verify", "auto_https off")),
        "ACME CA configurable (staging / dry-run)": "OPENSMITH_ACME_CA" in caddyfile_text and "acme-staging" in caddyfile_text,
        "no explicit HTTP site block (redirect is Caddy Automatic HTTPS)": "http://" not in caddyfile_text.replace("https://", "").replace("http://127.0.0.1", ""),
    }
    for i, (name, ok) in enumerate(static_checks.items()):
        record(f"L11-{i}", f"Caddyfile static: {name}", ok)

    # ---------------- 2. start isolated stack ---------------------------------
    log("\n--- 2. start isolated stack (existing v0.1.1 images, no build, no pull) ---")
    up = compose("up", "-d", "--no-build", "--pull", "never", log_name="03-compose-up.log", timeout=420)
    record("L12", "Isolated HTTPS stack starts (no build, no pull)", up["rc"] == 0, (up["err"] or "ok")[-500:])
    if up["rc"] != 0:
        (ART / "local-validation.json").write_text(json.dumps({"meta": meta, "checks": RESULTS, "ok": False}, indent=2), encoding="utf-8")
        return 1
    hs = wait_health(("postgres", "api", "worker", "web", "caddy"), timeout=300)
    meta["health"] = hs
    record("L13", "All services healthy (postgres/api/worker/web/caddy)", all(v == "healthy" for v in hs.values()), json.dumps(hs))
    if not all(v == "healthy" for v in hs.values()):
        compose("logs", "--no-color", "--tail", "80", "caddy", log_name="03-caddy-logs.log", timeout=90)
        compose("logs", "--no-color", "--tail", "40", "api", log_name="03-api-logs.log", timeout=90)

    # ---------------- 3. export local CA root + untrusted-CA probe ------------
    log("\n--- 3. export Caddy internal-CA root and verify trust behaviour ---")
    cid = compose("ps", "-q", "caddy", timeout=40)["out"].strip().splitlines()[0] if compose("ps", "-q", "caddy", timeout=40)["out"].strip() else ""
    root_found = run(["docker", "exec", cid, "sh", "-c", "find /data -name root.crt"], log_name="04-root-find.log", timeout=40) if cid else {"rc": 1, "out": "", "err": "no caddy container"}
    root_paths = [x.strip() for x in root_found["out"].splitlines() if x.strip()]
    root_dst = ART / "caddy-local-root.crt"
    root_ok = False
    if cid and root_paths:
        cp = run(["docker", "cp", f"{cid}:{root_paths[0]}", str(root_dst)], log_name="04-root-cp.log", timeout=60)
        root_ok = cp["rc"] == 0 and root_dst.is_file()
    record("L14", "Caddy internal-CA root exported (public cert only; private keys stay in Docker volume)",
           root_ok, f"path={root_paths[0] if root_paths else 'not found'} -> {root_dst}")
    meta["local_ca"] = {"root_path_in_container": root_paths[0] if root_paths else None,
                        "exported_path": str(root_dst.relative_to(ROOT)) if root_ok else None,
                        "sha256": sha256_file(root_dst) if root_ok else None}
    # CA root inspection with stdlib ssl decoder (PEM)
    try:
        from ssl import _ssl  # type: ignore

        decoded = _ssl._test_decode_cert(str(root_dst))
        meta["local_ca"]["subject"] = dict(x[0] for x in decoded.get("subject", ()))
        meta["local_ca"]["issuer"] = dict(x[0] for x in decoded.get("issuer", ()))
        meta["local_ca"]["not_after"] = decoded.get("notAfter")
        record("L15", "Exported root is a self-signed Caddy Local Authority test CA (should NOT be trusted publicly)",
               "Local Authority" in json.dumps(decoded.get("subject", ())), f"subject={meta['local_ca']['subject']}")
    except Exception as exc:  # noqa: BLE001
        record("L15", "Exported root inspected as PEM", False, f"{type(exc).__name__}: {exc}")
    untrusted_ok = False
    try:
        no_ca = requests.get("https://localhost/", timeout=12)
        meta["system_trust_probe"] = {"unexpectedly_succeeded": True, "status": no_ca.status_code}
    except requests.exceptions.SSLError as exc:
        untrusted_ok = True
        meta["system_trust_probe"] = {"unexpectedly_succeeded": False, "error": str(exc)[:240]}
    except Exception as exc:  # noqa: BLE001
        meta["system_trust_probe"] = {"unexpectedly_succeeded": False, "error": f"{type(exc).__name__}: {exc}"[:240]}
    record("L16", "HTTPS with system trust store (no local CA) is REJECTED — no -k / verify=False in positive checks",
           untrusted_ok, json.dumps(meta.get("system_trust_probe", {})))
    if not root_ok:
        (ART / "local-validation.json").write_text(json.dumps({"meta": meta, "checks": RESULTS, "ok": False}, indent=2), encoding="utf-8")
        return 1

    # ---------------- 4. full verification through the local-CA edge ----------
    log("\n--- 4. verify_https.py --mode local (full HTTPS edge verification) ---")
    admin_pw = "PrhHttps!" + uuid.uuid4().hex[:20]
    verify_cmd = [sys.executable, str(HERE / "verify_https.py"), "--mode", "local",
                  "--base-url", "https://localhost", "--http-url", "http://localhost",
                  "--ca-file", str(root_dst), "--admin-email", "prh-https-admin@opensmith.test",
                  "--admin-password", admin_pw, "--expect-version", "0.1.1",
                  "--expect-issuer", "Caddy Local Authority", "--min-validity-days", "0",
                  "--artifacts-dir", str(ART)]
    vr = run(verify_cmd, log_name="05-verify-https-local-console.log", timeout=900)
    meta["nested_verify"] = {"rc": vr["rc"], "artifact": str((ART / "verify-https-local.json").relative_to(ROOT)),
                             "console_log": "artifacts/public-release-hardening/https/local/logs/05-verify-https-local-console.log"}
    record("L17", "verify_https.py --mode local (all required checks PASS)", vr["rc"] == 0,
           f"rc={vr['rc']} see 05-verify-https-local-console.log")
    if (ART / "verify-https-local.json").is_file():
        vj = json.loads((ART / "verify-https-local.json").read_text(encoding="utf-8"))
        vs = vj.get("summary", {})
        meta["nested_verify"]["summary"] = vs
        record("L18", f"Local verification summary: {vs.get('passed')} PASS / {vs.get('failed')} FAIL / {vs.get('not_run')} NOT_RUN",
               bool(vs.get("ok")), json.dumps(vs))

    # ---------------- 5. header echo probe ------------------------------------
    log("\n--- 5. header-echo probe: X-Real-IP overwrite, X-Forwarded-Proto/Host/Port ---")
    echo_ok = False
    try:
        eu = compose("up", "-d", "--no-build", "tls-echo", log_name="06-echo-up.log", timeout=120)
        rec = compose("up", "-d", "--no-build", "--force-recreate", "caddy",
                      env_extra={"OPENSMITH_HTTPS_TEST_API_UPSTREAM": "tls-echo:9000"}, log_name="06-caddy-echo-recreate.log", timeout=180)
        probe = None
        deadline = time.time() + 90
        spoof = {"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "http",
                 "X-Forwarded-Host": "evil.example", "X-Forwarded-Port": "1234"}
        while time.time() < deadline:
            try:
                r = requests.get("https://localhost/api/v1/echo-probe", verify=str(root_dst), timeout=8, headers=spoof)
                if r.status_code == 200 and "x-forwarded-proto=" in r.text:
                    probe = r
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
        vals = {}
        if probe is not None:
            (LOGS / "06-echo-probe.txt").write_text(probe.text, encoding="utf-8")
            for line in probe.text.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = v.strip()
        meta["echo_probe"] = {"command_rc": {"echo_up": eu["rc"], "caddy_recreate": rec["rc"]},
                              "client_spoofed": spoof, "upstream_received": vals}
        # NOTE: on Docker Desktop the edge sees the Docker NAT gateway as the peer
        # (192.168.x.1), not the host client; on native Linux Docker the real client
        # IP is normally preserved. The security property proven here is that the
        # client-supplied X-Real-IP / X-Forwarded-* values are OVERWRITTEN by the
        # edge with the peer it actually observed (no spoofing).
        real_ip = vals.get("x-real-ip", "")
        xff = vals.get("x-forwarded-for", "")
        echo_ok = bool(probe is not None
                       and vals.get("x-forwarded-proto") == "https"
                       and real_ip
                       and real_ip != spoof["X-Real-IP"]
                       and vals.get("x-forwarded-host") == "localhost"
                       and vals.get("x-forwarded-port") == "443"
                       and vals.get("host") == "localhost")
        # XFF: Caddy ignores the untrusted incoming X-Forwarded-For and writes the
        # observed peer instead; the spoofed 203.0.113.9 must not appear.
        meta["echo_probe"]["xff_spoof_not_trusted"] = (spoof["X-Forwarded-For"] not in xff) and bool(real_ip) and (real_ip in xff)
        meta["echo_probe"]["note"] = ("Docker Desktop NAT: edge peer is the Docker gateway (192.168.x.1); native Linux Docker normally preserves the real client IP. "
                                      "Spoofed X-Real-IP/XFF/X-Forwarded-Proto/Host/Port are overwritten.")
        record("L19", "Echo probe: X-Forwarded-Proto=https, X-Real-IP overwritten with observed edge peer (spoof ignored), Host/X-Forwarded-Host/Port correct",
               echo_ok, json.dumps(vals))
        record("L20", "Echo probe: client-spoofed X-Forwarded-For is ignored (edge writes observed peer; 203.0.113.9 absent)",
               bool(meta["echo_probe"]["xff_spoof_not_trusted"]), f"x-forwarded-for={xff!r} real_ip={real_ip!r}")
    except Exception as exc:  # noqa: BLE001
        record("L19", "Echo probe: trusted proxy headers", False, f"{type(exc).__name__}: {exc}")
        record("L20", "Echo probe: spoofed X-Forwarded-For handling", False, f"{type(exc).__name__}: {exc}")
    finally:
        # restore real API upstream + remove echo upstream
        restore = compose("up", "-d", "--no-build", "--force-recreate", "caddy",
                          env_extra={"OPENSMITH_HTTPS_TEST_API_UPSTREAM": "api:8000"}, log_name="06-caddy-restore.log", timeout=180)
        compose("rm", "-sf", "tls-echo", log_name="06-echo-rm.log", timeout=90)
        restored = False
        deadline = time.time() + 90
        while time.time() < deadline:
            try:
                r = requests.get("https://localhost/api/v1/health", verify=str(root_dst), timeout=6)
                if r.status_code == 200:
                    restored = True
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(2)
        record("L21", "Caddy restored to real API upstream after echo probe", restored and restore["rc"] == 0,
               f"restore_rc={restore['rc']} restored={restored}")

    # ---------------- 6. runtime fail-closed probes ----------------------------
    log("\n--- 6. runtime fail-closed probes ---")
    plain_to_tls = None
    try:
        pr = requests.get("http://localhost:443/", timeout=10, allow_redirects=False)
        plain_to_tls = {"status": pr.status_code, "body": pr.text[:120]}
    except Exception as exc:  # noqa: BLE001
        plain_to_tls = {"error": f"{type(exc).__name__}: {exc}"[:160]}
    meta["plain_http_to_tls_port"] = plain_to_tls
    record("L22", "Plain HTTP sent to TLS port 443 is rejected (no plaintext on the TLS listener)",
           bool(plain_to_tls.get("status", 0) >= 400), json.dumps(plain_to_tls))
    tls_to_http = ssl_probe("localhost", 80, ca_file=None)
    meta["tls_to_http_port"] = tls_to_http
    record("L23", "TLS handshake against the HTTP redirect port 80 fails", tls_to_http.get("handshake_succeeded") is False,
           json.dumps(tls_to_http))
    # wrong certificate / untrusted CA for the TLS listener
    wrong = ssl_probe("localhost", 443, verify=True)
    meta["untrusted_tls"] = wrong
    record("L24", "TLS listener rejects system-trust verification without the local CA root (positive checks use --ca-file)",
           wrong.get("handshake_succeeded") is False and "CERTIFICATE_VERIFY_FAILED" in wrong.get("error", ""),
           json.dumps(wrong))
    # HTTP redirect still works while the untrusted HTTPS is up
    try:
        rr = requests.get("http://localhost/", allow_redirects=False, timeout=10)
        record("L25", "HTTP :80 redirects to HTTPS :443 (auto redirect, no HSTS on redirect)",
               rr.status_code in (301, 308) and rr.headers.get("Location", "").startswith("https://localhost/") and not rr.raw.headers.getlist("Strict-Transport-Security"),
               f"status={rr.status_code} location={rr.headers.get('Location')!r}")
    except Exception as exc:  # noqa: BLE001
        record("L25", "HTTP :80 redirects to HTTPS :443", False, f"{type(exc).__name__}: {exc}")
    # Edge request-body cap (5 MiB): a request declaring 6 MiB Content-Length must be
    # rejected with 413 before proxying. We send headers only and read the response
    # (a client that blasts the full body can observe a connection reset because the
    # edge closes after answering 413; documented in the README).
    try:
        ctx = ssl.create_default_context(cafile=str(root_dst))
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        with socket.create_connection(("localhost", 443), timeout=15) as raw_sock:
            with ctx.wrap_socket(raw_sock, server_hostname="localhost") as ss:
                ss.sendall(b"POST /api/v1/runs/batch HTTP/1.1\r\nHost: localhost\r\n"
                           b"Content-Type: application/json\r\nContent-Length: 6291456\r\n"
                           b"Connection: close\r\n\r\n")
                ss.settimeout(10)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = ss.recv(4096)
                    if not chunk:
                        break
                    data += chunk
        status_line = data.split(b"\r\n", 1)[0].decode("latin1")
        try:
            code = int(status_line.split()[1])
        except Exception:  # noqa: BLE001
            code = 0
        meta["body_cap_probe"] = {"declared_content_length": 6 * 1024 * 1024, "status_line": status_line,
                                  "status": code, "response_headers": data.decode("latin1", "replace").split("\r\n\r\n")[0][:300]}
        record("L29", "Edge body cap: request declaring 6 MiB is rejected with 413 before proxying (5 MiB cap)",
               code == 413, f"status_line={status_line!r}")
    except Exception as exc:  # noqa: BLE001
        record("L29", "Edge body cap: request declaring 6 MiB is rejected with 413 before proxying (5 MiB cap)", False,
               f"{type(exc).__name__}: {exc}")

    # ---------------- 7. teardown + main stack observation ---------------------
    meta["step"] = "teardown"
    if not args.keep and not args.skip_cleanup:
        log("\n--- 7. teardown (isolated project only) ---")
        down = compose("down", "-v", "--remove-orphans", log_name="07-compose-down.log", timeout=240)
        record("L26", "Isolated project torn down (down -v --remove-orphans)", down["rc"] == 0, (down["err"] or "ok")[-300:])
        vol = run(["docker", "volume", "ls", "-q"], timeout=40)
        leftovers = [v for v in vol["out"].splitlines() if "prh_https" in v or "prh-https" in v]
        record("L27", "No isolated volumes left behind", not leftovers, f"leftovers={leftovers}")
    else:
        log("\n--- 7. teardown skipped (--keep/--skip-cleanup) ---")
    meta["main_stack_after"] = main_stack()
    same = all(meta["main_stack_before"].get(k, {}).get("status") == meta["main_stack_after"].get(k, {}).get("status")
               for k in ("web", "api"))
    record("L28", "Main stack (18080/18000) observed before/after with unchanged status", same,
           f"before={meta['main_stack_before']} after={meta['main_stack_after']}", required=False)

    # ---------------- 8. summary + sha256 -------------------------------------
    meta["finished_at"] = now()
    required = [r for r in RESULTS if r.get("required", True)]
    ok = all(r["status"] == "PASS" for r in required)
    pass_n = sum(1 for r in RESULTS if r["status"] == "PASS")
    fail_n = sum(1 for r in RESULTS if r["status"] == "FAIL")
    notrun_n = sum(1 for r in RESULTS if r["status"] == "NOT_RUN")
    files = {}
    for p in sorted(ART.rglob("*")):
        # run-console.log is still being tee'd by the caller while this runs; the
        # post-run SHA256SUMS.txt manifest is authoritative for it.
        if p.is_file() and p.name not in ("local-validation.json", "run-console.log", "SHA256SUMS.txt"):
            files[str(p.relative_to(ROOT)).replace("\\", "/")] = {"bytes": p.stat().st_size, "sha256": sha256_file(p)}
    meta["artifacts"] = files
    meta["source_sha256"] = {rel: sha256_file(ROOT / rel) for rel in
                             ("docker-compose.yml", "deploy/postgres/Dockerfile", "deploy/https/Caddyfile",
                              "deploy/https/docker-compose.https.yml", "deploy/https/preflight.py", "deploy/https/ops.sh",
                              "tests/public-release/https/verify_https.py",
                              "tests/public-release/https/run_local_validation.py",
                              "tests/public-release/https/docker-compose.local.yml",
                              "tests/public-release/https/sdk_ts_check.mjs",
                              "tests/v011/tls/echo.conf")}
    result = {"schema": "opensmith-https-local-validation/1.0", "local_test_only": True,
              "ok": ok, "started_at": started, "finished_at": meta["finished_at"],
              "summary": {"passed": pass_n, "failed": fail_n, "not_run": notrun_n, "total": len(RESULTS),
                          "required_failed": [r["id"] for r in required if r["status"] != "PASS"]},
              "meta": meta, "checks": RESULTS}
    outp = ART / "local-validation.json"
    outp.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    log("-" * 80)
    log(f"RESULT: {'PASS' if ok else 'FAIL'} — {pass_n} passed / {fail_n} failed / {notrun_n} not_run (LOCAL TEST ONLY: Caddy internal CA on loopback; NOT real CA/domain validation)")
    log(f"Artifact: {outp}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
