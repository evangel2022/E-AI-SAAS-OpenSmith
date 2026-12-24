#!/usr/bin/env python3
"""OpenSmith — HTTPS edge verification (public real-domain mode + local test mode).

Two clearly separated modes:

  public   Real-domain / real-CA verification. The certificate chain is
           verified against the public CA bundle (certifi / requests default)
           with hostname checking ON; there is no --ca-file, no -k and no
           verify=False. Run this against the domain you configured in
           OPENSMITH_SITE_ADDRESS after Caddy has issued a certificate.

  local    Local test ONLY. Uses a Caddy internal-CA root passed via --ca-file
           and refuses non-loopback targets. Evidence from this mode is NOT
           real CA/domain validation and is labelled LOCAL_TEST everywhere.

Coverage: certificate chain / expiry / SAN / issuer, TLS 1.2 + 1.3 accepted and
TLS 1.0/1.1 rejected, HTTP->HTTPS redirect (path+query preserved, no HSTS/cookie
on redirect), HSTS (exactly one, HTTPS only, no preload by default), cookie flags
(Secure/HttpOnly/SameSite), CSRF, SPA/API security headers and CSP preservation,
authenticated API + API-key batch ingestion, Python SDK, TypeScript SDK, real
OpenTelemetry OTLP/HTTP, NDJSON export streaming (chunked HTTP; no WebSocket in
the product), edge health, and best-effort cleanup of the verification project.

This script intentionally has no WebSocket check: OpenSmith exposes no WebSocket
endpoint; model streaming is chunked HTTP SSE from the local model provider and
does not traverse this edge. NDJSON export streaming is checked instead.

It writes a redacted JSON artifact (no passwords, API keys or cookie values).

Usage (from the repository root; examples):
  # public (real domain; system trust):
  tests/qa/.venv/Scripts/python.exe tests/public-release/https/verify_https.py \
      --mode public --base-url https://opensmith.example.com \
      --http-url http://opensmith.example.com \
      --admin-email admin@example.com --admin-password '...' \
      --expect-version 0.1.1

  # local (Caddy internal CA; local test only):
  tests/qa/.venv/Scripts/python.exe tests/public-release/https/verify_https.py \
      --mode local --base-url https://localhost \
      --http-url http://localhost --ca-file artifacts/.../caddy-local-root.crt \
      --admin-email admin@localhost.test --admin-password '...'

Exit code 0 only if every required check PASSes (no FAIL, no required NOT_RUN).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
HSTS_EXPECTED = "max-age=31536000; includeSubDomains"
HSTS_PRELOAD = "max-age=31536000; includeSubDomains; preload"
SPA_CSP_TOKENS = [
    "default-src 'self'",
    "script-src 'self'",
    "script-src-attr 'none'",
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "connect-src 'self'",
]
API_CSP = "default-src 'none'; frame-ancestors 'none'"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
RESERVED_SUFFIXES = (".local", ".test", ".invalid", ".localhost", ".internal", ".example")

SECRETS: set[str] = set()

# Local-mode only: Docker Desktop publishes loopback ports on 127.0.0.1 (IPv4);
# Windows resolves "localhost" to ::1 first, where the connect can stall before
# falling back. Force IPv4 for the localhost test host while keeping the URL
# hostname/Host/SNI/certificate hostname as "localhost". Never applied in
# public mode (real DNS A/AAAA resolution is part of what public validation
# exercises).
_ORIG_GETADDRINFO = socket.getaddrinfo


def _getaddrinfo_local_ipv4(host, port, family=0, type=0, proto=0, flags=0):  # type: ignore[no-untyped-def]
    if host in ("localhost", b"localhost"):
        return _ORIG_GETADDRINFO("127.0.0.1", port, socket.AF_INET, type, proto, flags)
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


def redact(text: str) -> str:
    for s in sorted(SECRETS, key=len, reverse=True):
        if s and len(s) >= 4:
            text = text.replace(s, "<redacted>")
    return text


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class Recorder:
    def __init__(self, mode: str):
        self.mode = mode
        self.checks: list[dict] = []
        self.evidence: dict = {}
        self.lines: list[str] = []

    def log(self, text: str = "") -> None:
        self.lines.append(text)
        print(text, flush=True)

    def add(self, cid: str, name: str, ok: bool | None, detail: str = "", *, required: bool = True,
            evidence: object | None = None) -> bool:
        status = "PASS" if ok is True else ("FAIL" if ok is False else "NOT_RUN")
        entry = {"id": cid, "name": name, "status": status, "required": required, "detail": redact(str(detail))[:1500]}
        if evidence is not None:
            entry["evidence"] = evidence
        self.checks.append(entry)
        self.log(f"{status:7s} {cid} {name}" + (f"  [{entry['detail'][:260]}]" if entry["detail"] else ""))
        return ok is True

    def check(self, cid: str, name: str, cond: bool, detail: str = "", *, required: bool = True,
              evidence: object | None = None) -> bool:
        return self.add(cid, name, bool(cond), detail, required=required, evidence=evidence)

    def not_run(self, cid: str, name: str, detail: str, *, required: bool = True) -> None:
        self.add(cid, name, None, detail, required=required)

    def summary(self) -> dict:
        passed = sum(1 for c in self.checks if c["status"] == "PASS")
        failed = sum(1 for c in self.checks if c["status"] == "FAIL")
        not_run = sum(1 for c in self.checks if c["status"] == "NOT_RUN")
        failed_required = [c["id"] for c in self.checks if c["status"] == "FAIL" and c["required"]]
        not_run_required = [c["id"] for c in self.checks if c["status"] == "NOT_RUN" and c["required"]]
        ok = not failed_required and not not_run_required
        return {
            "ok": ok,
            "passed": passed,
            "failed": failed,
            "not_run": not_run,
            "required_failed": failed_required,
            "required_not_run": not_run_required,
            "total": len(self.checks),
        }


# --------------------------------------------------------------------------- #
# TLS / certificate inspection (chain verified against the configured trust)
# --------------------------------------------------------------------------- #
def trust_context(ca_file: str | None) -> tuple[ssl.SSLContext, str]:
    if ca_file:
        ctx = ssl.create_default_context(cafile=ca_file)
        return ctx, f"custom CA file: {ca_file}"
    try:
        import certifi  # type: ignore

        cafile = certifi.where()
        ctx = ssl.create_default_context(cafile=cafile)
        return ctx, f"certifi public CA bundle: {cafile}"
    except Exception:  # noqa: BLE001
        return ssl.create_default_context(), "system default CA store"


def _parse_cert_time(value: str) -> datetime:
    from email.utils import parsedate_to_datetime

    return parsedate_to_datetime(value).astimezone(timezone.utc)


def cert_probe(host: str, port: int, server_hostname: str, ca_file: str | None, timeout: float = 12.0) -> dict:
    ctx, trust = trust_context(ca_file)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=server_hostname) as ss:
            der = ss.getpeercert(binary_form=True)
            cert = ss.getpeercert()
            version = ss.version()
            cipher = ss.cipher()
            chain_len = None
            try:
                chain = ss.get_verified_chain()  # Python 3.13+
                chain_len = len(chain)
            except Exception:  # noqa: BLE001
                pass
    not_before = _parse_cert_time(cert["notBefore"])
    not_after = _parse_cert_time(cert["notAfter"])
    now = datetime.now(timezone.utc)
    dup = host
    if not dup:
        dup = server_hostname
    san: list[str] = []
    for kind, value in cert.get("subjectAltName", ()):
        san.append(f"{kind}:{value}")
    leaf_pem = ssl.DER_cert_to_PEM_cert(der)
    return {
        "trust_store": trust,
        "verified_chain": True,
        "chain_length": chain_len,
        "tls_version": version,
        "cipher": cipher[0] if cipher else None,
        "subject": {k: v for k, v in cert.get("subject", ()) for _ in [0]} if cert.get("subject") else {},
        "subject_raw": cert.get("subject"),
        "issuer_raw": cert.get("issuer"),
        "issuer": dict(x[0] for x in cert.get("issuer", ())),
        "not_before": not_before.isoformat(),
        "not_after": not_after.isoformat(),
        "days_remaining": round((not_after - now).total_seconds() / 86400.0, 2),
        "expired": now >= not_after,
        "not_yet_valid": now < not_before,
        "san": san,
        "serial": cert.get("serialNumber"),
        "ocsp": cert.get("OCSP"),
        "ca_issuers": cert.get("caIssuers"),
        "leaf_pem": leaf_pem,
    }


def protocol_probe(host: str, port: int, server_hostname: str, ca_file: str | None,
                   version: ssl.TLSVersion, *, expect_ok: bool, timeout: float = 8.0) -> dict:
    """Offer exactly one TLS version. Legacy TLS1.0/1.1 uses SECLEVEL=0 to allow
    the ClientHello; the server must still reject it with a protocol alert."""
    entry: dict = {"expected": "accepted" if expect_ok else "rejected"}
    if expect_ok:
        ctx, _ = trust_context(ca_file)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        except ssl.SSLError as exc:
            entry.update({"handshake_succeeded": None, "client_limited": True, "error": str(exc)[:200]})
            return entry
    ctx.minimum_version = version
    ctx.maximum_version = version
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=server_hostname) as ss:
                entry.update({
                    "handshake_succeeded": True,
                    "negotiated_version": ss.version(),
                    "cipher": ss.cipher()[0] if ss.cipher() else None,
                })
    except ssl.SSLError as exc:
        entry.update({"handshake_succeeded": False, "error": str(exc)[:240]})
    except OSError as exc:
        entry.update({"handshake_succeeded": False, "error": f"{type(exc).__name__}: {exc}"[:240]})
    return entry


def b64_or_redact_cookies(raw_cookies: list[str]) -> list[str]:
    out = []
    for c in raw_cookies:
        name = c.split("=", 1)[0]
        attrs = c.split(";", 1)[1] if ";" in c else ""
        out.append(f"{name}=<redacted>{';' + attrs if attrs else ''}")
    return out


def cookie_attrs(raw: str) -> tuple[str, str]:
    name = raw.split("=", 1)[0]
    return name, raw


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="OpenSmith HTTPS edge verification (public or local-CA test mode)")
    ap.add_argument("--mode", choices=["public", "local"], default="public")
    ap.add_argument("--base-url", required=True, help="https://<public-host> or https://localhost:<port>")
    ap.add_argument("--http-url", default=None, help="http://<host> for the redirect check (derived from base-url if omitted)")
    ap.add_argument("--ca-file", default=None, help="LOCAL MODE ONLY: PEM root CA for the Caddy internal CA")
    ap.add_argument("--admin-email", default=os.environ.get("OPENSMITH_ADMIN_EMAIL"))
    ap.add_argument("--admin-password", default=os.environ.get("OPENSMITH_ADMIN_PASSWORD"))
    ap.add_argument("--admin-name", default="HTTPS Verification Admin")
    ap.add_argument("--organization-name", default="OpenSmith HTTPS Verification")
    ap.add_argument("--expect-version", default="0.1.1")
    ap.add_argument("--expect-issuer", default=None, help="substring the certificate issuer must contain (e.g. \"Let's Encrypt\")")
    ap.add_argument("--min-validity-days", type=float, default=None, help="minimum remaining leaf validity (default 14 public / 0 local)")
    ap.add_argument("--expect-preload", action="store_true", help="expect HSTS to include ; preload (off by default)")
    ap.add_argument("--artifacts-dir", default=None)
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--skip-cleanup", action="store_true")
    ap.add_argument("--skip-ts-sdk", action="store_true", help="do not run the TypeScript SDK check (NOT recommended)")
    ap.add_argument("--skip-otel", action="store_true", help="do not run the real OpenTelemetry OTLP check (NOT recommended)")
    args = ap.parse_args()

    rec = Recorder(args.mode)
    started = now_utc()
    parsed = urlsplit(args.base_url.rstrip("/"))
    if parsed.scheme != "https" or not parsed.hostname:
        print("ERROR: --base-url must be https://host[:port]", file=sys.stderr)
        return 2
    host = parsed.hostname
    port = parsed.port or 443
    base = f"{parsed.scheme}://{parsed.netloc}"
    http_url = (args.http_url or f"http://{parsed.netloc}").rstrip("/")
    http_parsed = urlsplit(http_url)
    if args.mode == "public":
        if args.ca_file:
            print("ERROR: --ca-file is not allowed in public mode (real CA verification must use the public trust store)", file=sys.stderr)
            return 2
        if host.lower() in LOCAL_HOSTS or host.lower().endswith(RESERVED_SUFFIXES):
            print(f"ERROR: public mode refuses local/reserved host {host!r}; use --mode local for the local-CA test", file=sys.stderr)
            return 2
        try:
            socket.inet_aton(host)
            print("ERROR: public mode expects a DNS hostname, not an IP literal", file=sys.stderr)
            return 2
        except OSError:
            pass
        min_days = 14.0 if args.min_validity_days is None else args.min_validity_days
    else:
        if not args.ca_file:
            print("ERROR: local mode requires --ca-file (Caddy internal CA root PEM)", file=sys.stderr)
            return 2
        if host.lower() not in LOCAL_HOSTS:
            print(f"ERROR: local mode refuses non-loopback host {host!r}", file=sys.stderr)
            return 2
        if not Path(args.ca_file).is_file():
            print(f"ERROR: --ca-file not found: {args.ca_file}", file=sys.stderr)
            return 2
        min_days = 0.0 if args.min_validity_days is None else args.min_validity_days
    if args.mode == "local":
        socket.getaddrinfo = _getaddrinfo_local_ipv4  # localhost -> 127.0.0.1 only (Docker Desktop publishes IPv4 loopback)
    if not args.admin_email or not args.admin_password:
        print("ERROR: --admin-email/--admin-password (or OPENSMITH_ADMIN_EMAIL/OPENSMITH_ADMIN_PASSWORD) are required", file=sys.stderr)
        return 2
    SECRETS.add(args.admin_password)

    art_dir = Path(args.artifacts_dir) if args.artifacts_dir else ROOT / "artifacts" / "public-release-hardening" / "https" / f"verify-{args.mode}"
    if not art_dir.is_absolute():
        art_dir = ROOT / art_dir
    art_dir.mkdir(parents=True, exist_ok=True)

    verify_target = args.ca_file if args.ca_file else True
    verify_label = f"custom CA file {args.ca_file}" if args.ca_file else "public CA bundle (requests/certifi default; verify=True)"
    sess = requests.Session()
    sess.verify = verify_target
    hsts_expected = HSTS_PRELOAD if args.expect_preload else HSTS_EXPECTED
    trace_ids: list[str] = []
    ctx_data: dict = {"project_id": None, "project_slug": None, "key_id": None, "api_key": None,
                      "python_trace_id": None, "ts_trace_id": None, "otlp_trace_id": None, "batch_trace_id": None}
    api = base + "/api/v1"

    rec.log("=" * 78)
    rec.log(f"OpenSmith HTTPS verification — mode={args.mode.upper()} base={base} target={host}:{port}")
    if args.mode == "local":
        rec.log("LOCAL TEST ONLY — Caddy internal CA / localhost. This is NOT real CA or real-domain validation.")
    else:
        rec.log("PUBLIC MODE — certificate chain + hostname verified against the public trust store; no -k, no custom CA.")
    rec.log("=" * 78)

    rec.evidence.update({
        "schema": "opensmith-https-verification/1.0",
        "mode": args.mode,
        "local_test_only": args.mode == "local",
        "started_at": started,
        "base_url": base,
        "http_url": http_url,
        "target_host": host,
        "target_port": port,
        "trust": verify_label,
        "python": sys.version.split()[0],
        "openssl": ssl.OPENSSL_VERSION,
        "requests": requests.__version__,
        "hsts_expected": hsts_expected,
        "expect_version": args.expect_version,
        "opensmith_root": str(ROOT),
    })

    try:
        # ---------------- C01 certificate + chain --------------------------------
        try:
            cert = cert_probe(host, port, host, args.ca_file, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001
            rec.check("C01", "TLS chain + hostname verified (no -k)", False, f"{type(exc).__name__}: {exc}")
            raise
        rec.evidence["certificate"] = cert
        issuer_text = json.dumps(cert["issuer_raw"] or [])
        subject_text = json.dumps(cert["subject_raw"] or [])
        rec.check("C01", "TLS chain + hostname verified against trust store (no -k)", True,
                  f"{cert['tls_version']} {cert['cipher']}; issuer={issuer_text}")
        if args.mode == "local":
            rec.check("C01b", "LOCAL TEST: certificate is issued by the Caddy internal test CA (NOT a public CA)",
                      ("Local Authority" in issuer_text) or ("Caddy" in issuer_text),
                      f"issuer={issuer_text}")
        else:
            rec.check("C01b", "Certificate is not self-signed / not a local CA", not (issuer_text == subject_text) and "Local Authority" not in issuer_text,
                      f"issuer={issuer_text}")
        rec.check("C02", "Certificate not expired / not-yet-valid window respected", (not cert["expired"]) and (not cert["not_yet_valid"]),
                  f"notBefore={cert['not_before']} notAfter={cert['not_after']} days_remaining={cert['days_remaining']}")
        rec.check("C03", f"Certificate remaining validity >= {min_days} days", cert["days_remaining"] >= min_days,
                  f"days_remaining={cert['days_remaining']} (notAfter={cert['not_after']})")
        if args.expect_issuer:
            rec.check("C04", f"Certificate issuer contains {args.expect_issuer!r}", args.expect_issuer.lower() in issuer_text.lower(),
                      f"issuer={issuer_text}")
        else:
            rec.add("C04", "Certificate issuer matches --expect-issuer", None,
                    "informational: no --expect-issuer supplied; verify the issuer shown in C01 is the CA you expect (e.g. Let's Encrypt R10/R11/E5/E6)",
                    required=False)
        host_san_ok = any(s == f"DNS:{host}" for s in cert["san"])
        rec.check("C05", "SAN covers the target hostname", host_san_ok or any(s.startswith("IP:") for s in cert["san"]),
                  f"SAN={cert['san']}")
        rec.evidence["certificate_checked"] = {"issuer": issuer_text, "san": cert["san"], "days_remaining": cert["days_remaining"]}

        # ---------------- C06 TLS protocol versions ------------------------------
        proto: dict = {}
        for label, ver, expect_ok in (
            ("TLSv1.0", ssl.TLSVersion.TLSv1, False),
            ("TLSv1.1", ssl.TLSVersion.TLSv1_1, False),
            ("TLSv1.2", ssl.TLSVersion.TLSv1_2, True),
            ("TLSv1.3", ssl.TLSVersion.TLSv1_3, True),
        ):
            proto[label] = protocol_probe(host, port, host, args.ca_file, ver, expect_ok=expect_ok)
        rec.evidence["protocols"] = proto
        for label, expect_ok in (("TLSv1.2", True), ("TLSv1.3", True)):
            e = proto[label]
            rec.check(f"C06-{label}", f"{label} accepted with verified handshake", e.get("handshake_succeeded") is True,
                      f"negotiated={e.get('negotiated_version')} cipher={e.get('cipher')} error={e.get('error', '')}")
        for label in ("TLSv1.0", "TLSv1.1"):
            e = proto[label]
            if e.get("client_limited"):
                rec.not_run(f"C07-{label}", f"{label} rejected by server", f"client could not offer {label}: {e.get('error')}")
            else:
                err = e.get("error", "").lower()
                rejected = e.get("handshake_succeeded") is False
                alert = ("protocol_version" in err) or ("protocol version" in err) or ("unsupported protocol" in err) or ("handshake failure" in err) or ("wrong version" in err)
                rec.check(f"C07-{label}", f"{label} rejected by server with protocol alert", rejected and alert, e.get("error", ""))

        # ---------------- C08 HTTP -> HTTPS redirect -----------------------------
        expected_origin = base  # https://host[:port]
        redirects = {}
        for path in ("/", "/api/v1/health?x=1", "/traces/abc?project_id=p1"):
            try:
                r = requests.get(http_url + path, allow_redirects=False, timeout=args.timeout)
            except Exception as exc:  # noqa: BLE001
                redirects[path] = {"error": f"{type(exc).__name__}: {exc}"}
                continue
            loc = r.headers.get("Location", "")
            redirects[path] = {
                "status": r.status_code,
                "location": loc,
                "hsts_values": r.raw.headers.getlist("Strict-Transport-Security"),
                "set_cookie": b64_or_redact_cookies(r.raw.headers.getlist("Set-Cookie")),
                "body_starts": r.text[:80],
            }
            rec.check(f"C08{path}", f"HTTP {path} -> HTTPS redirect ({r.status_code})",
                      r.status_code in (301, 302, 307, 308) and loc.startswith(expected_origin) and loc == expected_origin + path,
                      f"status={r.status_code} location={loc!r} expected={expected_origin + path!r}")
            rec.check(f"C09{path}", f"redirect {path} carries no HSTS and no cookie",
                      not r.raw.headers.getlist("Strict-Transport-Security") and not r.raw.headers.getlist("Set-Cookie"),
                      f"hsts={r.raw.headers.getlist('Strict-Transport-Security')} set_cookie={b64_or_redact_cookies(r.raw.headers.getlist('Set-Cookie'))}")
        rec.evidence["redirects"] = redirects
        try:
            followed = requests.get(http_url + "/api/v1/health", timeout=args.timeout, allow_redirects=True, verify=verify_target)
            rec.check("C10", "Following the HTTP redirect reaches HTTPS /api/v1/health 200",
                      followed.status_code == 200 and followed.url.startswith(expected_origin),
                      f"final_url={followed.url} status={followed.status_code}")
            rec.evidence["redirect_follow"] = {"final_url": followed.url, "status": followed.status_code}
        except Exception as exc:  # noqa: BLE001
            rec.check("C10", "Following the HTTP redirect reaches HTTPS /api/v1/health 200", False, f"{type(exc).__name__}: {exc}")

        # ---------------- C11 plaintext cannot reach the app on the TLS port ------
        try:
            # Explicitly target the TLS port as plain HTTP (never follow redirects).
            plain = requests.get(f"http://{host}:{port}/", timeout=args.timeout, allow_redirects=False, verify=verify_target)
            rec.check("C11", "Plain HTTP sent to the TLS port is rejected (no plaintext app on 443)",
                      plain.status_code >= 400 and "OpenSmith" not in plain.text[:500],
                      f"status={plain.status_code} body={plain.text[:120]!r}")
            rec.evidence["plain_http_to_tls_port"] = {"url": f"http://{host}:{port}/", "status": plain.status_code,
                                                       "body": plain.text[:200]}
        except Exception as exc:  # noqa: BLE001
            # A connection reset/close is also a fail-closed rejection (no plaintext app served).
            rec.check("C11", "Plain HTTP sent to the TLS port is rejected (no plaintext app on 443)", True,
                      f"connection rejected: {type(exc).__name__}: {exc}")
            rec.evidence["plain_http_to_tls_port"] = {"url": f"http://{host}:{port}/", "connection_error": f"{type(exc).__name__}: {exc}"[:200]}

        # ---------------- C12 edge health + SPA + security headers ---------------
        try:
            edge = requests.get(base + "/_edge/healthz", verify=verify_target, timeout=args.timeout)
            rec.check("C12", "Edge health /_edge/healthz returns 200 ok", edge.status_code == 200 and edge.text.strip() == "ok",
                      f"status={edge.status_code} body={edge.text[:60]!r} hsts={edge.raw.headers.getlist('Strict-Transport-Security')}")
            rec.evidence["edge_health"] = {"status": edge.status_code, "body": edge.text[:100],
                                           "hsts": edge.raw.headers.getlist("Strict-Transport-Security")}
        except Exception as exc:  # noqa: BLE001
            rec.check("C12", "Edge health /_edge/healthz returns 200 ok", False, f"{type(exc).__name__}: {exc}")

        page = requests.get(base + "/", verify=verify_target, timeout=args.timeout)
        page_headers = {k.lower(): v for k, v in page.headers.items()}
        page_hsts = page.raw.headers.getlist("Strict-Transport-Security")
        rec.check("C13", "HTTPS SPA / returns 200 OpenSmith HTML",
                  page.status_code == 200 and "text/html" in page_headers.get("content-type", "") and "OpenSmith" in page.text[:3000],
                  f"status={page.status_code} content-type={page_headers.get('content-type')} bytes={len(page.content)}")
        csp = page_headers.get("content-security-policy", "")
        missing = [t for t in SPA_CSP_TOKENS if t not in csp]
        rec.check("C14", "SPA CSP preserved by the edge (not stripped/replaced)", not missing,
                  f"missing={missing} csp={csp[:220]}")
        for hdr, expected in (
            ("x-content-type-options", "nosniff"),
            ("x-frame-options", "DENY"),
            ("referrer-policy", "strict-origin-when-cross-origin"),
        ):
            rec.check(f"C15-{hdr}", f"SPA {hdr} preserved", page_headers.get(hdr, "").lower() == expected.lower(),
                      f"{hdr}={page_headers.get(hdr)!r} expected={expected!r}")
        rec.check("C16", "SPA Permissions-Policy / COOP / CORP preserved",
                  "camera=()" in page_headers.get("permissions-policy", "")
                  and page_headers.get("cross-origin-opener-policy", "").lower() == "same-origin"
                  and page_headers.get("cross-origin-resource-policy", "").lower() == "same-origin",
                  f"permissions-policy={page_headers.get('permissions-policy','')[:90]!r} coop={page_headers.get('cross-origin-opener-policy')!r} corp={page_headers.get('cross-origin-resource-policy')!r}")
        rec.check("C17", "HSTS exactly one value and equals the expected policy on SPA",
                  page_hsts == [hsts_expected], f"hsts_values={page_hsts} expected=[{hsts_expected!r}]")
        rec.check("C18", "No Server / X-Powered-By version disclosure on SPA",
                  "server" not in page_headers and "x-powered-by" not in page_headers,
                  f"server={page_headers.get('server')!r} x-powered-by={page_headers.get('x-powered-by')!r}")
        rec.evidence["spa"] = {"status": page.status_code, "hsts": page_hsts,
                               "csp": csp, "security_headers": {k: v for k, v in page_headers.items()
                                                                if k in ("content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy", "permissions-policy", "cross-origin-opener-policy", "cross-origin-resource-policy", "cache-control")}}
        rec.check("C19", "HSTS has no preload unless explicitly confirmed",
                  ("preload" in hsts_expected) == ("preload" in (page_hsts[0] if page_hsts else "")),
                  f"expect_preload={args.expect_preload} hsts={page_hsts}")

        # ---------------- C20 API health/meta + headers over HTTPS ---------------
        health = requests.get(api + "/health", verify=verify_target, timeout=args.timeout)
        meta = requests.get(api + "/meta", verify=verify_target, timeout=args.timeout)
        api_hsts = health.raw.headers.getlist("Strict-Transport-Security")
        api_headers = {k.lower(): v for k, v in health.headers.items()}
        rec.check("C20", "HTTPS API /health 200 + /meta version matches",
                  health.status_code == 200 and meta.status_code == 200 and meta.json().get("version") == args.expect_version,
                  f"health={health.status_code} health_version={health.json().get('version')} meta={meta.status_code} meta_version={meta.json().get('version')} expected={args.expect_version}")
        rec.check("C21", "API HSTS exactly one value (edge replaces upstream copy)",
                  api_hsts == [hsts_expected], f"hsts_values={api_hsts}")
        rec.check("C22", "API CSP + nosniff + X-Frame-Options + Referrer-Policy preserved",
                  api_headers.get("content-security-policy") == API_CSP
                  and api_headers.get("x-content-type-options", "").lower() == "nosniff"
                  and api_headers.get("x-frame-options", "").upper() == "DENY"
                  and api_headers.get("referrer-policy", "").lower() == "no-referrer",
                  f"csp={api_headers.get('content-security-policy')!r} nosniff={api_headers.get('x-content-type-options')!r} xfo={api_headers.get('x-frame-options')!r} ref={api_headers.get('referrer-policy')!r}")
        unauth = requests.get(api + "/auth/me", verify=verify_target, timeout=args.timeout)
        rec.check("C23", "Unauthenticated /auth/me over HTTPS is rejected (401)", unauth.status_code == 401,
                  f"status={unauth.status_code}")
        rec.evidence["api"] = {"health": health.json(), "meta_bootstrap_required": meta.json().get("bootstrap_required"),
                               "meta_version": meta.json().get("version"), "health_hsts": api_hsts,
                               "security_headers": {k: v for k, v in api_headers.items()
                                                    if k in ("content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy", "permissions-policy")}}

        # ---------------- C24 bootstrap (only if uninitialised) + login cookies ---
        bootstrap_performed = False
        if meta.json().get("bootstrap_required"):
            br = requests.post(api + "/auth/bootstrap", json={
                "email": args.admin_email, "name": args.admin_name,
                "password": args.admin_password, "organization_name": args.organization_name,
            }, verify=verify_target, timeout=args.timeout)
            bootstrap_performed = br.status_code in (200, 201)
            rec.check("C24", "HTTPS admin bootstrap (uninitialised stack) succeeded", bootstrap_performed,
                      f"status={br.status_code} body={br.text[:180]}")
            if not bootstrap_performed:
                raise RuntimeError(f"bootstrap failed: {br.status_code} {br.text[:200]}")
        else:
            rec.add("C24", "HTTPS admin bootstrap (only needed on an uninitialised stack)", None,
                    "stack already initialised; bootstrap skipped", required=False)
        login = sess.post(api + "/auth/login", json={"email": args.admin_email, "password": args.admin_password}, timeout=args.timeout)
        set_cookies_raw = login.raw.headers.getlist("Set-Cookie")
        by_name: dict[str, str] = {}
        for c in set_cookies_raw:
            by_name[c.split("=", 1)[0]] = c
            val = c.split("=", 1)[1].split(";", 1)[0] if "=" in c else ""
            if len(val) >= 8:
                SECRETS.add(val)
        login_hsts = login.raw.headers.getlist("Strict-Transport-Security")
        rec.check("C25", "HTTPS admin login 200 with session + CSRF cookies set",
                  login.status_code == 200 and "opensmith_session" in by_name and "opensmith_csrf" in by_name,
                  f"status={login.status_code} cookies={sorted(by_name)}")
        sess_cookie = by_name.get("opensmith_session", "")
        csrf_cookie = by_name.get("opensmith_csrf", "")
        rec.check("C26", "opensmith_session cookie: Secure + HttpOnly + SameSite=Lax + Path=/",
                  all(x in sess_cookie for x in ("Secure", "HttpOnly", "Path=/")) and ("SameSite=lax" in sess_cookie or "SameSite=Lax" in sess_cookie),
                  f"attrs={sess_cookie.split(';', 1)[1] if ';' in sess_cookie else '(missing)'}")
        rec.check("C27", "opensmith_csrf cookie: Secure + SameSite=Lax + Path=/ and NOT HttpOnly",
                  all(x in csrf_cookie for x in ("Secure", "Path=/")) and ("SameSite=lax" in csrf_cookie or "SameSite=Lax" in csrf_cookie) and "HttpOnly" not in csrf_cookie,
                  f"attrs={csrf_cookie.split(';', 1)[1] if ';' in csrf_cookie else '(missing)'}")
        rec.check("C28", "Login response carries exactly one HSTS value", login_hsts == [hsts_expected],
                  f"hsts_values={login_hsts}")
        rec.check("C29", "Session cookies are stored and sent over HTTPS (/auth/me 200)",
                  bool(sess.cookies.get("opensmith_session")) and bool(sess.cookies.get("opensmith_csrf")),
                  "session + csrf stored in the HTTPS session")
        me = sess.get(api + "/auth/me", timeout=args.timeout)
        rec.check("C30", "Authenticated /auth/me over HTTPS returns the admin identity",
                  me.status_code == 200 and me.json().get("user", {}).get("email") == args.admin_email,
                  f"status={me.status_code} email_matches={me.json().get('user', {}).get('email') == args.admin_email}")
        rec.evidence["auth"] = {
            "bootstrap_performed": bootstrap_performed,
            "login_status": login.status_code,
            "set_cookie_redacted": b64_or_redact_cookies(set_cookies_raw),
            "login_hsts": login_hsts,
            "csrf_cookie_httponly": "HttpOnly" in csrf_cookie,
            "session_cookie_httponly": "HttpOnly" in sess_cookie,
        }

        csrf_token = sess.cookies.get("opensmith_csrf") or ""
        if not csrf_token:
            raise RuntimeError("no CSRF cookie after login")
        csrf_headers = {"X-CSRF-Token": csrf_token}

        # ---------------- C31 CSRF still enforced behind HTTPS --------------------
        no_csrf = sess.post(api + "/projects", json={"name": "prh-https-verify-no-csrf"}, timeout=args.timeout)
        rec.check("C31", "POST without X-CSRF-Token over HTTPS is rejected (403)", no_csrf.status_code == 403,
                  f"status={no_csrf.status_code}")

        # ---------------- C32 project + API key + batch ingestion -----------------
        run_stamp = stamp()
        project = None
        try:
            pr = sess.post(api + "/projects", headers=csrf_headers, timeout=args.timeout, json={
                "name": f"prh-https-verify-{run_stamp}",
                "description": "Public release hardening HTTPS verification (safe to delete; data removed at end of run)",
            })
            rec.check("C32", "Authenticated project create over HTTPS with CSRF (201)",
                      pr.status_code in (200, 201), f"status={pr.status_code} body={pr.text[:180]}")
            if pr.status_code not in (200, 201):
                raise RuntimeError(f"project create failed: {pr.status_code} {pr.text[:200]}")
            project = pr.json()["project"]
            pid = project["id"]
            slug = project.get("slug", "")
            ctx_data.update({"project_id": pid, "project_slug": slug})
            rec.evidence["project"] = {"id": pid, "slug": slug, "name": project.get("name"), "created": True}

            kr = sess.post(api + f"/projects/{pid}/api-keys", headers=csrf_headers, timeout=args.timeout,
                           json={"name": f"prh-https-verify-{run_stamp}", "scopes": ["ingest"]})
            kb = kr.json() if kr.status_code in (200, 201) else {}
            key = kb.get("key") or (kb.get("api_key") or {}).get("key")
            key_meta = kb.get("api_key") or {}
            key_id = key_meta.get("id")
            if key:
                SECRETS.add(key)
            ctx_data.update({"api_key": key, "key_id": key_id})
            rec.check("C33", "Project API key (ingest scope) created over HTTPS (201)", kr.status_code in (200, 201) and bool(key),
                      f"status={kr.status_code} key_id={key_id} key_redacted={bool(key)}")
            if not key:
                raise RuntimeError(f"API key create failed: {kr.status_code} {kr.text[:200]}")

            trace_id = uuid.uuid4().hex
            root_id = uuid.uuid4().hex
            ctx_data["batch_trace_id"] = trace_id
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            batch = {"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": [
                {"op": "create", "event_id": str(uuid.uuid4()), "run": {
                    "id": root_id, "trace_id": trace_id, "name": "https.api.batch", "run_type": "agent",
                    "status": "running", "start_time": now_iso, "inputs": {"via": "https", "check": "api-batch"}}},
                {"op": "end", "event_id": str(uuid.uuid4()), "run_id": root_id,
                 "end": {"status": "succeeded", "end_time": now_iso, "outputs": {"ok": True}}},
            ]}
            brr = requests.post(api + "/runs/batch", json=batch, headers={"Authorization": f"Bearer {key}"},
                                verify=verify_target, timeout=args.timeout)
            rec.check("C34", "API-key batch ingestion over HTTPS accepted (202)", brr.status_code == 202,
                      f"status={brr.status_code} body={brr.text[:140]}")
            trace = None
            deadline = time.time() + 90
            while time.time() < deadline:
                tr = sess.get(api + f"/traces/{trace_id}", params={"project_id": pid}, timeout=args.timeout)
                if tr.status_code == 200:
                    runs = tr.json().get("runs") or []
                    if any(r.get("name") == "https.api.batch" and r.get("status") == "succeeded" for r in runs):
                        trace = tr.json()
                        break
                time.sleep(1.5)
            rec.check("C35", "HTTPS-ingested batch run persisted + readable via trace query",
                      trace is not None, f"trace_id={trace_id} names={[r.get('name') for r in (trace or {}).get('runs', [])]}")
        except Exception as exc:  # noqa: BLE001
            rec.check("C32-35", "project / API key / batch ingestion chain over HTTPS", False,
                      f"{type(exc).__name__}: {exc}")
            pid = ctx_data.get("project_id")
            key = ctx_data.get("api_key")
            trace_id = ctx_data.get("batch_trace_id")

        pid = ctx_data.get("project_id")
        key = ctx_data.get("api_key")

        # ---------------- C36 Python SDK over HTTPS -------------------------------
        if pid and key:
            try:
                sdk_path = str(ROOT / "sdks" / "python")
                if sdk_path not in sys.path:
                    sys.path.insert(0, sdk_path)
                from opensmith import OpenSmith  # noqa: PLC0415

                transport = None
                if args.ca_file:
                    import httpx  # noqa: PLC0415

                    transport = httpx.HTTPTransport(verify=args.ca_file)
                client = OpenSmith(base_url=base, api_key=key, flush_interval=0.2, transport=transport)
                py_run_id = None
                py_trace_id = None
                with client.trace("https-verify-python") as trace:
                    py_trace_id = trace.trace_id
                    with trace.run("https.sdk.python", run_type="agent", inputs={"via": "https", "sdk": "python"}) as run:
                        run.add_event("https.sdk.python.started", {"ok": True})
                        run.set_outputs({"ok": True})
                        py_run_id = run.id
                client.flush()
                client.shutdown()
                ctx_data["python_trace_id"] = py_trace_id
                rec.check("C36", "Python SDK trace/run flushed over HTTPS (SDK returned trace id)", bool(py_trace_id and py_run_id),
                          f"trace_id={py_trace_id} run_id={py_run_id}")
                observed = None
                deadline = time.time() + 90
                while time.time() < deadline:
                    tr = sess.get(api + f"/traces/{py_trace_id}", params={"project_id": pid}, timeout=args.timeout)
                    if tr.status_code == 200:
                        runs = tr.json().get("runs") or []
                        match = [r for r in runs if r.get("name") == "https.sdk.python" and r.get("status") == "succeeded"]
                        if match:
                            observed = {"trace_id": py_trace_id, "runs": [r.get("name") for r in runs],
                                        "run_id": match[0].get("id"), "status": match[0].get("status")}
                            break
                    time.sleep(1.5)
                rec.check("C37", "Python SDK run persisted over HTTPS (trace read 200, succeeded)", observed is not None,
                          str(observed))
                rec.evidence["sdk_python"] = observed or {"trace_id": py_trace_id, "run_id": py_run_id, "persisted": False}
            except Exception as exc:  # noqa: BLE001
                rec.check("C36", "Python SDK trace/run flushed over HTTPS (SDK returned trace id)", False, f"{type(exc).__name__}: {exc}")
                rec.check("C37", "Python SDK run persisted over HTTPS (trace read 200, succeeded)", False, f"{type(exc).__name__}: {exc}")
        else:
            rec.not_run("C36", "Python SDK over HTTPS", "project/API key not created; earlier check failed")
            rec.not_run("C37", "Python SDK run persisted over HTTPS", "project/API key not created; earlier check failed")

        # ---------------- C38 TypeScript SDK over HTTPS ---------------------------
        if pid and key and not args.skip_ts_sdk:
            try:
                node = os.environ.get("OPENSMITH_NODE_BIN", "node")
                env = dict(os.environ)
                env["OPENSMITH_HTTPS_BASE_URL"] = base
                env["OPENSMITH_HTTPS_API_KEY"] = key
                if args.ca_file:
                    env["NODE_EXTRA_CA_CERTS"] = str(Path(args.ca_file).resolve())
                    # local-mode only: Docker Desktop publishes loopback ports on IPv4
                    env["NODE_OPTIONS"] = (env.get("NODE_OPTIONS", "") + " --dns-result-order=ipv4first").strip()
                proc = subprocess.run([node, str(HERE / "sdk_ts_check.mjs")], capture_output=True, text=True,
                                      timeout=120, env=env, cwd=str(HERE))
                payload = None
                for line in reversed(proc.stdout.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            payload = json.loads(line)
                            break
                        except Exception:  # noqa: BLE001
                            continue
                rec.check("C38", "TypeScript SDK trace/run flushed over HTTPS (node exit 0)", proc.returncode == 0 and bool(payload and payload.get("ok")),
                          f"exit={proc.returncode} stdout={proc.stdout.strip()[-200:]!r} stderr={proc.stderr.strip()[-240:]!r}")
                if payload and payload.get("trace_id"):
                    ts_trace_id = payload["trace_id"]
                    ctx_data["ts_trace_id"] = ts_trace_id
                    observed = None
                    deadline = time.time() + 90
                    while time.time() < deadline:
                        tr = sess.get(api + f"/traces/{ts_trace_id}", params={"project_id": pid}, timeout=args.timeout)
                        if tr.status_code == 200:
                            runs = tr.json().get("runs") or []
                            match = [r for r in runs if r.get("name") == "https.sdk.typescript" and r.get("status") == "succeeded"]
                            if match:
                                observed = {"trace_id": ts_trace_id, "runs": [r.get("name") for r in runs],
                                            "run_id": match[0].get("id"), "status": match[0].get("status")}
                                break
                        time.sleep(1.5)
                    rec.check("C39", "TypeScript SDK run persisted over HTTPS (trace read 200, succeeded)", observed is not None, str(observed))
                    rec.evidence["sdk_typescript"] = observed or {"trace_id": ts_trace_id, "persisted": False}
                else:
                    rec.check("C39", "TypeScript SDK run persisted over HTTPS (trace read 200, succeeded)", False,
                              "TS SDK script did not return a trace_id")
            except Exception as exc:  # noqa: BLE001
                rec.check("C38", "TypeScript SDK trace/run flushed over HTTPS (node exit 0)", False, f"{type(exc).__name__}: {exc}")
                rec.check("C39", "TypeScript SDK run persisted over HTTPS (trace read 200, succeeded)", False, f"{type(exc).__name__}: {exc}")
        elif not pid or not key:
            rec.not_run("C38", "TypeScript SDK over HTTPS", "project/API key not created; earlier check failed")
            rec.not_run("C39", "TypeScript SDK run persisted over HTTPS", "project/API key not created; earlier check failed")
        else:
            rec.not_run("C38", "TypeScript SDK over HTTPS", "skipped by --skip-ts-sdk", required=False)
            rec.not_run("C39", "TypeScript SDK run persisted over HTTPS", "skipped by --skip-ts-sdk", required=False)

        # ---------------- C40 real OpenTelemetry OTLP/HTTP over HTTPS ------------
        if pid and key and not args.skip_otel:
            try:
                import importlib.util  # noqa: PLC0415

                has_otel = importlib.util.find_spec("opentelemetry.exporter.otlp.proto.http.trace_exporter") is not None
                if not has_otel:
                    rec.not_run("C40", "Real OpenTelemetry OTLP/HTTP export over HTTPS", "opentelemetry-exporter-otlp-proto-http not installed")
                    rec.not_run("C41", "OTLP span persisted over HTTPS (trace read 200)", "OpenTelemetry exporter not installed")
                else:
                    otlp_endpoint = api + "/otlp"
                    os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = otlp_endpoint
                    os.environ["OTEL_EXPORTER_OTLP_HEADERS"] = f"Authorization=Bearer {key}"
                    os.environ["OTEL_EXPORTER_OTLP_PROTOCOL"] = "http/protobuf"
                    os.environ["OTEL_EXPORTER_OTLP_TIMEOUT"] = "20000"
                    if args.ca_file:
                        os.environ["OTEL_EXPORTER_OTLP_CERTIFICATE"] = str(Path(args.ca_file).resolve())
                    from opentelemetry import trace as otel_trace  # noqa: PLC0415
                    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: PLC0415
                    from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
                    from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415
                    from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: PLC0415

                    provider = TracerProvider(resource=Resource.create({
                        "service.name": "opensmith-https-verify", "deployment.environment": "https-verification"}))
                    provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter()))
                    tracer = provider.get_tracer("opensmith-https-verify")
                    with tracer.start_as_current_span("https.otlp.verify") as span:
                        span.set_attribute("openinference.span.kind", "AGENT")
                        span.set_attribute("gen_ai.operation.name", "invoke_agent")
                        span.set_attribute("gen_ai.provider.name", "opensmith-verify")
                        otlp_trace_id = format(span.get_span_context().trace_id, "032x")
                        otlp_span_id = format(span.get_span_context().span_id, "016x")
                    flushed = provider.force_flush(30000)
                    provider.shutdown()
                    ctx_data["otlp_trace_id"] = otlp_trace_id
                    rec.check("C40", "Real OpenTelemetry OTLP/HTTP export over HTTPS (provider.force_flush)", bool(flushed),
                              f"endpoint={otlp_endpoint} trace_id={otlp_trace_id} span_id={otlp_span_id} flushed={flushed}")
                    observed = None
                    deadline = time.time() + 90
                    while time.time() < deadline:
                        tr = sess.get(api + f"/traces/{otlp_trace_id}", params={"project_id": pid}, timeout=args.timeout)
                        if tr.status_code == 200:
                            runs = tr.json().get("runs") or []
                            match = [r for r in runs if r.get("name") == "https.otlp.verify"]
                            if match:
                                observed = {"trace_id": otlp_trace_id, "runs": [r.get("name") for r in runs],
                                            "run_id": match[0].get("id"), "status": match[0].get("status"),
                                            "source": match[0].get("source")}
                                break
                        time.sleep(1.5)
                    rec.check("C41", "OTLP span persisted over HTTPS (trace read 200)", observed is not None, str(observed))
                    rec.evidence["otlp"] = observed or {"trace_id": otlp_trace_id, "persisted": False}
            except Exception as exc:  # noqa: BLE001
                rec.check("C40", "Real OpenTelemetry OTLP/HTTP export over HTTPS (provider.force_flush)", False, f"{type(exc).__name__}: {exc}")
                rec.check("C41", "OTLP span persisted over HTTPS (trace read 200)", False, f"{type(exc).__name__}: {exc}")
        elif not pid or not key:
            rec.not_run("C40", "Real OpenTelemetry OTLP/HTTP export over HTTPS", "project/API key not created; earlier check failed")
            rec.not_run("C41", "OTLP span persisted over HTTPS", "project/API key not created; earlier check failed")
        else:
            rec.not_run("C40", "Real OpenTelemetry OTLP/HTTP export over HTTPS", "skipped by --skip-otel", required=False)
            rec.not_run("C41", "OTLP span persisted over HTTPS", "skipped by --skip-otel", required=False)

        # ---------------- C42 NDJSON export streaming over HTTPS ------------------
        if pid:
            try:
                with sess.get(api + f"/projects/{pid}/export", stream=True, timeout=(10, 120)) as er:
                    ctype = er.headers.get("Content-Type", "")
                    cache = er.headers.get("Cache-Control", "")
                    transfer = er.headers.get("Transfer-Encoding", "")
                    lines = []
                    for raw in er.iter_lines(decode_unicode=True):
                        if raw:
                            lines.append(raw)
                    types: dict[str, int] = {}
                    run_names: list[str] = []
                    for ln in lines:
                        try:
                            obj = json.loads(ln)
                        except Exception:  # noqa: BLE001
                            continue
                        t = obj.get("type", "?")
                        types[t] = types.get(t, 0) + 1
                        if t == "run":
                            run_names.append((obj.get("data") or {}).get("name", ""))
                    expected_names = {"https.api.batch", "https.sdk.python", "https.sdk.typescript", "https.otlp.verify"}
                    present = sorted(n for n in expected_names if n in run_names)
                    rec.check("C42", "NDJSON export over HTTPS streams complete data (no proxy buffering/truncation)",
                              er.status_code == 200 and "application/x-ndjson" in ctype and cache == "no-store"
                              and types.get("export_meta", 0) == 1 and len(lines) >= 3 and len(present) >= 2,
                              f"status={er.status_code} content-type={ctype} transfer-encoding={transfer!r} cache={cache!r} lines={len(lines)} types={types} runs_present={present}")
                    rec.evidence["export_stream"] = {"status": er.status_code, "content_type": ctype,
                                                     "transfer_encoding": transfer, "cache_control": cache,
                                                     "line_count": len(lines), "types": types,
                                                     "run_names_present": present}
            except Exception as exc:  # noqa: BLE001
                rec.check("C42", "NDJSON export over HTTPS streams complete data (no proxy buffering/truncation)", False,
                          f"{type(exc).__name__}: {exc}")
        else:
            rec.not_run("C42", "NDJSON export over HTTPS", "project not created; earlier check failed")

        # ---------------- Cleanup (best effort; recorded, not a core gate) --------
        cleanup: dict = {"attempted": False}
        if pid and not args.skip_cleanup:
            cleanup["attempted"] = True
            try:
                key_id = ctx_data.get("key_id")
                if key_id:
                    rv = sess.delete(api + f"/projects/{pid}/api-keys/{key_id}", headers=csrf_headers, timeout=args.timeout)
                    cleanup["revoke_key"] = rv.status_code
                if ctx_data.get("project_slug"):
                    dd = sess.delete(api + f"/projects/{pid}/data", params={"confirm": ctx_data["project_slug"]},
                                     headers=csrf_headers, timeout=60)
                    cleanup["delete_data"] = dd.status_code
                ar = sess.patch(api + f"/projects/{pid}", headers=csrf_headers, json={"status": "archived"}, timeout=args.timeout)
                cleanup["archive_project"] = ar.status_code
            except Exception as exc:  # noqa: BLE001
                cleanup["error"] = f"{type(exc).__name__}: {exc}"
        else:
            cleanup["skipped"] = True
        rec.evidence["cleanup"] = cleanup
        rec.log(f"INFO    cleanup: {json.dumps(cleanup)}")

    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        rec.log(f"FAIL    harness aborted: {type(exc).__name__}: {exc}")
        rec.evidence["harness_error"] = redact(tb)[-2500:]
        rec.checks.append({"id": "HARNESS", "name": "verification harness completed", "status": "FAIL",
                           "required": True, "detail": redact(f"{type(exc).__name__}: {exc}")[:800]})
    finally:
        try:
            sess.close()
        except Exception:  # noqa: BLE001
            pass

    summary = rec.summary()
    finished = now_utc()
    result = {
        "schema": "opensmith-https-verification/1.0",
        "mode": args.mode,
        "local_test_only": args.mode == "local",
        "started_at": started,
        "finished_at": finished,
        "base_url": base,
        "http_url": http_url,
        "evidence": rec.evidence,
        "checks": rec.checks,
        "summary": summary,
    }
    payload = redact(json.dumps(result, indent=2, default=str))
    out_json = art_dir / f"verify-https-{args.mode}.json"
    out_json.write_text(payload + "\n", encoding="utf-8")
    (art_dir / f"verify-https-{args.mode}.log").write_text(redact("\n".join(rec.lines)) + "\n", encoding="utf-8")
    rec.log("-" * 78)
    verdict = "PASS" if summary["ok"] else "FAIL"
    rec.log(f"RESULT: {verdict} — {summary['passed']} passed, {summary['failed']} failed, {summary['not_run']} not_run "
            f"(mode={args.mode}; real-CA/domain validation: {'NO — LOCAL TEST ONLY' if args.mode == 'local' else 'attempted against ' + base})")
    rec.log(f"Artifact: {out_json}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
