#!/usr/bin/env python3
"""OpenSmith production HTTPS preflight (domain / DNS / ACME / env checks).

Run this BEFORE starting the Caddy edge, with the HTTPS variables present in the
environment (or passed as flags):

  python deploy/https/preflight.py --domain opensmith.example.com \
      --email ops@example.com --expect-ip 203.0.113.10

Checks (stdlib only):
  * OPENSMITH_SITE_ADDRESS: one or more public DNS names (no wildcard, no
    localhost/.local/.invalid/.test/.example, no scheme/path);
  * OPENSMITH_ACME_EMAIL: syntactically valid contact address, not a placeholder;
  * DNS: every name resolves to A/AAAA records; public addresses only by
    default; optionally must match --expect-ip (the public address you believe
    points at this host);
  * ACME directory URL reachable and looks like an ACME directory (newOrder /
    newNonce etc.); reports staging vs production (staging certs are NOT
    publicly trusted);
  * optional --check-ports: TCP connect to resolved addresses on 80 and 443
    (run after DNS/firewall are ready; helpful once the edge is running or port
    forwarding is in place).

It does NOT prove you control the domain, does NOT issue a certificate, does
NOT modify DNS, and does NOT verify the served certificate (use
tests/public-release/https/verify_https.py for that). Exit 0 = preflight
checks pass; 1 = a check failed; 2 = invalid arguments/config.

Writes a JSON summary when --json-out is given.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

STAGING_CA = "https://acme-staging-v02.api.letsencrypt.org/directory"
PROD_CA = "https://acme-v02.api.letsencrypt.org/directory"
RESERVED_SUFFIXES = (".local", ".localhost", ".invalid", ".test", ".example", ".internal", ".home.arpa")
HOST_RE = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))+\.?$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenSmith production HTTPS preflight (DNS/ACME/env)")
    ap.add_argument("--domain", default=None, help="public DNS name(s), comma-separated (default: env OPENSMITH_SITE_ADDRESS)")
    ap.add_argument("--email", default=None, help="ACME contact email (default: env OPENSMITH_ACME_EMAIL)")
    ap.add_argument("--acme-ca", default=None, help=f"ACME directory URL (default: env OPENSMITH_ACME_CA or {PROD_CA})")
    ap.add_argument("--expect-ip", default=None, help="comma-separated public IP(s) the domain is expected to resolve to")
    ap.add_argument("--allow-private", action="store_true", help="allow private/loopback resolved addresses (local tests only)")
    ap.add_argument("--check-ports", action="store_true", help="also TCP-connect to resolved IPs on 80 and 443")
    ap.add_argument("--port-timeout", type=float, default=5.0)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    domain_raw = args.domain or __import__("os").environ.get("OPENSMITH_SITE_ADDRESS", "")
    email = args.email or __import__("os").environ.get("OPENSMITH_ACME_EMAIL", "")
    acme_ca = (args.acme_ca or __import__("os").environ.get("OPENSMITH_ACME_CA") or PROD_CA).strip()
    checks: list[dict] = []
    errors: list[str] = []
    warnings: list[str] = []
    started = now()

    def check(cid: str, name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"id": cid, "name": name, "ok": bool(ok), "detail": detail[:1200]})
        print(f"{'PASS' if ok else 'FAIL'}  {cid} {name}" + (f"  [{detail[:300]}]" if detail else ""))
        if not ok:
            errors.append(f"{cid} {name}: {detail}")
        return ok

    hosts = [h.strip().lower().rstrip(".") for h in domain_raw.split(",") if h.strip()]
    if not hosts:
        print("ERROR: no domain configured (--domain or OPENSMITH_SITE_ADDRESS)", file=sys.stderr)
        return 2
    for i, h in enumerate(hosts):
        ok = bool(HOST_RE.match(h)) and not h.endswith(RESERVED_SUFFIXES) and not h.startswith("*.") and h not in ("localhost", "127.0.0.1", "::1")
        check(f"P01-{i}", f"domain {h!r} is a public DNS hostname (no scheme/wildcard/localhost/reserved TLD)", ok,
              "" if ok else "must be a fully-qualified public DNS name, e.g. opensmith.example.com")
    check("P02", "ACME contact email is set and syntactically valid, not a placeholder",
          bool(EMAIL_RE.match(email)) and not email.lower().endswith((".invalid", ".test", ".local")) and "example.com" not in email.lower(),
          f"email={email!r}")
    check("P03", "ACME directory URL is https://", acme_ca.startswith("https://"), acme_ca)
    is_staging = "staging" in acme_ca.lower()
    if is_staging:
        warnings.append("ACME directory is a STAGING endpoint: certificates will NOT be publicly trusted (dry-run only)")

    # ---- DNS -----------------------------------------------------------------
    resolved: dict[str, list[str]] = {}
    expected = {x.strip() for x in (args.expect_ip or "").split(",") if x.strip()}
    expected_ips: set[str] = set()
    for ip in expected:
        try:
            expected_ips.add(str(ipaddress.ip_address(ip)))
        except ValueError:
            print(f"ERROR: --expect-ip entry is not an IP address: {ip!r}", file=sys.stderr)
            return 2
    all_ips: set[str] = set()
    for h in hosts:
        try:
            infos = socket.getaddrinfo(h, 443, type=socket.SOCK_STREAM)
            ips = sorted({info[4][0] for info in infos})
        except Exception as exc:  # noqa: BLE001
            ips = []
            check(f"P04-{h}", f"DNS resolves {h}", False, f"{type(exc).__name__}: {exc}")
            resolved[h] = []
            continue
        resolved[h] = ips
        all_ips.update(ips)
        check(f"P04-{h}", f"DNS resolves {h}", bool(ips), f"A/AAAA={ips}")
        if ips:
            bad = []
            for ip in ips:
                try:
                    addr = ipaddress.ip_address(ip)
                except ValueError:
                    bad.append(ip)
                    continue
                if not args.allow_private and not addr.is_global:
                    bad.append(f"{ip}(not global)")
            check(f"P05-{h}", f"resolved addresses for {h} are public (unless --allow-private)", not bad, f"non-public={bad}")
        if expected_ips and ips:
            ok = bool(set(ips) & expected_ips)
            check(f"P06-{h}", f"DNS for {h} includes an expected IP from --expect-ip", ok,
                  f"resolved={ips} expected={sorted(expected_ips)}")
    if expected_ips and not all_ips:
        check("P06", "--expect-ip compared against resolved DNS", False, "no resolved addresses")

    # ---- ACME directory ------------------------------------------------------
    acme: dict = {"url": acme_ca, "staging": is_staging}
    try:
        req = urllib.request.Request(acme_ca, headers={"User-Agent": "opensmith-https-preflight/1.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read(1024 * 1024).decode("utf-8", "replace")
            acme["http_status"] = resp.status
        doc = json.loads(body)
        keys = [k for k in ("newOrder", "newNonce", "newAccount", "revokeCert") if k in doc]
        acme["directory_keys"] = keys
        check("P07", "ACME directory reachable and looks like an ACME directory", len(keys) >= 2, f"keys={keys}")
    except Exception as exc:  # noqa: BLE001
        check("P07", "ACME directory reachable and looks like an ACME directory", False, f"{type(exc).__name__}: {exc}")
    if "staging" in acme_ca.lower():
        warnings.append("staging CA selected: only issuance/redirect checks apply; run full verification after switching to production CA")
    elif "letsencrypt.org" in acme_ca.lower():
        warnings.append("production Let's Encrypt CA: rate limits apply; use staging for first-time/debug issuance where possible")

    # ---- optional TCP reachability ------------------------------------------
    if args.check_ports and all_ips:
        for ip in sorted(all_ips):
            for port in (80, 443):
                try:
                    with socket.create_connection((ip, port), timeout=args.port_timeout):
                        ok, detail = True, f"tcp {ip}:{port} connect ok"
                except Exception as exc:  # noqa: BLE001
                    ok, detail = False, f"tcp {ip}:{port} failed: {type(exc).__name__}: {exc}"
                check(f"P08-{ip}-{port}", f"TCP reachability {ip}:{port} from this host", ok, detail)

    result = {
        "schema": "opensmith-https-preflight/1.0", "generated_at": started, "domain": hosts,
        "email": email, "acme": acme, "resolved": resolved, "expect_ip": sorted(expected_ips),
        "allow_private": args.allow_private, "check_ports": args.check_ports,
        "checks": checks, "warnings": warnings, "errors": errors, "ok": not errors,
    }
    if args.json_out:
        p = Path(args.json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("-" * 78)
    print(f"Preflight: {'PASS' if not errors else 'FAIL'} — {sum(1 for c in checks if c['ok'])}/{len(checks)} checks; "
          f"ACME={'STAGING (untrusted by design)' if is_staging else 'production/other'}; "
          f"note: preflight does NOT prove domain control, issue certs, or validate the served chain — run verify_https.py public after launch.")
    for w in warnings:
        print("  WARN:", w)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
