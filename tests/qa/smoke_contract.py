"""OpenSmith v0.1.1 — API contract / auth / project / key lifecycle smoke suite.

Independent QA (does not import product code). Talks to the real Compose stack.
Outputs artifacts/qa/smoke.json and artifacts/qa/smoke.log.

Usage: tests/qa/.venv/Scripts/python.exe tests/qa/smoke_contract.py
"""
from __future__ import annotations

import sys
import time
import uuid
from datetime import datetime, timezone

from common import (
    API_URL, WEB_URL, ApiError, Ctx, Http, admin_creds, admin_login, hexid, iso, meta, ready, run_id,
    utcnow, wait_for, write_artifact,
)
from results import Recorder


def main() -> int:
    rec = Recorder("smoke")
    email, password = admin_creds()
    run_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # ------------------------------------------------------------------ public
    with rec.case("P01", "GET /health returns 200 with version + time") as ev:
        h = Http(timeout=10)
        r = h.raw("GET", "/health")
        ev.append(f"status={r.status}")
        assert r.status == 200, f"expected 200 got {r.status}: {r.text[:200]}"
        assert r.body.get("version"), f"no version in {r.text[:200]}"
        ev.append(f"version={r.body.get('version')} time={r.body.get('time')}")

    with rec.case("P02", "GET /ready reports DB/migrations/worker healthy") as ev:
        r = Http(timeout=10).raw("GET", "/ready")
        ev.append(f"status={r.status} body={r.text[:300]}")
        assert r.status == 200, f"expected 200 got {r.status}: {r.text[:200]}"
        assert r.body.get("status") in ("ready", "ok"), f"status={r.body.get('status')}"
        ev.append(f"status={r.body.get('status')}")

    with rec.case("P03", "GET /meta exposes version 0.1.1 + data_format_version 1 + OTLP endpoint") as ev:
        m = meta()
        ev.append(f"meta={m}")
        assert m.get("version") == "0.1.1", f"version={m.get('version')}"
        assert str(m.get("data_format_version")) == "1", f"data_format_version={m.get('data_format_version')}"
        assert m.get("bootstrap_required") is False, f"bootstrap_required={m.get('bootstrap_required')} (expected false on bootstrapped stack)"
        otlp = m.get("otlp") or {}
        ev.append(f"otlp={otlp}")
        assert "otlp" in m, "no otlp info in meta"

    with rec.case("P04", "Unauthenticated /auth/me -> 401 with JSON error envelope") as ev:
        r = Http().raw("GET", "/auth/me")
        ev.append(f"status={r.status} body={r.text[:200]}")
        assert r.status == 401, f"status={r.status}"
        assert isinstance(r.body, dict) and isinstance(r.body.get("error"), dict), f"bad envelope {r.text[:200]}"
        assert r.body["error"].get("code"), "missing error.code"
        assert "traceback" not in r.text.lower(), "traceback leaked"

    with rec.case("P05", "Second /auth/bootstrap after bootstrap -> 409 bootstrap_completed") as ev:
        r = Http().raw("POST", "/auth/bootstrap", json_body={
            "email": f"second-{run_tag}@qa.local", "name": "Second", "password": "SecondPass!2345", "organization_name": "SecondOrg"})
        ev.append(f"status={r.status} body={r.text[:200]}")
        assert r.status == 409, f"expected 409 got {r.status}: {r.text[:200]}"
        assert r.body.get("error", {}).get("code") == "bootstrap_completed", f"code={r.body}"

    # ------------------------------------------------------------------ auth
    with rec.case("A01", "Wrong password -> 401, no session issued; error does not echo password") as ev:
        h = Http()
        r = h.raw("POST", "/auth/login", json_body={"email": email, "password": "definitely-wrong-password"})
        ev.append(f"status={r.status}")
        assert r.status == 401, f"status={r.status}"
        assert "definitely-wrong-password" not in r.text, "password echoed in response"
        assert not h.cookie("opensmith_session"), "session cookie set on failed login"

    with rec.case("A02", "Login sets HttpOnly session cookie + readable CSRF cookie; /auth/me works") as ev:
        h = Http()
        r = h.raw("POST", "/auth/login", json_body={"email": email, "password": password})
        ev.append(f"status={r.status}")
        assert r.status == 200, f"login {r.status}: {r.text[:200]}"
        sc = r.header("set-cookie") or ""
        ev.append(f"set-cookie={sc[:300]}")
        assert "opensmith_session=" in sc, "no session cookie"
        # cookie jar details
        sess = h.session.cookies.get("opensmith_session")
        csrf = h.session.cookies.get("opensmith_csrf")
        assert sess and csrf, "session/csrf cookie missing from jar"
        assert r.header("set-cookie") and "httponly" in (r.header("set-cookie") or "").lower(), "session cookie lacks HttpOnly"
        me = h.get("/auth/me")
        ev.append(f"me.user={((me.get('user') or me).get('email'))}")
        assert ((me.get("user") or me).get("email")) == email
        write_artifact("session-cookie-headers.txt", sc + "\n\n" + str(r.headers))

    with rec.case("A03", "CSRF: unsafe cookie-auth request without X-CSRF-Token -> 403 csrf_failed; bogus token -> 403") as ev:
        h = Http()
        h.post("/auth/login", {"email": email, "password": password})
        name = f"QA CSRF {run_tag}"
        r1 = h.raw("POST", "/projects", json_body={"name": name}, csrf=False)
        ev.append(f"no-header status={r1.status} code={r1.body.get('error', {}).get('code') if isinstance(r1.body, dict) else None}")
        assert r1.status == 403, f"expected 403 got {r1.status}: {r1.text[:200]}"
        assert r1.body["error"]["code"] == "csrf_failed", f"code={r1.body}"
        r2 = h.raw("POST", "/projects", json_body={"name": name}, csrf=False, headers={"X-CSRF-Token": "bogus-token"})
        ev.append(f"bogus status={r2.status}")
        assert r2.status == 403, f"expected 403 got {r2.status}"
        # with real token works
        r3 = h.raw("POST", "/projects", json_body={"name": name})
        ev.append(f"with-token status={r3.status}")
        assert r3.status in (200, 201), f"expected 201 got {r3.status}: {r3.text[:200]}"
        write_artifact("csrf-project.json", r3.body)
        # save for cleanup / later checks
        rec.extra["csrf_project_id"] = r3.body.get("id")

    with rec.case("A04", "Logout clears session; /auth/me -> 401; re-login works") as ev:
        h = Http()
        h.post("/auth/login", {"email": email, "password": password})
        h.refresh_csrf()
        r = h.raw("POST", "/auth/logout", json_body={})
        ev.append(f"logout status={r.status} set-cookie={(r.header('set-cookie') or '')[:160]}")
        assert r.status in (200, 204), f"logout {r.status}"
        r2 = h.raw("GET", "/auth/me")
        ev.append(f"me-after-logout={r2.status}")
        assert r2.status == 401, f"session still valid after logout: {r2.status}"
        h2 = Http()
        h2.post("/auth/login", {"email": email, "password": password})
        assert h2.get("/auth/me").get("user", {}).get("email") == email
        ev.append("relogin=ok")

    # ------------------------------------------------------------------ ctx / project
    ctx = Ctx()
    me = ctx.me
    write_artifact("auth-me.json", me)

    with rec.case("PR01", "Admin /auth/me includes user + organization membership owner") as ev:
        user = me.get("user", {})
        orgs = me.get("organizations") or me.get("memberships") or []
        ev.append(f"user={user.get('email')} id={user.get('id')} orgs={[ (o.get('name') or o.get('organization', {}).get('name'), o.get('role')) for o in orgs ]}")
        assert user.get("email") == email
        assert orgs, "no organizations in /auth/me"
        assert any((o.get("role") == "owner") for o in orgs), f"no owner membership: {orgs}"
        assert "password" not in str(me).lower() or "password_hash" not in str(me).lower(), "password hash leaked in /auth/me"

    pname = f"QA Smoke {run_tag}"
    with rec.case("PR02", "Create project (201) with id/slug/status active; appears in GET /projects; no secret fields") as ev:
        r = ctx.api.raw("POST", "/projects", json_body={"name": pname, "description": "created by independent QA smoke"})
        ev.append(f"status={r.status} body={r.text[:260]}")
        assert r.status in (200, 201), f"create project {r.status}: {r.text[:200]}"
        p = r.body.get("project", r.body)
        assert p.get("id") and p.get("name") == pname
        assert p.get("status") == "active", f"status={p.get('status')}"
        rec.extra["project"] = p
        ev.append(f"id={p.get('id')} slug={p.get('slug')}")
        listed = ctx.projects()
        assert any(x.get("id") == p.get("id") for x in listed), "new project missing from list"
        assert "password" not in r.text.lower() and "secret" not in r.text.lower(), "secret-ish field in project response"

    project = rec.extra["project"]
    pid = project["id"]

    with rec.case("PR03", "Edit project name/description/retention_days; GET reflects changes") as ev:
        new_desc = "edited by QA smoke at " + run_tag
        r = ctx.api.raw("PATCH", f"/projects/{pid}", json_body={"description": new_desc, "retention_days": None})
        ev.append(f"patch status={r.status}")
        assert r.status == 200, f"patch {r.status}: {r.text[:200]}"
        got = ctx.api.get(f"/projects/{pid}")
        got = got.get("project", got)
        assert got.get("description") == new_desc, f"description={got.get('description')}"
        assert got.get("retention_days") is None
        ev.append(f"description updated; retention_days={got.get('retention_days')}")

    with rec.case("PR04", "Archive project (status=archived); GET shows archived; unarchive restores active") as ev:
        r = ctx.api.raw("PATCH", f"/projects/{pid}", json_body={"status": "archived"})
        ev.append(f"archive status={r.status}")
        assert r.status == 200, f"archive {r.status}: {r.text[:200]}"
        got = ctx.api.get(f"/projects/{pid}")
        got = got.get("project", got)
        assert got.get("status") == "archived", f"status={got.get('status')}"
        r2 = ctx.api.raw("PATCH", f"/projects/{pid}", json_body={"status": "active"})
        ev.append(f"unarchive status={r2.status}")
        assert r2.status == 200, f"unarchive {r2.status}"
        assert (ctx.api.get(f"/projects/{pid}").get("project") or ctx.api.get(f"/projects/{pid}")).get("status") == "active"

    with rec.case("PR05", "Project validation: empty name and bad retention rejected; duplicate display name gets a unique slug") as ev:
        r1 = ctx.api.raw("POST", "/projects", json_body={"name": ""})
        ev.append(f"empty->{r1.status}")
        assert r1.status in (400, 422), f"empty name status={r1.status}"
        assert isinstance(r1.body, dict) and r1.body.get("error", {}).get("code") == "validation_error", f"envelope={r1.text[:200]}"
        r2 = ctx.api.raw("POST", "/projects", json_body={"name": pname})
        ev.append(f"duplicate->{r2.status}")
        # Contract does not require project display names to be unique; the slug must be unique.
        assert r2.status in (201, 400, 409, 422), f"duplicate name unexpected status={r2.status}"
        if r2.status == 201:
            dup = r2.body.get("project", r2.body)
            assert dup.get("id") != pid and dup.get("slug") != project.get("slug"), f"duplicate project slug reused: {dup.get('slug')}"
            ev.append(f"dup slug={dup.get('slug')} (unique)")
        r3 = ctx.api.raw("PATCH", f"/projects/{pid}", json_body={"retention_days": 0})
        ev.append(f"retention=0->{r3.status}")
        assert r3.status in (400, 422), f"retention 0 status={r3.status}"
        r4 = ctx.api.raw("PATCH", f"/projects/{pid}", json_body={"retention_days": 100000})
        ev.append(f"retention=100000->{r4.status}")
        assert r4.status in (400, 422), f"retention 100000 status={r4.status}"

    # ------------------------------------------------------------------ API keys
    key_state: dict = {}
    with rec.case("K01", "Create API key -> full osm_live_ key shown once; list shows prefix/last4/scopes/status only (no full key/hash)") as ev:
        r = ctx.api.raw("POST", f"/projects/{pid}/api-keys", json_body={"name": "smoke-key", "scopes": ["ingest"]})
        ev.append(f"status={r.status} keys={list(r.body) if isinstance(r.body, dict) else type(r.body)}")
        assert r.status in (200, 201), f"create key {r.status}: {r.text[:300]}"
        body = r.body
        full = body.get("key") or body.get("api_key") or body.get("full_key")
        kmeta = body.get("api_key") or body.get("api_key_meta") or body.get("metadata") or body
        assert full and full.startswith("osm_live_"), f"full key missing/format: {body if not full else 'has key'}"
        assert kmeta.get("id") and kmeta.get("prefix")
        assert full.startswith(kmeta["prefix"]), f"prefix {kmeta.get('prefix')} not prefix of key"
        assert full.endswith(kmeta["last4"]), "last4 mismatch"
        ev.append(f"id={kmeta['id']} prefix={kmeta['prefix']} last4={kmeta['last4']} len={len(full)}")
        listed = ctx.keys(pid)
        raw_list_text = __import__("json").dumps(listed)
        assert full not in raw_list_text, "FULL KEY leaked in list response"
        assert "hash" not in raw_list_text.lower(), "key hash leaked in list response"
        assert all(k.get("status") == "active" for k in listed)
        key_state.update({"full": full, "meta": kmeta})
        ev.append(f"list count={len(listed)}")
        # store key only in artifacts (ignored) for later scripts
        write_artifact("smoke-key.json", {"project_id": pid, "key_id": kmeta["id"], "full": full, "prefix": kmeta["prefix"]})

    with rec.case("K02", "API key authenticates ingestion; API key rejected for management/read endpoints (401/403)") as ev:
        kh = Http(bearer=key_state["full"])
        r = kh.raw("GET", "/projects")
        ev.append(f"key GET /projects -> {r.status} {r.text[:120]}")
        assert r.status in (401, 403), f"API key could list projects: {r.status}"
        r2 = kh.raw("POST", f"/projects/{pid}/api-keys", json_body={"name": "sneaky"})
        ev.append(f"key POST api-keys -> {r2.status}")
        assert r2.status in (401, 403), f"API key could create keys: {r2.status}"
        r3 = kh.raw("GET", "/auth/me")
        assert r3.status in (401, 403), f"API key could read /auth/me: {r3.status}"
        r4 = kh.raw("GET", "/dashboard", params={"project_id": pid})
        ev.append(f"key GET /dashboard -> {r4.status}")
        assert r4.status in (401, 403), f"API key could read dashboard: {r4.status}"
        # ingest-scoped key can write a run
        rid = run_id()
        r5 = kh.raw("POST", "/runs", json_body={"id": rid, "trace_id": rid, "name": "qa.smoke.keyauth", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        ev.append(f"key POST /runs -> {r5.status}")
        assert r5.status in (200, 202), f"valid key could not ingest: {r5.status}: {r5.text[:200]}"
        key_state["smoke_run_id"] = rid

    with rec.case("K03", "Rotate key: new full key works, old key -> 401 invalid_api_key, list shows old revoked + lineage") as ev:
        old = key_state["full"]
        rid = key_state["meta"]["id"]
        r = ctx.api.raw("POST", f"/projects/{pid}/api-keys/{rid}/rotate", json_body={})
        ev.append(f"rotate status={r.status}")
        assert r.status in (200, 201), f"rotate {r.status}: {r.text[:240]}"
        new_full = r.body.get("key") or r.body.get("api_key") or r.body.get("full_key")
        assert new_full and new_full.startswith("osm_live_") and new_full != old, "no new key returned"
        # old key rejected
        oldh = Http(bearer=old)
        r_old = oldh.raw("GET", "/runs/" + key_state["smoke_run_id"], params={"project_id": pid})
        ev.append(f"old key read run -> {r_old.status}")
        assert r_old.status == 401, f"old key still accepted: {r_old.status}"
        assert oldh.raw("POST", "/runs", json_body={"name": "x", "run_type": "custom"}).status == 401
        # new key works
        newh = Http(bearer=new_full)
        r_new = newh.raw("POST", "/runs", json_body={"id": run_id(), "trace_id": run_id(), "name": "qa.smoke.rotated", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        ev.append(f"new key ingest -> {r_new.status}")
        assert r_new.status in (200, 202), f"new key rejected: {r_new.status}: {r_new.text[:200]}"
        keys = ctx.keys(pid)
        oldrow = next(k for k in keys if k["id"] == rid)
        newmeta = r.body.get("api_key") or {}
        newrow = next((k for k in keys if k["id"] == newmeta.get("id")), None)
        ev.append(f"old status={oldrow.get('status')} new={newrow.get('id') if newrow else 'n/a'} new.rotated_from_id={newrow.get('rotated_from_id') if newrow else 'n/a'}")
        assert oldrow.get("status") == "revoked", f"old key status={oldrow.get('status')}"
        assert newrow is not None, "new key row not in list"
        assert newrow.get("rotated_from_id") == rid, f"new key rotated_from_id={newrow.get('rotated_from_id')} != old {rid}"
        assert new_full not in __import__("json").dumps(keys), "full new key leaked in list"
        key_state["new_full"] = new_full
        key_state["new_id"] = newrow["id"]

    with rec.case("K04", "Revoke new key -> 401; repeat revoke idempotent or 4xx; last_used_at present") as ev:
        nid = key_state["new_id"]
        r = ctx.api.raw("DELETE", f"/projects/{pid}/api-keys/{nid}")
        ev.append(f"revoke status={r.status}")
        assert r.status in (200, 204), f"revoke {r.status}: {r.text[:200]}"
        nh = Http(bearer=key_state["new_full"])
        r2 = nh.raw("POST", "/runs", json_body={"name": "after-revoke", "run_type": "custom"})
        ev.append(f"revoked key ingest -> {r2.status}")
        assert r2.status == 401, f"revoked key still works: {r2.status}"
        keys = ctx.keys(pid)
        row = next(k for k in keys if k["id"] == nid)
        assert row.get("status") == "revoked", f"status={row.get('status')}"
        ev.append(f"revoked_at={row.get('revoked_at')} last_used_at={row.get('last_used_at')}")
        r3 = ctx.api.raw("DELETE", f"/projects/{pid}/api-keys/{nid}")
        ev.append(f"repeat revoke -> {r3.status}")
        assert r3.status in (200, 204, 404, 409), f"repeat revoke unexpected {r3.status}"

    with rec.case("K05", "Key names/scopes validation: unknown scope rejected; blank name rejected") as ev:
        r = ctx.api.raw("POST", f"/projects/{pid}/api-keys", json_body={"name": "bad-scope", "scopes": ["admin"]})
        ev.append(f"bad scope -> {r.status} {r.text[:120]}")
        assert r.status in (400, 422), f"bad scope accepted: {r.status}"
        r2 = ctx.api.raw("POST", f"/projects/{pid}/api-keys", json_body={"name": ""})
        ev.append(f"empty name -> {r2.status}")
        assert r2.status in (400, 422), f"empty key name accepted: {r2.status}"

    # ------------------------------------------------------------------ web proxy + parity
    with rec.case("W01", "Web origin serves SPA HTML and proxies /api/v1 to the API (health/meta parity)") as ev:
        h = Http(base=WEB_URL)
        r = h.raw("GET", "/")
        ev.append(f"GET / -> {r.status} ct={r.header('content-type')} len={len(r.text)}")
        assert r.status == 200 and "text/html" in (r.header("content-type") or ""), f"web root {r.status}"
        assert "<div id=\"root\"" in r.text or "<div id='root'" in r.text, "SPA root not present"
        h2 = Http(base=WEB_URL + "/api/v1")
        r2 = h2.raw("GET", "/health")
        ev.append(f"web /api/v1/health -> {r2.status} body={r2.text[:120]}")
        assert r2.status == 200 and r2.body.get("version") == "0.1.1"
        r3 = h2.raw("GET", "/meta")
        assert r3.status == 200 and r3.body.get("version") == "0.1.1"
        # SPA fallback for deep link
        r4 = h.raw("GET", "/traces/some-deep-link")
        ev.append(f"deep-link SPA fallback -> {r4.status} ct={r4.header('content-type')}")
        assert r4.status == 200 and "text/html" in (r4.header("content-type") or ""), f"deep link {r4.status}"

    rec.extra["key_state"] = {k: v for k, v in key_state.items() if k != "full" and k != "new_full"}
    rec.extra["project_id"] = pid
    rec.save()
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        try:
            Recorder("smoke").add("FATAL", "suite aborted", "ERROR", f"{type(e).__name__}: {e}")
        except Exception:
            pass
        rc = 2
    finally:
        try:
            # re-save is handled by main's rec; if aborted early, write a minimal file
            pass
        except Exception:
            pass
    sys.exit(rc)
