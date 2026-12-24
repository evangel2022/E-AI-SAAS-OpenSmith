#!/usr/bin/env python3
"""Bootstrap a clean CI Compose stack via the public API for the QA scripts.

Creates the instance admin, an "OpenSmith Acceptance" project and an ingest key,
then writes the ignored artifacts/qa files the existing tests/qa and Playwright
suites expect:
  * artifacts/qa/admin-creds.json        {email, password}
  * artifacts/qa/acceptance-project.json {project_id, project_slug, key_id, key_full, ...}

Environment (defaults are CI-only throwaway values; set in the workflow):
  OPENSMITH_ADMIN_EMAIL, OPENSMITH_ADMIN_PASSWORD, OPENSMITH_ADMIN_NAME,
  OPENSMITH_ORGANIZATION_NAME, OPENSMITH_WEB_URL, OPENSMITH_API_URL

No secret is printed: only the key prefix / id and project id.
Requires: requests (installed via backend/requirements-dev.txt in the CI job).
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT / "artifacts" / "qa"
EMAIL = os.environ.get("OPENSMITH_ADMIN_EMAIL", "ci-admin@opensmith.local")
PASSWORD = os.environ.get("OPENSMITH_ADMIN_PASSWORD", "Ci-OpenSmith-Admin-9f3!Qz7")
NAME = os.environ.get("OPENSMITH_ADMIN_NAME", "OpenSmith CI Admin")
ORG = os.environ.get("OPENSMITH_ORGANIZATION_NAME", "OpenSmith CI Org")
WEB_URL = (os.environ.get("OPENSMITH_WEB_URL") or "http://127.0.0.1:18080").rstrip("/")
API_URL = (os.environ.get("OPENSMITH_API_URL") or "http://127.0.0.1:18000/api/v1").rstrip("/")
PROJECT_NAME = "OpenSmith Acceptance"
KEY_NAME = "Acceptance ingest key"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def main() -> int:
    QA.mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    s.headers.update({"Accept": "application/json"})

    # Wait until the API reports ready.
    deadline = time.time() + 180
    last = None
    while time.time() < deadline:
        try:
            r = s.get(f"{API_URL}/ready", timeout=5)
            if r.status_code == 200:
                break
            last = f"HTTP {r.status_code}: {r.text[:120]}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(2)
    else:
        print(f"API not ready within 180s: {last}", file=sys.stderr)
        return 1

    meta = s.get(f"{API_URL}/meta", timeout=10).json()
    if meta.get("version") != "0.1.1":
        print(f"unexpected version: {meta.get('version')}", file=sys.stderr)
        return 1

    # 1) bootstrap (or confirm already bootstrapped on a reused stack)
    if meta.get("bootstrap_required"):
        r = s.post(f"{API_URL}/auth/bootstrap", json={"email": EMAIL, "name": NAME, "password": PASSWORD, "organization_name": ORG}, timeout=30)
        if r.status_code not in (200, 201):
            print(f"bootstrap failed: {r.status_code} {r.text[:300]}", file=sys.stderr)
            return 1
        print(f"bootstrap: HTTP {r.status_code}; second attempt:", end=" ")
        r2 = s.post(f"{API_URL}/auth/bootstrap", json={"email": EMAIL, "name": NAME, "password": PASSWORD, "organization_name": ORG}, timeout=30)
        print(f"HTTP {r2.status_code} (expected 409)")
        if r2.status_code != 409:
            print("second bootstrap was not rejected with 409", file=sys.stderr)
            return 1
    else:
        print("stack already bootstrapped; logging in")

    # 2) login and CSRF
    s.cookies.clear()
    r = s.post(f"{API_URL}/auth/login", json={"email": EMAIL, "password": PASSWORD}, timeout=30)
    if r.status_code != 200:
        print(f"login failed: {r.status_code} {r.text[:300]}", file=sys.stderr)
        return 1

    def csrf() -> str:
        tok = s.cookies.get("opensmith_csrf")
        if not tok:
            # Some flows rotate the CSRF cookie on /auth/me; refresh then retry.
            s.get(f"{API_URL}/auth/me", timeout=15)
            tok = s.cookies.get("opensmith_csrf")
        return tok or ""

    def post(path: str, payload: dict, expect=(200, 201)):
        h = {"X-CSRF-Token": csrf()}
        r = s.post(f"{API_URL}{path}", json=payload, headers=h, timeout=30)
        if r.status_code not in expect:
            raise RuntimeError(f"POST {path} -> {r.status_code}: {r.text[:300]}")
        return r.json()

    me = s.get(f"{API_URL}/auth/me", timeout=15).json()
    email_in_db = me.get("user", me).get("email")
    if email_in_db != EMAIL:
        print(f"logged-in user {email_in_db!r} != expected {EMAIL!r}", file=sys.stderr)
        return 1

    # 3) project (reuse if present on a reused stack)
    projects = s.get(f"{API_URL}/projects", timeout=15).json()
    items = projects.get("items", projects) if isinstance(projects, dict) else projects
    proj = next((p for p in items if p.get("name") == PROJECT_NAME), None)
    if proj is None:
        proj = post("/projects", {"name": PROJECT_NAME, "description": "CI acceptance project created via the public API."})["project"]
    pid = proj["id"]

    # 4) ingest key (only the one-time full key is stored in ignored artifacts)
    key_resp = post(f"/projects/{pid}/api-keys", {"name": KEY_NAME, "scopes": ["ingest"]})
    key_meta = key_resp.get("api_key") or {}
    full_key = key_resp.get("key") or key_resp.get("full_key")
    if not full_key or not key_meta.get("id"):
        print(f"unexpected key response keys: {list(key_resp)}", file=sys.stderr)
        return 1

    # admin-creds.json is read by tests/e2e/specs/acceptance.spec.ts and tests/qa/common.py
    (QA / "admin-creds.json").write_text(json.dumps({"email": EMAIL, "password": PASSWORD, "name": NAME, "generated_at": utcnow()}, indent=2) + "\n", encoding="utf-8")
    state = {
        "bootstrapped_at": utcnow(),
        "admin_email": EMAIL,
        "admin_name": NAME,
        "organization_name": ORG,
        "project_id": pid,
        "project_name": proj.get("name"),
        "project_slug": proj.get("slug"),
        "key_id": key_meta["id"],
        "key_prefix": key_meta.get("prefix"),
        "key_last4": key_meta.get("last4"),
        "key_full": full_key,
        "source": "scripts/supply-chain/ci-bootstrap.py (API bootstrap; not browser UI bootstrap)",
    }
    (QA / "acceptance-project.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.chmod(QA / "acceptance-project.json", 0o600)
    os.chmod(QA / "admin-creds.json", 0o600)
    print(f"bootstrap OK: project={pid} key_id={key_meta['id']} prefix={key_meta.get('prefix')} (full key only in ignored artifacts/qa/acceptance-project.json)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
