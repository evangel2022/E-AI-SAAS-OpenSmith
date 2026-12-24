"""OpenSmith v0.1.1 — live backend security-hardening verification.

Independent, NON-DESTRUCTIVE verification against the real running stack
(API + PostgreSQL + worker), covering the v0.1.1 backend hardening:

* shared PostgreSQL-backed login throttling (10 default failures -> 429
  ``login_throttled`` + ``Retry-After``; correct password also throttled;
  other accounts unaffected; successful login clears the bucket);
* optional API restart persistence (``--restart-api`` restarts only the
  compose ``api`` service, then proves the 429 still holds via the DB);
* ``X-RateLimit-*`` headers on ingestion / query / export endpoints (the
  per-key and per-user 429 thresholds are covered exhaustively by
  ``backend/tests/test_security_hardening.py`` because their defaults are far
  above what a live script should spend);
* audit trail: actions recorded through real API calls, owner/admin/member/
  non-member visibility, pagination/filtering, and no secrets in the trail;
* expanded redaction: DB URL / DSN / JWT / bearer / secret-key + PII fields are
  ``[REDACTED]`` while ``token_usage`` and token-count fields are intact,
  including raw-row inspection in PostgreSQL;
* schema evidence: Alembic head ``0002_security_hardening`` and the
  ``rate_limit_buckets`` / ``audit_events`` tables.

It never resets or truncates data and never touches other projects. It creates
one dedicated project, one API key (rotated + revoked), and four dedicated
users with unique emails. There are no delete endpoints for projects/users, so
those dedicated fixtures remain (the project's data is deleted at the end via
the normal API). No passwords or full API keys are written to the artifact.

Usage (host; needs the QA venv with ``requests`` and Docker Compose access):

    tests/qa/.venv/Scripts/python.exe tests/v011/security_hardening.py

Options:
    --restart-api   restart the compose ``api`` service mid-run to prove
                    throttling survives an API restart (default: DB evidence
                    only; the shared stack is not restarted unless asked).
    --restart-service NAME   compose service to restart (default ``api``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QA_DIR = ROOT / "tests" / "qa"
if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))

from common import (  # noqa: E402
    API_URL,
    DOTENV,
    Http,
    admin_creds,
    admin_login,
    compose,
    hexid,
    iso,
    pg_query,
    pg_scalar,
    utcnow,
    wait_for,
    wait_ready,
)

OUT_DIR = ROOT / "artifacts" / "v0.1.1" / "security"
STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

_HEX_RE = re.compile(r"^[0-9a-f]{16,64}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F-]{32,36}$")
_EMAIL_RE = re.compile(r"^[a-z0-9._+-]+@[a-z0-9.-]+$")
_ACTION_RE = re.compile(r"^[a-z0-9_]{1,64}$")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name) or DOTENV.get(name) or str(default)
    try:
        return int(float(raw))
    except ValueError:
        return default


def _sql_str(value: str) -> str:
    """Only allow simple generated identifiers in ad-hoc SQL evidence queries."""

    if not (_HEX_RE.match(value) or _UUID_RE.match(value) or _EMAIL_RE.match(value)):
        raise ValueError(f"unsafe identifier for evidence SQL: {value!r}")
    return value.replace("'", "''")


def _resp_meta(resp) -> dict:
    return {
        "status": resp.status,
        "x-ratelimit-limit": resp.header("x-ratelimit-limit"),
        "x-ratelimit-remaining": resp.header("x-ratelimit-remaining"),
        "x-ratelimit-reset": resp.header("x-ratelimit-reset"),
        "retry-after": resp.header("retry-after"),
    }


def _check_ratelimit_headers(resp, label: str, *, retry_after: bool = False) -> dict:
    limit = resp.header("x-ratelimit-limit")
    remaining = resp.header("x-ratelimit-remaining")
    reset = resp.header("x-ratelimit-reset")
    assert limit and int(limit) >= 1, f"{label}: missing/invalid X-RateLimit-Limit ({limit!r})"
    assert remaining is not None and int(remaining) >= 0, f"{label}: missing/invalid X-RateLimit-Remaining"
    assert reset and int(reset) > 0, f"{label}: missing/invalid X-RateLimit-Reset"
    if retry_after:
        ra = resp.header("retry-after")
        assert ra and int(ra) >= 1, f"{label}: missing/invalid Retry-After ({ra!r})"
    return _resp_meta(resp)


class Verifier:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.evidence: dict = {
            "stamp": STAMP,
            "api_url": API_URL,
            "checks": [],
            "started_at": iso(),
            "left_behind": {},
            "secrets_never_written": True,
        }
        self.failed = False

    # -- reporting ---------------------------------------------------------
    def ok(self, name: str, detail: str = "") -> None:
        self.evidence["checks"].append({"name": name, "ok": True, "detail": detail[:600]})
        print(f"PASS  {name}" + (f"  [{detail[:180]}]" if detail else ""))

    def fail(self, name: str, detail: str) -> None:
        self.evidence["checks"].append({"name": name, "ok": False, "detail": detail[:600]})
        print(f"FAIL  {name}  [{detail[:300]}]")

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if not condition:
            self.fail(name, detail or "condition false")
            raise AssertionError(f"{name}: {detail}")
        self.ok(name, detail)

    # -- artifact ----------------------------------------------------------
    def write(self) -> Path:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        self.evidence["finished_at"] = iso()
        self.evidence["ok"] = not self.failed
        payload = json.dumps(self.evidence, indent=2, ensure_ascii=False, default=str)
        (OUT_DIR / f"live-security-hardening-{STAMP}.json").write_text(payload, encoding="utf-8")
        latest = OUT_DIR / "live-security-hardening.json"
        latest.write_text(payload, encoding="utf-8")
        return latest


# ---------------------------------------------------------------------------
# verification sections
# ---------------------------------------------------------------------------


def _preflight(v: Verifier) -> None:
    health = Http().raw("GET", "/health")
    v.check("health 200", health.status == 200, f"status={health.status}")
    version = (health.body or {}).get("version") if isinstance(health.body, dict) else None
    v.check(
        "API version is 0.1.1",
        version == "0.1.1",
        f"version={version!r} (rebuild/restart the API to 0.1.1 before running)",
    )
    v.evidence["api_version"] = version

    tables = {
        row["table_name"]
        for row in pg_query(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
    }
    v.check(
        "schema has rate_limit_buckets + audit_events",
        {"rate_limit_buckets", "audit_events"} <= tables,
        f"missing={sorted({'rate_limit_buckets', 'audit_events'} - tables)}",
    )
    head = pg_scalar("SELECT version_num FROM alembic_version")
    v.check("DB at alembic head 0002_security_hardening", head == "0002_security_hardening", f"alembic_version={head!r}")
    v.evidence["db"] = {"alembic_version": head, "tables_present": sorted(tables & {"rate_limit_buckets", "audit_events"})}


def _create_fixtures(v: Verifier, admin: Http, admin_email: str, admin_password: str) -> dict:
    suffix = STAMP.lower()
    me = admin.get("/auth/me")
    orgs = me.get("memberships") or []
    org = next((m for m in orgs if m.get("role") in ("owner", "admin")), None)
    assert org is not None, "admin user has no owner/admin membership"
    org_id = org["organization_id"]
    admin_user_id = me["user"]["id"]

    project = admin.post(
        "/projects",
        {"name": f"V011 Security Live {STAMP}", "description": "Dedicated v0.1.1 live security-hardening verification project"},
    )["project"]
    pid = project["id"]

    key_resp = admin.post(
        f"/projects/{pid}/api-keys", {"name": "v011-sec-live-key", "scopes": ["ingest"]}
    )
    full_key = key_resp["key"]
    key_meta = key_resp["api_key"]
    key_id = key_meta["id"]

    users = {
        "throttle": {
            "email": f"v011-sec-{suffix}-throttle@opensmith.local",
            "password": f"V011-Throttle-{STAMP}!9",
            "role": "member",
            "name": "V011 Security Throttle",
        },
        "reset": {
            "email": f"v011-sec-{suffix}-reset@opensmith.local",
            "password": f"V011-Reset-{STAMP}!9",
            "role": "member",
            "name": "V011 Security Reset",
        },
        "member": {
            "email": f"v011-sec-{suffix}-member@opensmith.local",
            "password": f"V011-Member-{STAMP}!9",
            "role": "member",
            "name": "V011 Security Member",
        },
        "orgadmin": {
            "email": f"v011-sec-{suffix}-orgadmin@opensmith.local",
            "password": f"V011-OrgAdmin-{STAMP}!9",
            "role": "admin",
            "name": "V011 Security Org Admin",
        },
    }
    for user in users.values():
        resp = admin.post(
            "/admin/users",
            {
                "email": user["email"],
                "name": user["name"],
                "password": user["password"],
                "role": user["role"],
                "organization_id": org_id,
            },
        )
        user["id"] = resp["user"]["id"]
    new_orgadmin_password = f"V011-OrgAdmin-New-{STAMP}!9"
    users["orgadmin"]["new_password"] = new_orgadmin_password

    v.ok(
        "dedicated fixtures created",
        f"project={pid} key={key_meta['prefix']}…{key_meta['last4']} users=4 org={org_id}",
    )
    v.evidence["fixtures"] = {
        "project_id": pid,
        "project_slug": project["slug"],
        "key_id": key_id,
        "key_prefix": key_meta["prefix"],
        "key_last4": key_meta["last4"],
        "users": {
            role: {"email": u["email"], "user_id": u["id"], "role": u["role"]}
            for role, u in users.items()
        },
        "org_id": org_id,
        "admin_user_id": admin_user_id,
    }
    v.evidence["left_behind"] = {
        "project": f"V011 Security Live {STAMP} ({pid}) — data deleted at the end; project row remains (no project-delete endpoint)",
        "users": [u["email"] for u in users.values()],
        "api_keys": "rotated then revoked; no active dedicated key remains",
    }
    return {
        "org_id": org_id,
        "admin_user_id": admin_user_id,
        "project": project,
        "pid": pid,
        "key_id": key_id,
        "key_meta": key_meta,
        "full_key": full_key,
        "users": users,
        "admin_email": admin_email,
        "admin_password": admin_password,
    }


def _redaction_live(v: Verifier, admin: Http, fx: dict) -> dict:
    pid = fx["pid"]
    full_key = fx["full_key"]
    run_id = hexid(16)
    trace_id = hexid(16)
    api = Http(bearer=full_key)
    now = iso()

    db_url = "postgresql://svc:LiveDbPassw0rd!@db.internal:5432/opensmith"
    dsn = "postgres://svc:LiveDbPassw0rd!@db.internal/opensmith"
    jwt = "eyJhbGciOiJIUzI1NiJ9.live-payload.live-signature"
    bearer = "Bearer live-bearer-secret-value"
    secret_key = "live-signing-secret-value"
    email = f"live-pii-{STAMP.lower()}@example.com"
    phone = "+1-555-0188"
    address = "42 Live PII Lane"
    national_id = "NAT-LIVE-998877"
    dob = "1988-08-08"
    iban = "DE89370400440532013000"
    bank_account = "0099887766"
    ssn = "111-22-3333"
    body = {
        "id": run_id,
        "trace_id": trace_id,
        "name": "v011.sec.redaction.live",
        "run_type": "custom",
        "status": "succeeded",
        "start_time": now,
        "end_time": iso(),
        "inputs": {
            "database_url": db_url,
            "connection_string": "Server=db;User Id=svc;Password=LiveDbPassw0rd!",
            "dsn": dsn,
            "jwt": jwt,
            "bearer": bearer,
            "proxy-authorization": "Basic bGl2ZTpwcm94eQ==",
            "x-api-key": "sk-live-e2e-key-value",
            "api-key": "sk-live-e2e-key-value-2",
            "secret_key": secret_key,
            "email": email,
            "phone": phone,
            "phone_number": "+1-555-0189",
            "address": address,
            "ssn": ssn,
            "national_id": national_id,
            "date_of_birth": dob,
            "iban": iban,
            "bank_account": bank_account,
            "safe": "keep-me-live",
            "token_usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13},
            "nested": {"email": f"nested-{email}", "ok": True},
        },
        "outputs": {"ssn": "999-88-7777", "answer": "visible-live"},
        "metadata": {
            "email": f"meta-{email}",
            "tokens": 12,
            "token_count": 3,
            "total_tokens": 12,
            "prompt_tokens": 7,
            "completion_tokens": 5,
            "max_tokens": 100,
            "token_usage": {"input_tokens": 9, "total_tokens": 13},
            "keep": "yes-live",
        },
        "events": [
            {
                "event_id": f"v011-sec-live-{STAMP}-evt-1",
                "name": "step",
                "attributes": {
                    "email": f"event-{email}",
                    "authorization": "Bearer event-live-secret",
                    "safe": "evt-ok",
                    "token_usage": {"input_tokens": 3},
                },
            }
        ],
        "token_usage": {"input_tokens": 9, "output_tokens": 4},
    }
    resp = api.raw("POST", "/runs", json_body=body)
    v.check("redaction run accepted (202)", resp.status == 202, f"status={resp.status} body={resp.text[:160]}")
    ingest_headers = _check_ratelimit_headers(resp, "ingest")
    v.evidence["rate_limit_headers"] = {"ingest": ingest_headers}

    def _persisted():
        r = admin.raw("GET", f"/runs/{run_id}?project_id={pid}")
        if r.status != 200:
            return None
        run = (r.body or {}).get("run") or {}
        return run if run.get("status") == "succeeded" else None

    run = wait_for(_persisted, timeout=90, desc=f"run {run_id} persisted + succeeded")
    inp = run["inputs"]
    expected_redacted = [
        "database_url", "connection_string", "dsn", "jwt", "bearer", "proxy-authorization",
        "x-api-key", "api-key", "secret_key", "email", "phone", "phone_number", "address",
        "ssn", "national_id", "date_of_birth", "iban", "bank_account",
    ]
    bad = [k for k in expected_redacted if inp.get(k) != "[REDACTED]"]
    v.check("new sensitive/PII keys redacted", not bad, f"not redacted={bad}")
    v.check("nested PII redacted", inp["nested"]["email"] == "[REDACTED]" and inp["nested"]["ok"] is True)
    v.check("safe values preserved", inp["safe"] == "keep-me-live" and run["outputs"]["answer"] == "visible-live")
    v.check("inputs token_usage keys untouched", inp["token_usage"] == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13})
    meta = run["metadata"]
    v.check("metadata email redacted + keep preserved", meta["email"] == "[REDACTED]" and meta["keep"] == "yes-live")
    token_intact = all(
        meta[k] == body["metadata"][k]
        for k in ("tokens", "token_count", "total_tokens", "prompt_tokens", "completion_tokens", "max_tokens")
    )
    v.check("metadata token-count fields untouched", token_intact, f"metadata={meta}")
    v.check("metadata token_usage untouched", meta["token_usage"] == {"input_tokens": 9, "total_tokens": 13})
    attrs = run["events"][0]["attributes"]
    v.check("event attrs redacted + token_usage kept", attrs["email"] == "[REDACTED]" and attrs["authorization"] == "[REDACTED]" and attrs["safe"] == "evt-ok" and attrs["token_usage"] == {"input_tokens": 3})
    tu = run["token_usage"]
    v.check("run-level token_usage intact", tu["input_tokens"] == 9 and tu["output_tokens"] == 4 and tu["total_tokens"] == 13, f"token_usage={tu}")

    # Raw-row inspection: nothing sensitive survived in runs / ingestion_jobs.
    rows = pg_query(
        f"SELECT inputs::text AS inputs, outputs::text AS outputs, metadata::text AS metadata, events::text AS events "
        f"FROM runs WHERE project_id = '{_sql_str(pid)}' AND id = '{_sql_str(run_id)}'"
    )
    v.check("run row found in PostgreSQL", len(rows) == 1, f"rows={len(rows)}")
    row_text = json.dumps(rows[0]) if rows else ""
    raw_secrets = [
        db_url, dsn, jwt, bearer, secret_key, email, phone, address, national_id, dob, iban,
        bank_account, ssn, "LiveDbPassw0rd!", "sk-live-e2e-key-value", "bGl2ZTpwcm94eQ==",
        "event-live-secret", "nested-" + email, "meta-" + email, "event-" + email, "999-88-7777",
    ]
    leaked = [s for s in raw_secrets if s in row_text]
    v.check("no raw secret/PII values in runs row", not leaked, f"leaked={[s[:16] for s in leaked]}")
    jobs = pg_query(
        f"SELECT count(*) AS n, count(*) FILTER (WHERE payload = '{{}}'::jsonb) AS cleared "
        f"FROM ingestion_jobs WHERE project_id = '{_sql_str(pid)}' AND run_id = '{_sql_str(run_id)}'"
    )
    if jobs:
        n = int(jobs[0]["n"]); cleared = int(jobs[0]["cleared"])
        v.check("ingestion job payload cleared after processing", n >= 1 and cleared == n, f"jobs={n} cleared={cleared}")

    # Export reflects the redaction markers and never leaks the raw values.
    exp = admin.raw("GET", f"/projects/{pid}/export")
    v.check("export 200", exp.status == 200, f"status={exp.status}")
    export_headers = _check_ratelimit_headers(exp, "export")
    v.evidence["rate_limit_headers"]["export"] = export_headers
    exp_text = exp.text
    v.check("export contains [REDACTED] markers", "[REDACTED]" in exp_text and run_id in exp_text)
    exp_leaked = [s for s in raw_secrets if s in exp_text]
    v.check("export has no raw secret/PII", not exp_leaked, f"leaked={[s[:16] for s in exp_leaked]}")

    v.evidence["redaction"] = {
        "run_id": run_id,
        "trace_id": trace_id,
        "redacted_keys_checked": len(expected_redacted),
        "token_usage_preserved": tu,
        "run_row_leaks": leaked,
        "export_leaks": exp_leaked,
    }
    return {"run_id": run_id, "trace_id": trace_id, "raw_secrets": raw_secrets}


def _mutation_and_audit_fixtures(v: Verifier, admin: Http, fx: dict, red: dict) -> dict:
    pid = fx["pid"]
    key_id = fx["key_id"]
    full_key = fx["full_key"]
    api = Http(bearer=full_key)

    upd = admin.patch(f"/projects/{pid}", json_body={"name": f"V011 Security Live {STAMP} (updated)"})
    assert upd["project"]["name"].endswith("(updated)")
    v.ok("project_update live")

    fb = api.raw("POST", "/feedback", json_body={"run_id": red["run_id"], "key": "quality", "score": 1, "comment": "live hardening"})
    v.check("feedback created via API key (201)", fb.status == 201, f"status={fb.status} body={fb.text[:160]}")
    fb_id = fb.body["feedback"]["id"]
    deleted = admin.raw("DELETE", f"/feedback/{fb_id}?project_id={pid}")
    v.check("feedback deleted (204)", deleted.status == 204, f"status={deleted.status}")
    v.ok("feedback_delete live", f"feedback_id={fb_id}")

    rotated = admin.post(f"/projects/{pid}/api-keys/{key_id}/rotate", json_body={"name": "v011-sec-live-key-rotated"})
    new_full_key = rotated["key"]
    new_key_id = rotated["api_key"]["id"]
    rev = admin.delete(f"/projects/{pid}/api-keys/{new_key_id}")
    v.check("API key rotated + new key revoked", rev["api_key"]["status"] == "revoked")
    v.ok("api_key_rotate + api_key_revoke live", f"rotated_from={key_id} new={new_key_id}")
    return {"fb_id": fb_id, "new_full_key": new_full_key, "new_key_id": new_key_id}


def _login_throttle_live(v: Verifier, admin: Http, admin_email: str, admin_password: str, fx: dict) -> dict:
    max_attempts = _env_int("OPENSMITH_LOGIN_MAX_ATTEMPTS", 10)
    window = _env_int("OPENSMITH_LOGIN_WINDOW_SECONDS", 300)
    users = fx["users"]
    th_email = users["throttle"]["email"]
    th_pw = users["throttle"]["password"]
    v.evidence["effective_login_policy"] = {"max_attempts": max_attempts, "window_seconds": window}

    client = Http()
    codes: list[int] = []
    for i in range(max_attempts):
        r = client.raw("POST", "/auth/login", json_body={"email": th_email, "password": f"wrong-live-{i}"})
        codes.append(r.status)
    v.check(
        f"{max_attempts} failed logins -> 401",
        codes == [401] * max_attempts,
        f"codes={codes}",
    )
    blocked = client.raw("POST", "/auth/login", json_body={"email": th_email, "password": f"wrong-live-{max_attempts}"})
    v.check(
        f"attempt {max_attempts + 1} -> 429 login_throttled",
        blocked.status == 429 and (blocked.body or {}).get("error", {}).get("code") == "login_throttled",
        f"status={blocked.status} body={blocked.text[:180]}",
    )
    ra = blocked.header("retry-after")
    v.check("Retry-After present in 1..window", bool(ra) and 1 <= int(ra) <= max(1, window), f"Retry-After={ra} window={window}")
    throttle_headers = _resp_meta(blocked)
    v.check(
        "429 carries X-RateLimit-* accounting headers",
        blocked.header("x-ratelimit-limit") == str(max_attempts)
        and blocked.header("x-ratelimit-remaining") == "0"
        and bool(blocked.header("x-ratelimit-reset")),
        f"limit={blocked.header('x-ratelimit-limit')} remaining={blocked.header('x-ratelimit-remaining')}",
    )
    correct = client.raw("POST", "/auth/login", json_body={"email": th_email, "password": th_pw})
    v.check(
        "correct password is also throttled while window active",
        correct.status == 429 and (correct.body or {}).get("error", {}).get("code") == "login_throttled",
        f"status={correct.status}",
    )

    # Other accounts from the same client IP are unaffected.
    other = Http()
    other_admin = other.raw("POST", "/auth/login", json_body={"email": admin_email, "password": admin_password})
    v.check("unrelated account login still 200", other_admin.status == 200, f"status={other_admin.status}")

    # DB evidence: one hashed login bucket >= max_attempts+2, no plaintext email.
    rows = pg_query("SELECT bucket_key, count, window_start FROM rate_limit_buckets WHERE bucket_key LIKE 'login:%'")
    email_hash = hashlib.sha256(th_email.encode("utf-8")).hexdigest()[:32]
    matches = [r for r in rows if email_hash in r["bucket_key"]]
    counts = [int(r["count"]) for r in matches]
    v.check(
        "login bucket persisted in PostgreSQL (hashed email, no plaintext)",
        len(matches) == 1 and counts[0] >= max_attempts + 2 and all(th_email not in r["bucket_key"] for r in rows),
        f"matches={len(matches)} count={counts} email_in_key={any(th_email in r['bucket_key'] for r in rows)}",
    )
    v.evidence["login_throttle"] = {
        "email": th_email,
        "failures_401": max_attempts,
        "throttled_status": blocked.status,
        "throttled_code": "login_throttled",
        "retry_after": int(ra) if ra else None,
        "headers": throttle_headers,
        "db_bucket_count": counts[0] if counts else None,
        "db_bucket_key_hashed": True,
        "unrelated_login_status": other_admin.status,
    }

    # Optional real restart: restart only the compose api service, then prove
    # the DB-backed 429 still holds and the counter keeps incrementing.
    v.evidence["restart"] = {"requested": bool(v.args.restart_api), "checked": False}
    if v.args.restart_api:
        before = counts[0] if counts else 0
        rc, out, err = compose("restart", v.args.restart_service, timeout=180)
        v.check(f"compose restart {v.args.restart_service} succeeded", rc == 0, f"rc={rc} err={err.strip()[:160]}")
        ready = wait_ready(timeout=180)
        v.check("API ready after restart", ready.get("status") in ("ok", "ready"), f"status={ready.get('status')}")
        after_restart = Http().raw("POST", "/auth/login", json_body={"email": th_email, "password": th_pw})
        v.check(
            "429 still enforced after API restart (DB-backed)",
            after_restart.status == 429 and (after_restart.body or {}).get("error", {}).get("code") == "login_throttled",
            f"status={after_restart.status}",
        )
        new_counts = [
            int(r["count"])
            for r in pg_query("SELECT bucket_key, count FROM rate_limit_buckets WHERE bucket_key LIKE 'login:%'")
            if email_hash in r["bucket_key"]
        ]
        v.check(
            "counter continues after restart (no reset to zero)",
            bool(new_counts) and new_counts[0] == before + 1,
            f"before={before} after={new_counts}",
        )
        v.evidence["restart"] = {
            "requested": True,
            "checked": True,
            "service": v.args.restart_service,
            "status_after_restart": after_restart.status,
            "bucket_count_before": before,
            "bucket_count_after": new_counts[0] if new_counts else None,
        }

    # Successful login resets the bucket, and repeated success never throttles.
    reset_email = users["reset"]["email"]
    reset_pw = users["reset"]["password"]
    rc = Http()
    for i in range(max_attempts - 1):
        r = rc.raw("POST", "/auth/login", json_body={"email": reset_email, "password": f"wrong-reset-{i}"})
        assert r.status == 401, r.status
    success = rc.raw("POST", "/auth/login", json_body={"email": reset_email, "password": reset_pw})
    v.check("successful login after failures -> 200", success.status == 200, f"status={success.status} body={success.text[:120]}")
    reset_hash = hashlib.sha256(reset_email.encode("utf-8")).hexdigest()[:32]
    reset_buckets = [
        r for r in pg_query("SELECT bucket_key, count FROM rate_limit_buckets WHERE bucket_key LIKE 'login:%'")
        if reset_hash in r["bucket_key"]
    ]
    v.check("successful login cleared its failure bucket", reset_buckets == [], f"buckets={reset_buckets}")
    for i in range(max_attempts):
        r = rc.raw("POST", "/auth/login", json_body={"email": reset_email, "password": f"wrong-again-{i}"})
        assert r.status == 401, (i, r.status)
    again = rc.raw("POST", "/auth/login", json_body={"email": reset_email, "password": "wrong-again-final"})
    v.check("after reset, threshold applies again (429)", again.status == 429 and (again.body or {}).get("error", {}).get("code") == "login_throttled", f"status={again.status}")

    # Repeated *successful* logins must not throttle: reset user's bucket is
    # currently throttled, so verify with a dedicated fresh client + the org
    # admin after clearing? No: use the member user (successful logins only).
    member_email = users["member"]["email"]
    member_pw = users["member"]["password"]
    repeated = Http()
    repeated_codes = []
    for _ in range(12):
        r = repeated.raw("POST", "/auth/login", json_body={"email": member_email, "password": member_pw})
        repeated_codes.append(r.status)
    v.check("12 repeated successful logins are never throttled", repeated_codes == [200] * 12, f"codes={repeated_codes}")
    v.evidence["login_success_reset"] = {
        "reset_user": reset_email,
        "success_after_failures": success.status,
        "bucket_cleared": reset_buckets == [],
        "repeated_success_codes": repeated_codes,
    }
    return {"throttle_email": th_email, "reset_email": reset_email}


def _audit_live(v: Verifier, admin: Http, fx: dict, red: dict, mut: dict, logins: dict) -> None:
    org_id = fx["org_id"]
    users = fx["users"]
    pid = fx["pid"]
    path = f"/organizations/{org_id}/audit-events"

    # -- role matrix --------------------------------------------------------
    owner_r = admin.raw("GET", path, params={"limit": 200})
    v.check("owner can read audit events (200)", owner_r.status == 200, f"status={owner_r.status}")
    owner_body = owner_r.body
    v.check(
        "audit response shape (items/limit/offset/total/has_more)",
        set(owner_body) == {"items", "limit", "offset", "total", "has_more"},
        f"keys={sorted(owner_body)}",
    )
    items = owner_body["items"]
    ids = [i["id"] for i in items]
    v.check("audit items newest first", ids == sorted(ids, reverse=True), f"first_ids={ids[:5]}")

    member_http = Http()
    member_http.post("/auth/login", json_body={"email": users["member"]["email"], "password": users["member"]["password"]})
    member_http.refresh_csrf()
    member_r = member_http.raw("GET", path)
    v.check(
        "member gets 403 forbidden for audit events",
        member_r.status == 403 and (member_r.body or {}).get("error", {}).get("code") == "forbidden",
        f"status={member_r.status} body={member_r.text[:140]}",
    )
    logout = member_http.raw("POST", "/auth/logout")
    v.check("member logout 204 (audited)", logout.status == 204, f"status={logout.status}")

    orgadmin_http = Http()
    orgadmin_http.post("/auth/login", json_body={"email": users["orgadmin"]["email"], "password": users["orgadmin"]["password"]})
    orgadmin_http.refresh_csrf()
    orgadmin_r = orgadmin_http.raw("GET", path)
    v.check("org admin (role=admin) can read audit events (200)", orgadmin_r.status == 200, f"status={orgadmin_r.status}")

    random_org = str(uuid.uuid4())
    other_r = admin.raw("GET", f"/organizations/{random_org}/audit-events")
    v.check(
        "non-member/other org gets 404 (no existence leak)",
        other_r.status == 404 and (other_r.body or {}).get("error", {}).get("code") == "organization_not_found",
        f"status={other_r.status} body={other_r.text[:140]}",
    )
    v.ok("audit role matrix: owner 200, org-admin 200, member 403, other org 404")

    # -- password change (dedicated org admin) + audit ---------------------
    changed = orgadmin_http.raw(
        "POST",
        "/auth/change-password",
        json_body={"current_password": users["orgadmin"]["password"], "new_password": users["orgadmin"]["new_password"]},
    )
    v.check("dedicated org-admin password change 204", changed.status == 204, f"status={changed.status} body={changed.text[:140]}")
    new_login = Http().raw(
        "POST", "/auth/login", json_body={"email": users["orgadmin"]["email"], "password": users["orgadmin"]["new_password"]}
    )
    v.check("login works with changed password", new_login.status == 200, f"status={new_login.status}")
    old_login = Http().raw(
        "POST", "/auth/login", json_body={"email": users["orgadmin"]["email"], "password": users["orgadmin"]["password"]}
    )
    v.check("old password rejected after change (401)", old_login.status == 401, f"status={old_login.status}")

    # -- project data delete (only the dedicated project) -------------------
    data_del = admin.raw("DELETE", f"/projects/{pid}/data", params={"confirm": fx["project"]["slug"]})
    v.check("dedicated project data delete 200", data_del.status == 200, f"status={data_del.status} body={data_del.text[:140]}")
    deleted_runs = ((data_del.body or {}).get("deleted") or {}).get("runs", 0)
    v.check("project data delete removed the redaction run", deleted_runs >= 1, f"deleted={data_del.body.get('deleted') if isinstance(data_del.body, dict) else data_del.text[:120]}")
    v.ok("project_data_delete live", f"deleted_runs={deleted_runs}")

    # -- DB-level action evidence (exact target ids; survives pagination) ---
    def a_count(action: str, extra: str = "") -> int:
        if not _ACTION_RE.match(action):
            raise ValueError(f"unsafe action name: {action!r}")
        sql = (
            "SELECT count(*) AS n FROM audit_events "
            f"WHERE organization_id = '{_sql_str(org_id)}' AND action = '{action}' {extra}"
        )
        rows = pg_query(sql)
        return int(rows[0]["n"]) if rows else 0

    wanted = {
        "project_create": f"AND target_id = '{_sql_str(pid)}'",
        "project_update": f"AND target_id = '{_sql_str(pid)}'",
        "api_key_create": f"AND target_id = '{_sql_str(fx['key_id'])}'",
        "api_key_rotate": f"AND target_id = '{_sql_str(mut['new_key_id'])}'",
        "api_key_revoke": f"AND target_id = '{_sql_str(mut['new_key_id'])}'",
        "project_data_delete": f"AND target_id = '{_sql_str(pid)}'",
        "feedback_delete": f"AND target_id = '{_sql_str(mut['fb_id'])}'",
        "password_change": f"AND target_id = '{_sql_str(users['orgadmin']['id'])}'",
        "logout": f"AND target_id = '{_sql_str(users['member']['id'])}'",
        "login_failure": f"AND metadata->>'email' = '{_sql_str(logins['throttle_email'])}'",
        "login_throttled": f"AND metadata->>'email' = '{_sql_str(logins['throttle_email'])}'",
        "login_success": f"AND target_id = '{_sql_str(users['orgadmin']['id'])}'",
    }
    for user in users.values():
        wanted.setdefault("admin_user_create", f"AND target_id IN ('{_sql_str(users['throttle']['id'])}', '{_sql_str(users['reset']['id'])}', '{_sql_str(users['member']['id'])}', '{_sql_str(users['orgadmin']['id'])}')")
    action_counts: dict[str, int] = {}
    for action, extra in wanted.items():
        n = a_count(action, extra)
        action_counts[action] = n
        v.check(f"audit has {action}", n >= 1, f"n={n} filter={extra[:70]}")
    v.evidence["audit_action_counts"] = action_counts

    # -- API filter + pagination -------------------------------------------
    filt = admin.raw("GET", path, params={"action": "login_throttled", "limit": 200})
    v.check("action filter 200", filt.status == 200, f"status={filt.status}")
    fbody = filt.body
    v.check(
        "action filter returns only matching rows",
        fbody["total"] >= 1 and all(i["action"] == "login_throttled" for i in fbody["items"]),
        f"total={fbody['total']}",
    )
    empty = admin.raw("GET", path, params={"action": "no_such_action_v011"})
    v.check("unknown action filter -> empty page", empty.status == 200 and empty.body["total"] == 0 and empty.body["items"] == [])

    # Re-read the full page after the late audit writes (logout, password
    # change, project_data_delete) so pagination is compared with a snapshot
    # taken at the same point in time.
    full = admin.raw("GET", path, params={"limit": 200})
    v.check("audit re-read after data delete 200", full.status == 200, f"status={full.status}")
    current_items = full.body["items"]
    current_ids = [i["id"] for i in current_items]
    v.check("audit still newest first after late writes", current_ids == sorted(current_ids, reverse=True))
    page1 = admin.raw("GET", path, params={"limit": 3, "offset": 0})
    page2 = admin.raw("GET", path, params={"limit": 3, "offset": 3})
    p1, p2 = page1.body, page2.body
    v.check(
        "audit pagination: limit/offset newest-first, stable total",
        p1["total"] == p2["total"] == full.body["total"]
        and len(p1["items"]) <= 3 and len(p2["items"]) <= 3
        and [i["id"] for i in p1["items"]] == current_ids[0:3]
        and [i["id"] for i in p2["items"]] == current_ids[3:6]
        and p1["has_more"] is True,
        f"total={p1['total']} p1={[i['id'] for i in p1['items']]} p2={[i['id'] for i in p2['items']]}",
    )

    # -- no secrets in the whole org audit trail ---------------------------
    audit_text = "\n".join(
        str(r.get("metadata") or "")
        for r in pg_query(
            f"SELECT metadata::text AS metadata FROM audit_events WHERE organization_id = '{_sql_str(org_id)}'"
        )
    )
    secrets = [
        fx["admin_password"],
        fx["full_key"],
        mut["new_full_key"],
        users["throttle"]["password"],
        users["reset"]["password"],
        users["member"]["password"],
        users["orgadmin"]["password"],
        users["orgadmin"]["new_password"],
        "scrypt$",
        "password_hash",
        "Bearer ",
        "LiveDbPassw0rd!",
    ]
    sessions = [
        admin.cookie("opensmith_session"),
        admin.cookie("opensmith_csrf"),
        member_http.cookie("opensmith_session"),
        orgadmin_http.cookie("opensmith_session"),
    ]
    secrets += [s for s in sessions if s]
    leaked = [s for s in secrets if s and s in audit_text]
    v.check("audit metadata contains no passwords/tokens/full keys/hashes", not leaked, f"leaked={[s[:12] for s in leaked]}")
    # Also check the API-returned page (what admins can read).
    api_leaked = [s for s in secrets if s and s in json.dumps(current_items)]
    v.check("audit API response contains no secrets", not api_leaked, f"leaked={[s[:12] for s in api_leaked]}")
    v.evidence["audit"] = {
        "org_id": org_id,
        "total_org_events_at_check": owner_body["total"],
        "total_after_data_delete": page1.body["total"],
        "action_filter_total": fbody["total"],
        "newest_first": True,
        "role_matrix": {"owner": 200, "org_admin": 200, "member": 403, "other_org": 404},
        "secrets_checked": len([s for s in secrets if s]),
        "secrets_leaked": len(leaked) + len(api_leaked),
        "sample_actions": sorted({i["action"] for i in current_items}),
    }


def _rate_limit_headers_live(v: Verifier, admin: Http, fx: dict) -> None:
    pid = fx["pid"]
    dash = admin.raw("GET", f"/dashboard?project_id={pid}")
    v.check("dashboard 200", dash.status == 200, f"status={dash.status}")
    dh = _check_ratelimit_headers(dash, "query")
    v.evidence["rate_limit_headers"] = {**v.evidence.get("rate_limit_headers", {}), "query": dh}
    audit = admin.raw("GET", f"/organizations/{fx['org_id']}/audit-events", params={"limit": 1})
    v.check("audit list also carries query quota headers", audit.status == 200 and bool(audit.header("x-ratelimit-limit")), f"status={audit.status}")
    v.ok(
        "X-RateLimit-* headers present on ingest/query/export/audit endpoints",
        f"ingest={v.evidence['rate_limit_headers'].get('ingest', {}).get('x-ratelimit-limit')} "
        f"query={dh.get('x-ratelimit-limit')} export={v.evidence['rate_limit_headers'].get('export', {}).get('x-ratelimit-limit')}",
    )
    v.evidence["rate_limit_headers"]["audit"] = _resp_meta(audit)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenSmith v0.1.1 live security-hardening verification")
    parser.add_argument("--restart-api", action="store_true", help="restart the compose api service mid-run to prove DB-backed throttling survives")
    parser.add_argument("--restart-service", default="api", help="compose service to restart (default: api)")
    args = parser.parse_args()

    v = Verifier(args)
    try:
        _preflight(v)
        admin_email, admin_password = admin_creds()
        admin = admin_login()
        v.ok("admin login (owner)")
        fx = _create_fixtures(v, admin, admin_email, admin_password)
        red = _redaction_live(v, admin, fx)
        mut = _mutation_and_audit_fixtures(v, admin, fx, red)
        logins = _login_throttle_live(v, admin, admin_email, admin_password, fx)
        _rate_limit_headers_live(v, admin, fx)
        _audit_live(v, admin, fx, red, mut, logins)
    except Exception as exc:  # noqa: BLE001
        v.failed = True
        v.evidence["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        v.evidence["traceback"] = traceback.format_exc()[-3000:]
        print(f"\nFAILED: {type(exc).__name__}: {exc}")
    path = v.write()
    print(f"\nartifact: {path}")
    print("RESULT:", "PASS" if not v.failed else "FAIL")
    return 0 if not v.failed else 1


if __name__ == "__main__":
    sys.exit(main())
