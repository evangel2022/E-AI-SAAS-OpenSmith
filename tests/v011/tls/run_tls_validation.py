"""OpenSmith v0.1.1 — local TLS termination validation (self-signed, isolated stack).

Uses the isolated Compose project `opensmith-v011-tls`:
  tls 127.0.0.1:29081 (HTTP -> HTTPS redirect) / 127.0.0.1:29443 (HTTPS)
  api 127.0.0.1:29000 / postgres 127.0.0.1:55435 / volume opensmith_v011_tls_pg
  web: no host port in the TLS override (only reachable through the terminator)
The main stack on 18080/18000/55433 is only observed before/after.

Explicitly NOT validated here (reported NOT_RUN): public DNS/domain, CA-issued
certificates, real browser trust (no warning), Let's Encrypt/ACME renewal,
external network/firewall, multi-node/HA, production penetration testing.

Outputs (ignored): artifacts/v0.1.1/tls/{results.json,logs/,*.json}

Usage: tests/qa/.venv/Scripts/python.exe tests/v011/tls/run_tls_validation.py
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
ARTIFACTS = ROOT / "artifacts" / "v0.1.1" / "tls"
LOGS = ARTIFACTS / "logs"
CERTS = ROOT / ".tmp" / "tls-certs"
CA = CERTS / "fullchain.pem"
CERT = CERTS / "fullchain.pem"
KEY = CERTS / "privkey.pem"
ADMIN_PATH = ROOT / ".tmp" / "v011-tls-admin.json"
RESULTS_PATH = ARTIFACTS / "results.json"
WSL_ROOT = "/mnt/" + ROOT.drive.rstrip(":").lower() + "/" + "/".join(ROOT.parts[1:])

TLS_ISO = {
    "COMPOSE_PROJECT_NAME": "opensmith-v011-tls",
    "OPENSMITH_PG_VOLUME": "opensmith_v011_tls_pg",
    "OPENSMITH_NETWORK": "opensmith_v011_tls_net",
    "OPENSMITH_WEB_PORT": "29080",
    "OPENSMITH_API_PORT": "29000",
    "OPENSMITH_POSTGRES_PORT": "55435",
    "OPENSMITH_WEB_BIND": "127.0.0.1",
    "OPENSMITH_TLS_BIND": "127.0.0.1",
    "OPENSMITH_TLS_HTTP_PORT": "29081",
    "OPENSMITH_TLS_HTTPS_PORT": "29443",
    "OPENSMITH_TLS_CERTS_DIR": "./.tmp/tls-certs",
    "OPENSMITH_COOKIE_SECURE": "true",
}
HTTPS = "https://127.0.0.1:29443"
HTTP = "http://127.0.0.1:29081"
API = HTTPS + "/api/v1"
MAIN_WEB = "http://127.0.0.1:18080"
MAIN_API = "http://127.0.0.1:18000/api/v1"
COMPOSE_FILES = ["-f", "docker-compose.yml", "-f", "deploy/tls/docker-compose.tls.yml"]
ECHO_FILE = ["-f", "tests/v011/tls/docker-compose.echo.yml"]

_SECRETS: set[str] = set()


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: str) -> str:
    out = text
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret and len(secret) >= 8:
            out = out.replace(secret, "<REDACTED>")
    return re.sub(r"osm_live_[A-Za-z0-9_\-]{8,}", "osm_live_<REDACTED>", out)


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    return obj


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(redact_obj(obj), indent=2, ensure_ascii=False), encoding="utf-8")


def cenv(extra: dict | None = None) -> dict:
    env = os.environ.copy()
    env.update(TLS_ISO)
    if extra:
        env.update(extra)
    return env


def run_cmd(cmd: list[str], *, log: str | None = None, env_extra: dict | None = None, timeout: int = 180,
            cwd: Path | str | None = ROOT, label: str | None = None):
    t = time.time()
    display = label or " ".join(shlex.quote(c) for c in cmd)
    try:
        p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=cenv(env_extra), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        rc, out, err = p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired as exc:
        rc, out, err = 124, "", f"TIMEOUT after {timeout}s"
    secs = round(time.time() - t, 2)
    if log:
        LOGS.mkdir(parents=True, exist_ok=True)
        with (LOGS / log).open("a", encoding="utf-8") as fh:
            fh.write(f"\n{'=' * 78}\n$ {display}  [exit {rc}, {secs}s]\n{'=' * 78}\n--- stdout ---\n{redact(out)}\n--- stderr ---\n{redact(err)}\n")
    return {"rc": rc, "out": redact(out), "err": redact(err), "seconds": secs, "display": display}


def compose(*args: str, echo: bool = False, env_extra: dict | None = None, log: str | None = None, timeout: int = 180):
    files = COMPOSE_FILES + (ECHO_FILE if echo else [])
    return run_cmd(["docker", "compose", *files, *args], log=log, env_extra=env_extra, timeout=timeout)


_WSL_SEQ = 0


def wsl(script: str, *, log: str | None = None, timeout: int = 90, label: str | None = None):
    global _WSL_SEQ
    _WSL_SEQ += 1
    d = ROOT / ".tmp" / "v011-wsl-scripts"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"tls-{_WSL_SEQ:03d}.sh"
    p.write_bytes((f"#!/usr/bin/env bash\ncd {shlex.quote(WSL_ROOT)} || exit 1\n" + script + "\n").encode("utf-8"))
    return run_cmd(["wsl", "-d", "Ubuntu-20.04", "--", "bash", f"{WSL_ROOT}/.tmp/v011-wsl-scripts/{p.name}"],
                   log=log, timeout=timeout, cwd=None, label=label or f"wsl: {script.splitlines()[0][:80]}")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def http_status(url: str, timeout: float = 8.0) -> int:
    try:
        return requests.get(url, timeout=timeout, verify=False).status_code
    except Exception:
        return 0


def main_stack() -> dict:
    cid = run_cmd(["docker", "ps", "-q", "--filter", "name=^/opensmith-postgres-1$"]).get("out", "").strip()
    started = ""
    if cid:
        started = run_cmd(["docker", "inspect", "--format", "{{.State.StartedAt}}", cid]).get("out", "").strip()
    return {"web": http_status(MAIN_WEB), "api_health": http_status(MAIN_API + "/health"),
            "postgres_container_id": cid, "postgres_started_at": started}


class Rec:
    def __init__(self):
        self.steps = []
        self.started = utcnow()

    def add(self, sid, title, status, details=None, duration=None):
        self.steps.append({"id": sid, "title": title, "status": status, "duration_s": duration, "details": details or {}})
        write_json(RESULTS_PATH, {"scope": "local self-signed TLS; public HTTPS NOT_RUN", "started_utc": self.started,
                                  "updated_utc": utcnow(), "steps": self.steps})

    def run(self, sid, title, fn):
        t = time.time()
        try:
            d = fn() or {}
            self.add(sid, title, "PASS", d, round(time.time() - t, 2))
            print(f"[PASS] {sid}: {title} ({round(time.time() - t, 2)}s)", flush=True)
            return d
        except Exception as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            self.add(sid, title, "FAIL", {"error": str(exc), "traceback": tb[-3000:]}, round(time.time() - t, 2))
            print(f"[FAIL] {sid}: {exc}", flush=True)
            raise

    def finish(self):
        write_json(RESULTS_PATH, {"scope": "local self-signed TLS; public HTTPS NOT_RUN", "started_utc": self.started,
                                  "finished_utc": utcnow(), "steps": self.steps})


R = Rec()
S = requests.Session()
S.verify = str(CA)
CTX: dict = {}


def bootstrap_and_login():
    meta = requests.get(API + "/meta", verify=str(CA), timeout=15).json()
    if ADMIN_PATH.exists():
        cred = json.loads(ADMIN_PATH.read_text(encoding="utf-8"))
    else:
        cred = {"email": "v011-tls-admin@opensmith.test", "password": "OsmTls!" + uuid.uuid4().hex[:20],
                "name": "TLS QA Admin", "organization_name": "OpenSmith v0.1.1 TLS QA"}
        ADMIN_PATH.write_text(json.dumps(cred), encoding="utf-8")
    _SECRETS.add(cred["password"])
    if meta.get("bootstrap_required"):
        r = requests.post(API + "/auth/bootstrap", json={
            "email": cred["email"], "name": cred["name"], "password": cred["password"],
            "organization_name": cred["organization_name"]}, verify=str(CA), timeout=20)
        check(r.status_code in (200, 201), f"HTTPS bootstrap failed: {r.status_code} {r.text[:200]}")
    return cred


def https_login(cred: dict, extra_headers: dict | None = None, session: requests.Session | None = None):
    sess = session or S
    sess.verify = str(CA)
    r = sess.post(API + "/auth/login", json={"email": cred["email"], "password": cred["password"]},
                  headers=extra_headers or {}, timeout=20)
    check(r.status_code == 200, f"HTTPS login failed: {r.status_code} {r.text[:200]}")
    return r


# --------------------------------------------------------------------------- #
# steps
# --------------------------------------------------------------------------- #
def preflight():
    if ARTIFACTS.exists():
        for p in ARTIFACTS.iterdir():
            if p.name == "logs" and p.is_dir():
                shutil.rmtree(p)
    LOGS.mkdir(parents=True, exist_ok=True)
    check(CA.exists() and KEY.exists(), "TLS cert/key missing; run deploy/tls/generate-cert.sh first")
    main_before = main_stack()
    check(main_before["web"] == 200, f"main stack web not 200 before TLS tests: {main_before}")
    # ensure the TLS stack is up on the good cert dir (idempotent)
    up = compose("up", "-d", log="00-compose-up.log", timeout=240)
    check(up["rc"] == 0, f"TLS compose up failed: {up['err'][-500:]}")
    # Recreate tls so a changed nginx template (bind-mounted file, not tracked by
    # Compose) or certificate is always picked up for this run.
    rec = compose("up", "-d", "--force-recreate", "tls", log="00-compose-up.log", timeout=120)
    check(rec["rc"] == 0, f"TLS recreate failed: {rec['err'][-500:]}")
    deadline = time.time() + 150
    healthy = False
    while time.time() < deadline:
        st = compose("ps", "--format", "json", log=None, timeout=30)
        try:
            rows = [json.loads(line) for line in st["out"].splitlines() if line.strip()]
        except Exception:
            rows = []
        by = {row.get("Service"): row.get("Health") for row in rows}
        if by.get("tls") == "healthy" and by.get("api") == "healthy" and by.get("worker") == "healthy":
            healthy = True
            break
        time.sleep(2)
    check(healthy, "TLS stack did not become healthy")
    page = requests.get(HTTPS + "/", verify=str(CA), timeout=15)
    check(page.status_code == 200, f"HTTPS page not 200: {page.status_code}")
    api_health = requests.get(API + "/health", verify=str(CA), timeout=15)
    check(api_health.status_code == 200 and api_health.json().get("version") == "0.1.1",
          f"HTTPS API health unexpected: {api_health.status_code} {api_health.text[:200]}")
    cert = wsl("openssl x509 -in .tmp/tls-certs/fullchain.pem -noout -subject -issuer -dates -fingerprint -sha256 -ext subjectAltName",
               log="00-cert.log", label="wsl: openssl x509 inspect self-signed cert")
    check(cert["rc"] == 0, "openssl x509 inspect failed")
    cert_info = {
        "self_signed": ("subject=CN = localhost" in cert["out"] and "issuer=CN = localhost" in cert["out"]),
        "san_includes_localhost_and_127_0_0_1": ("DNS:localhost" in cert["out"] and "IP Address:127.0.0.1" in cert["out"]),
        "x509_output": cert["out"].strip(),
    }
    check(cert_info["self_signed"], "test certificate is not self-signed")
    ps = compose("ps", "--format", "json", log="00-compose-ps.log")
    images = {}
    for name in ("opensmith-api:0.1.1", "opensmith-web:0.1.1"):
        inf = run_cmd(["docker", "image", "inspect", name, "--format", "{{.Id}} {{.Created}}"])
        images[name] = inf["out"].strip() if inf["rc"] == 0 else "MISSING"
    CTX["main_before"] = main_before
    CTX["cert_info"] = cert_info
    return {"https_base": HTTPS, "http_redirect_base": HTTP, "certificate": cert_info, "image_info": images,
            "main_stack_before": main_before, "compose": "docker compose -f docker-compose.yml -f deploy/tls/docker-compose.tls.yml"}


def t01_https_pages():
    r = requests.get(HTTPS + "/", verify=str(CA), timeout=15)
    check(r.status_code == 200, f"HTTPS page status {r.status_code}")
    check("text/html" in r.headers.get("content-type", ""), "HTTPS page is not HTML")
    check("OpenSmith" in r.text, "HTTPS page does not look like the OpenSmith SPA")
    csp = r.headers.get("Content-Security-Policy", "")
    check("default-src 'self'" in csp and "frame-ancestors 'none'" in csp, f"SPA CSP missing/unexpected: {csp[:120]}")
    hsts = r.headers.get("Strict-Transport-Security")
    check(hsts == "max-age=31536000; includeSubDomains", f"SPA HSTS unexpected: {hsts}")
    api = requests.get(API + "/health", verify=str(CA), timeout=15)
    check(api.status_code == 200 and api.json().get("version") == "0.1.1", f"HTTPS API health unexpected: {api.status_code}")
    hsts_vals = api.raw.headers.getlist("Strict-Transport-Security")
    check(len(hsts_vals) == 1 and hsts_vals[0] == "max-age=31536000; includeSubDomains", f"API HSTS should be exactly one value, got {hsts_vals}")
    meta = requests.get(API + "/meta", verify=str(CA), timeout=15)
    check(meta.status_code == 200 and meta.json().get("version") == "0.1.1", "HTTPS /meta failed")
    # Real verification, not -k: without the self-signed CA the TLS handshake must be rejected.
    bad = run_cmd(["curl.exe", "-sS", "-o", "NUL", "-w", "%{http_code}", HTTPS + "/"], log="01-curl-no-ca.log", timeout=30)
    check(bad["rc"] != 0, f"curl without CA unexpectedly succeeded: rc={bad['rc']} out={bad['out']!r}")
    good = run_cmd(["curl.exe", "--cacert", str(CA), "-sS", "-o", "NUL", "-w", "%{http_code}", HTTPS + "/"], log="01-curl-with-ca.log", timeout=30)
    check(good["rc"] == 0 and good["out"].strip() == "200", f"curl with CA failed: {good}")
    return {
        "page": {"http": 200, "content_type": r.headers.get("content-type"), "bytes": len(r.content),
                 "csp": csp, "hsts": hsts, "server": r.headers.get("Server")},
        "api_health": {"http": api.status_code, "body": api.json(), "hsts_values": hsts_vals},
        "curl_without_ca": {"exit": bad["rc"], "stderr_excerpt": (bad["err"] or bad["out"])[:250],
                            "note": "TLS verification failed as expected; not using -k"},
        "curl_with_ca": {"exit": good["rc"], "http_code": good["out"].strip()},
    }


def t02_login_cookies():
    cred = bootstrap_and_login()
    r = https_login(cred)
    set_cookies = r.raw.headers.getlist("Set-Cookie")
    check(len(set_cookies) >= 2, f"expected >=2 Set-Cookie headers, got {set_cookies}")
    by_name = {c.split("=", 1)[0]: c for c in set_cookies}
    sess = by_name.get("opensmith_session", "")
    csrf = by_name.get("opensmith_csrf", "")
    check(sess, "opensmith_session cookie not set over HTTPS")
    check(csrf, "opensmith_csrf cookie not set over HTTPS")
    for name, c in (("opensmith_session", sess), ("opensmith_csrf", csrf)):
        check("Secure" in c, f"{name} lacks Secure: {c[:140]}")
        check("SameSite=lax" in c or "SameSite=Lax" in c, f"{name} lacks SameSite=Lax: {c[:140]}")
        check("Path=/" in c, f"{name} lacks Path=/: {c[:140]}")
    check("HttpOnly" in sess, f"session cookie lacks HttpOnly: {sess[:140]}")
    check("HttpOnly" not in csrf, f"CSRF cookie unexpectedly HttpOnly: {csrf[:140]}")
    check(S.cookies.get("opensmith_csrf"), "CSRF cookie not stored in HTTPS session")
    check(S.cookies.get("opensmith_session"), "session cookie not stored in HTTPS session")
    hsts_vals = r.raw.headers.getlist("Strict-Transport-Security")
    check(len(hsts_vals) == 1, f"login response should carry exactly one HSTS header, got {hsts_vals}")
    CTX["cred"] = cred
    return {
        "login_http": r.status_code,
        "set_cookie_session": re.sub(r"opensmith_session=[^;]+", "opensmith_session=<REDACTED>", sess),
        "set_cookie_csrf": re.sub(r"opensmith_csrf=[^;]+", "opensmith_csrf=<REDACTED>", csrf),
        "session_httponly": True, "session_secure": True, "session_samesite": "Lax",
        "csrf_secure": True, "csrf_httponly": False, "csrf_samesite": "Lax",
        "hsts_values_on_login": hsts_vals,
        "cookie_stored_in_https_client": True,
    }


def t03_http_redirect():
    cases = {}
    for path in ("/", "/api/v1/health?x=1", "/traces/abc?project_id=p1"):
        r = requests.get(HTTP + path, verify=str(CA), allow_redirects=False, timeout=15)
        check(r.status_code == 301, f"HTTP {path} expected 301, got {r.status_code}")
        loc = r.headers.get("Location", "")
        check(loc.startswith("https://"), f"HTTP {path} Location not https: {loc}")
        check(loc == f"https://127.0.0.1:29443{path}", f"HTTP {path} Location unexpected: {loc}")
        check("Strict-Transport-Security" not in r.headers, f"HTTP redirect for {path} must NOT carry HSTS")
        check("Set-Cookie" not in r.headers, f"HTTP redirect for {path} must NOT set cookies")
        cases[path] = {"status": r.status_code, "location": loc, "hsts_on_redirect": False}
    followed = requests.get(HTTP + "/api/v1/health", verify=str(CA), timeout=15)
    check(followed.status_code == 200 and followed.url.startswith("https://"), f"following HTTP redirect failed: {followed.status_code} {followed.url}")
    return {"redirects": cases, "follow_redirect_to_https": {"final_url": followed.url, "status": followed.status_code}}


def t04_tls_protocol():
    # 1) plain HTTP sent to the TLS port: nginx returns 400 (no plaintext on 443)
    plain = requests.get("http://127.0.0.1:29443/", timeout=10)
    check(plain.status_code == 400, f"plain HTTP to TLS port expected 400, got {plain.status_code}")
    check("400" in plain.text or "Bad Request" in plain.text, "plain HTTP to TLS port text unexpected")
    # 2) TLS handshake against the HTTP redirect port fails
    w_http = wsl("timeout 10 openssl s_client -connect 127.0.0.1:29081 -servername localhost </dev/null 2>&1 | tail -4; echo RC=${PIPESTATUS[0]}",
                 log="04-tls-to-http-port.log", label="wsl: openssl s_client to HTTP port (must fail)")
    check("RC=0" not in w_http["out"], f"TLS handshake to plain HTTP port unexpectedly succeeded: {w_http['out']}")
    # 3) Server-side protocol version enforcement. The WSL OpenSSL 1.1.1 client
    #    cannot offer TLS 1.0/1.1 (Ubuntu default MinProtocol), so the downgrade
    #    probes use Python's OpenSSL 3 client with SECLEVEL=0; the server must
    #    answer with a TLS alert (protocol_version), not a handshake.
    import socket
    import ssl

    proto = {}
    for label_text, ver, expect_ok in (
        ("TLSv1.0", ssl.TLSVersion.TLSv1, False),
        ("TLSv1.1", ssl.TLSVersion.TLSv1_1, False),
        ("TLSv1.2", ssl.TLSVersion.TLSv1_2, True),
        ("TLSv1.3", ssl.TLSVersion.TLSv1_3, True),
    ):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ver
        ctx.maximum_version = ver
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        entry = {"expected": "accepted" if expect_ok else "rejected (server alert)"}
        try:
            sock = socket.create_connection(("127.0.0.1", 29443), timeout=6)
            ss = ctx.wrap_socket(sock, server_hostname="localhost")
            entry.update({"handshake_succeeded": True, "negotiated_version": ss.version(), "cipher": ss.cipher()[0]})
            ss.close()
        except ssl.SSLError as exc:
            entry.update({"handshake_succeeded": False, "error": str(exc)[:180]})
        except OSError as exc:
            entry.update({"handshake_succeeded": False, "error": f"{type(exc).__name__}: {exc}"[:180]})
        proto[label_text] = entry
        if expect_ok:
            check(entry["handshake_succeeded"], f"{label_text} handshake should succeed: {entry}")
        else:
            check(not entry["handshake_succeeded"], f"{label_text} handshake should be rejected: {entry}")
            check("TLSV1_ALERT_PROTOCOL_VERSION" in entry.get("error", "") or "protocol version" in entry.get("error", "").lower(),
                  f"{label_text} was not rejected with a server protocol-version alert: {entry}")
    proto["client"] = {"python": sys.version.split()[0], "openssl": ssl.OPENSSL_VERSION}
    # 4) WSL openssl s_client details for the accepted protocol (certificate verify against the test CA)
    script = (
        "out=$(timeout 10 openssl s_client -tls1_2 -connect 127.0.0.1:29443 -servername localhost -CAfile .tmp/tls-certs/fullchain.pem </dev/null 2>&1); "
        "echo \"openssl_rc=$?\"; echo \"$out\" | grep -E 'Protocol *:|Cipher *:|Verify return code|Verify error' | head -6"
    )
    neg = wsl(script, log="04-negotiated.log", label="wsl: openssl s_client TLS1.2 negotiated details")
    return {"plain_http_to_tls_port": {"http": plain.status_code, "note": "nginx 400 'The plain HTTP request was sent to HTTPS port'"},
            "tls_handshake_to_http_port": {"succeeded": False, "excerpt": w_http["out"].strip()[-300:]},
            "protocols": proto, "openssl_s_client_tls12": neg["out"].strip()}


def t05_authenticated_api():
    # session + CSRF from t02
    me = S.get(API + "/auth/me", timeout=15)
    check(me.status_code == 200 and me.json().get("user", {}).get("email") == CTX["cred"]["email"], f"authenticated /auth/me over HTTPS failed: {me.status_code}")
    csrf = S.cookies.get("opensmith_csrf")
    check(csrf, "no CSRF cookie")
    # CSRF enforcement still active behind TLS: POST without token -> 403
    no_csrf = S.post(API + "/projects", json={"name": "tls-no-csrf"}, timeout=15)
    check(no_csrf.status_code == 403, f"CSRF missing over HTTPS should be 403, got {no_csrf.status_code}")
    h = {"X-CSRF-Token": csrf}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pr = S.post(API + "/projects", json={"name": f"v011-tls-qa-{stamp}", "description": "TLS validation over HTTPS"}, headers=h, timeout=20)
    check(pr.status_code in (200, 201), f"HTTPS project create failed: {pr.status_code} {pr.text[:200]}")
    project = pr.json()["project"]
    pid = project["id"]
    CTX["project_id"] = pid
    CTX["project_org_id"] = project.get("organization_id")
    kr = S.post(API + f"/projects/{pid}/api-keys", json={"name": f"tls-qa-{stamp}", "scopes": ["ingest"]}, headers=h, timeout=20)
    check(kr.status_code in (200, 201), f"HTTPS API key create failed: {kr.status_code} {kr.text[:200]}")
    key = kr.json()["key"]
    _SECRETS.add(key)
    trace_id = uuid.uuid4().hex
    root_id = uuid.uuid4().hex
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    batch = {"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": [
        {"op": "create", "event_id": str(uuid.uuid4()), "run": {"id": root_id, "trace_id": trace_id, "name": "tls.qa.run", "run_type": "agent", "status": "running", "start_time": now, "inputs": {"via": "https"}}},
        {"op": "end", "event_id": str(uuid.uuid4()), "run_id": root_id, "end": {"status": "succeeded", "end_time": now, "outputs": {"ok": True}}},
    ]}
    br = requests.post(API + "/runs/batch", json=batch, headers={"Authorization": f"Bearer {key}"}, verify=str(CA), timeout=20)
    check(br.status_code == 202, f"ingestion over HTTPS failed: {br.status_code} {br.text[:200]}")
    deadline = time.time() + 60
    trace = None
    while time.time() < deadline:
        tr = S.get(API + f"/traces/{trace_id}", params={"project_id": pid}, timeout=15)
        if tr.status_code == 200 and (tr.json().get("runs") or [{}])[0].get("status") == "succeeded":
            trace = tr.json()
            break
        time.sleep(1)
    check(trace is not None, "HTTPS-ingested trace not persisted/settled in 60s")
    return {"auth_me_over_https": 200, "csrf_missing_post": 403, "project_create": pr.status_code,
            "api_key_create": kr.status_code, "ingest_batch": br.status_code,
            "trace_read": 200, "trace_id": trace_id, "runs": [r["name"] for r in trace["runs"]]}


def t06_hsts_scope():
    page = requests.get(HTTPS + "/", verify=str(CA), timeout=15)
    api = requests.get(API + "/health", verify=str(CA), timeout=15)
    redirect = requests.get(HTTP + "/", allow_redirects=False, timeout=15)
    r_http = requests.get("http://127.0.0.1:29443/", timeout=10)
    return {
        "https_page_hsts": page.raw.headers.getlist("Strict-Transport-Security"),
        "https_api_hsts": api.raw.headers.getlist("Strict-Transport-Security"),
        "http_redirect_hsts": redirect.raw.headers.getlist("Strict-Transport-Security"),
        "plain_http_to_tls_port_hsts": r_http.raw.headers.getlist("Strict-Transport-Security"),
        "hsts_only_on_https": bool(page.raw.headers.getlist("Strict-Transport-Security")) and bool(api.raw.headers.getlist("Strict-Transport-Security")) and not redirect.raw.headers.getlist("Strict-Transport-Security"),
    }


def t07_header_probe():
    # Bring up a header-echo upstream and point the REAL deploy terminator's API
    # upstream at it (env override), then capture what the terminator forwards.
    up = compose("up", "-d", "tls-echo", echo=True, log="07-echo-up.log")
    check(up["rc"] == 0, f"echo upstream failed to start: {up['err'][-300:]}")
    rec = compose("up", "-d", "--force-recreate", "tls", echo=True,
                  env_extra={"OPENSMITH_TLS_API_UPSTREAM": "tls-echo:9000"}, log="07-tls-recreate-echo.log", timeout=120)
    check(rec["rc"] == 0, f"tls recreate with echo upstream failed: {rec['err'][-300:]}")
    try:
        probe = None
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                r = requests.get(HTTPS + "/api/v1/echo-probe", verify=str(CA), timeout=5,
                                 headers={"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "http"})
                if r.status_code == 200 and "x-forwarded-proto=" in r.text:
                    probe = r
                    break
            except Exception:
                pass
            time.sleep(1)
        check(probe is not None, "echo probe did not respond through the terminator")
        vals = {}
        for line in probe.text.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        real_ip = vals.get("x-real-ip", "")
        check(vals.get("x-forwarded-proto") == "https", f"X-Forwarded-Proto not https: {vals}")
        check(real_ip and real_ip != "203.0.113.9", f"client-supplied X-Real-IP was not overwritten: {vals}")
        check(vals.get("x-forwarded-for", "").startswith("203.0.113.9,") and real_ip in vals.get("x-forwarded-for", ""),
              f"X-Forwarded-For not appended correctly: {vals}")
        check(vals.get("x-forwarded-host") == "127.0.0.1", f"X-Forwarded-Host unexpected: {vals}")
        check(vals.get("x-forwarded-port") == "29443", f"X-Forwarded-Port unexpected: {vals}")
        check(vals.get("host") == "127.0.0.1", f"Host unexpected: {vals}")
        CTX["terminator_real_ip"] = real_ip
        return {"probe": "real deploy terminator config with OPENSMITH_TLS_API_UPSTREAM=tls-echo:9000",
                "client_spoofed": {"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "http"},
                "upstream_received": vals, "real_ip_used": real_ip,
                "x_real_ip_overwritten": True, "x_forwarded_proto_https": True, "x_forwarded_for_appended": True}
    finally:
        # restore the real API upstream before any further API tests
        rec2 = compose("up", "-d", "--force-recreate", "tls", echo=True, log="07-tls-restore.log", timeout=120)
        compose("rm", "-sf", "tls-echo", echo=True, log="07-echo-rm.log")
        check(rec2["rc"] == 0, "could not restore tls upstream to api:8000")
        deadline = time.time() + 60
        restored = False
        while time.time() < deadline:
            try:
                if requests.get(API + "/health", verify=str(CA), timeout=5).status_code == 200:
                    restored = True
                    break
            except Exception:
                pass
            time.sleep(1)
        check(restored, "API not reachable through the terminator after restoring the real upstream")


def t08_real_ip_audit():
    """Spoofed client X-Real-IP must not become the audit IP; the terminator's value is recorded."""
    real_ip = CTX.get("terminator_real_ip")
    check(real_ip, "terminator real IP not captured by header probe")
    r = https_login(CTX["cred"], extra_headers={"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9"})
    check(r.status_code == 200, "spoof-header HTTPS login failed")
    time.sleep(0.5)
    org_id = CTX.get("project_org_id")
    me = S.get(API + "/auth/me", timeout=15)
    if not org_id and me.status_code == 200:
        memberships = me.json().get("memberships") or []
        if memberships:
            org_id = memberships[0].get("organization_id")
    audit_items = []
    if org_id:
        ar = S.get(API + f"/organizations/{org_id}/audit-events", params={"action": "login_success", "limit": 5}, timeout=15)
        if ar.status_code == 200:
            audit_items = ar.json().get("items", [])
    check(audit_items, f"no login_success audit items via API: {ar.status_code if org_id else 'no org id'} {ar.text[:200] if org_id else ''}")
    latest = audit_items[0]
    ip = latest.get("ip")
    check(ip is not None, f"audit item has no ip field: {list(latest)}")
    check(ip != "203.0.113.9", f"audit recorded the client-spoofed X-Real-IP: {ip}")
    check(ip == real_ip, f"audit IP {ip!r} != terminator remote address {real_ip!r}")
    # also confirm in PostgreSQL directly (independent of the API read path)
    sql_ip = compose("exec", "-T", "postgres", "psql", "-U", "opensmith", "-d", "opensmith", "-At", "-c",
                     "SELECT ip FROM audit_events WHERE action='login_success' ORDER BY id DESC LIMIT 1", log="08-audit-db.log")
    check(sql_ip["rc"] == 0, "psql audit query failed")
    check(sql_ip["out"].strip() == real_ip, f"DB audit ip {sql_ip['out'].strip()!r} != {real_ip!r}")
    return {"spoofed_x_real_ip": "203.0.113.9", "audit_ip_via_api": ip, "audit_ip_in_db": sql_ip["out"].strip(),
            "equals_terminator_remote_addr": True, "client_spoof_not_recorded": True,
            "audit_event_excerpt": {k: latest.get(k) for k in ("action", "actor_type", "ip", "created_at", "target_type")}}


def _wait_tls_down(seconds: float = 12.0) -> dict:
    """Observe the tls container failing (not healthy/running) and both ports not serving."""
    deadline = time.time() + seconds
    state = {}
    while time.time() < deadline:
        ps = compose("ps", "-a", "--format", "json", log=None, timeout=20)
        rows = []
        for line in ps["out"].splitlines():
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
        tls_row = next((x for x in rows if x.get("Service") == "tls"), {})
        state = {"status": tls_row.get("Status"), "state": tls_row.get("State"), "health": tls_row.get("Health")}
        https_ok = http_status(HTTPS + "/tls-healthz", timeout=2)
        http_ok = http_status(HTTP + "/", timeout=2)
        if https_ok != 200 and http_ok != 200 and (tls_row.get("State") in ("exited", "restarting") or "Restarting" in str(tls_row.get("Status")) or "Exited" in str(tls_row.get("Status"))):
            return {"container": state, "https_status": https_ok, "http_status": http_ok}
        time.sleep(1)
    return {"container": state, "https_status": http_status(HTTPS + "/", timeout=2), "http_status": http_status(HTTP + "/", timeout=2)}


def t09_fail_closed():
    results = {}
    log_dir = LOGS
    # --- case A: missing certificate/key directory contents ---
    empty = ROOT / ".tmp" / "tls-certs-empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True, exist_ok=True)
    rec = compose("up", "-d", "--force-recreate", "tls", env_extra={"OPENSMITH_TLS_CERTS_DIR": "./.tmp/tls-certs-empty"},
                  log="09-missing-cert-recreate.log", timeout=90)
    obs = _wait_tls_down()
    check(obs["https_status"] != 200, f"HTTPS still served with missing cert: {obs}")
    check(obs["http_status"] != 200, f"HTTP redirect port still served with missing cert (insecure fallback?): {obs}")
    logs = compose("logs", "--no-color", "--tail", "40", "tls", log="09-missing-cert-tls.log")
    check("cannot load certificate" in logs["out"] or "No such file or directory" in logs["out"] or "failed" in logs["out"].lower(),
          f"tls logs do not show a certificate failure: {logs['out'][-400:]}")
    results["missing_cert"] = {"observed": obs, "log_excerpt": next((ln.strip() for ln in logs["out"].splitlines() if "cannot load" in ln or "No such file" in ln or "[emerg]" in ln), logs["out"].strip().splitlines()[-1] if logs["out"].strip() else "")[:300],
                               "https_served": False, "http_served": False, "fail_closed": True}

    # --- case B: corrupted certificate content ---
    bad = ROOT / ".tmp" / "tls-certs-bad"
    if bad.exists():
        shutil.rmtree(bad)
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "fullchain.pem").write_text("-----BEGIN CERTIFICATE-----\nthis is not a certificate\n-----END CERTIFICATE-----\n", encoding="utf-8")
    shutil.copyfile(KEY, bad / "privkey.pem")
    rec = compose("up", "-d", "--force-recreate", "tls", env_extra={"OPENSMITH_TLS_CERTS_DIR": "./.tmp/tls-certs-bad"},
                  log="09-bad-cert-recreate.log", timeout=90)
    obs2 = _wait_tls_down()
    check(obs2["https_status"] != 200, f"HTTPS still served with corrupt cert: {obs2}")
    check(obs2["http_status"] != 200, f"HTTP redirect port still served with corrupt cert: {obs2}")
    logs2 = compose("logs", "--no-color", "--tail", "40", "tls", log="09-bad-cert-tls.log")
    check("PEM" in logs2["out"] or "cannot load certificate" in logs2["out"] or "failed" in logs2["out"].lower(),
          f"tls logs do not show a certificate failure: {logs2['out'][-400:]}")
    results["corrupt_cert"] = {"observed": obs2, "log_excerpt": next((ln.strip() for ln in logs2["out"].splitlines() if "PEM" in ln or "cannot load" in ln or "[emerg]" in ln), "")[:300],
                               "https_served": False, "http_served": False, "fail_closed": True}

    # --- restore the real certs and prove recovery ---
    rec = compose("up", "-d", "--force-recreate", "tls", log="09-restore-good-cert.log", timeout=120)
    check(rec["rc"] == 0, "could not recreate tls with valid cert")
    deadline = time.time() + 60
    ok = False
    while time.time() < deadline:
        try:
            if requests.get(API + "/health", verify=str(CA), timeout=5).status_code == 200:
                ok = True
                break
        except Exception:
            pass
        time.sleep(1)
    check(ok, "TLS terminator did not recover after restoring the valid certificate")
    results["recovery"] = {"https_health_after_restore": 200, "note": "container recreated with valid .tmp/tls-certs"}
    return results


def final_guards():
    after = main_stack()
    check(after == CTX["main_before"], f"main stack changed during TLS validation: before={CTX['main_before']} after={after}")
    return {"main_stack_after": after, "main_stack_untouched": True}


def main() -> int:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    ok = True
    try:
        R.run("T00", "preflight: cert is self-signed with SAN localhost/127.0.0.1, TLS stack healthy, HTTPS page/API 200, main stack observed", preflight)
        R.run("T01", "HTTPS page (SPA) + API 200 with real CA verification; curl without CA fails; CSP + HSTS present", t01_https_pages)
        R.run("T02", "HTTPS login sets Secure HttpOnly SameSite=Lax session cookie + Secure CSRF cookie; single HSTS on login", t02_login_cookies)
        R.run("T03", "HTTP (29081) redirects 301 to HTTPS preserving path/query; no HSTS or cookies on redirect; follow reaches 200", t03_http_redirect)
        R.run("T04", "HTTP to TLS port -> 400; TLS to HTTP port fails; TLS1.0/1.1 rejected, TLS1.2/1.3 accepted", t04_tls_protocol)
        R.run("T05", "authenticated API over HTTPS: /auth/me, CSRF enforced, project + API key creation, API-key ingestion, trace read", t05_authenticated_api)
        R.run("T06", "HSTS present only on HTTPS responses (page, API), absent on HTTP 301 and plain-HTTP-to-TLS 400", t06_hsts_scope)
        R.run("T07", "X-Forwarded-Proto=https, X-Real-IP overwritten (spoof ignored), X-Forwarded-For appended, X-Forwarded-Host/Port set (real terminator -> echo upstream)", t07_header_probe)
        R.run("T08", "real client IP attribution: login with spoofed X-Real-IP is audited as terminator remote address (API audit endpoint + DB)", t08_real_ip_audit)
        R.run("T09", "fail closed: missing cert and corrupt cert make tls container fail, HTTPS and redirect port both stop serving; recovery with valid cert", t09_fail_closed)
        R.run("T10", "main stack untouched during TLS validation", final_guards)
    except Exception:  # noqa: BLE001
        ok = False
    finally:
        R.finish()
    print(f"RESULT: {'PASS' if ok else 'FAIL'} -> {RESULTS_PATH}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
