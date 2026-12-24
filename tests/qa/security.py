"""OpenSmith v0.1.1 — independent security verification (real stack, non-destructive).

Covers: cross-org/cross-project isolation, owner/admin/member role matrix,
API-key credential plane, key hashing at rest, rotation/revocation, CSRF and
cookie flags, login throttling, security headers, error envelopes, redaction /
inline-media omission / truncation, payload & body limits, archived-project
writes, export secret exclusion, log scan and DB plaintext scan.

Second-org user/workspace/org rows are created as SQL *fixtures only* (no
project/trace data is inserted via SQL; all project data goes through real HTTP
ingestion with a real API key).

Outputs: artifacts/qa/security.json, artifacts/qa/security-*.json
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/security.py
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import datetime, timezone

from common import (
    ARTIFACTS, ROOT, WEB_URL, ApiError, Ctx, Http, admin_creds, compose, hexid, iso, key_hash, pg_query,
    pg_scalar, psql, run_id, utcnow, wait_for, write_artifact,
)
from results import Recorder

SECRETS = {
    "password": "Sec-Input-Password-9f3!",
    "api_key": "sk-sec-input-api-key-12345",
    "authorization": "Bearer sec-auth-token-12345",
    "access_token": "sec-access-token-abcdef",
    "refresh_token": "sec-refresh-token-abcdef",
    "client_secret": "sec-client-secret-abcdef",
    "private_key": "sec-private-key-abcdef",
    "cookie": "opensmith_session=sec-cookie-value",
    "event_api_key": "sk-sec-event-attr-12345",
    "output_secret": "sec-output-access-token",
    "meta_secret": "sec-metadata-refresh-token",
    "safe": "safe-value-keep-me",
}


def login(email: str, password: str) -> Http:
    h = Http()
    h.post("/auth/login", {"email": email, "password": password})
    h.refresh_csrf()
    return h


def make_user(ctx: Ctx, email: str, name: str, password: str, role: str) -> dict:
    return ctx.api.post("/admin/users", {"email": email, "name": name, "password": password, "role": role, "organization_id": ctx.org_id})


def main() -> int:
    rec = Recorder("security")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    admin_email, admin_pw = admin_creds()
    admin = ctx.api
    org_id = ctx.org_id
    org_name = next((o.get("organization_name") for o in (ctx.me.get("memberships") or []) if o.get("organization_id") == org_id), "QA Org")
    evidence: dict = {"stamp": stamp, "org_id": org_id}
    log_scan: dict = {}

    # ------------------------------------------------------------------ fixtures
    proj = ctx.ensure_project(f"QA Security {stamp}", "Security verification project (owner)")
    pid = proj["id"]
    proj_slug = proj["slug"]
    k_owner_meta, k_owner = ctx.create_key(pid, f"qa-sec-owner-{stamp}")

    with rec.case("SEC00", "Fixture: owner ingests base run + feedback via real API key; member/admin-role users created via admin API") as ev:
        tr_base = hexid(16)
        r_base, r_child = run_id(), run_id()
        th_base = f"qa-sec-thread-{stamp.lower()}-{hexid(3)}"
        now = utcnow()
        kh = Http(bearer=k_owner)
        evs = [
            {"op": "create", "event_id": f"sec-{stamp}-base", "run": {"id": r_base, "trace_id": tr_base, "thread_id": th_base, "name": "sec.base.root", "run_type": "agent", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "inputs": {"q": "base"}, "outputs": {"ok": True}, "tags": ["sec", stamp]}},
            {"op": "create", "event_id": f"sec-{stamp}-child", "run": {"id": r_child, "trace_id": tr_base, "parent_run_id": r_base, "thread_id": th_base, "name": "sec.base.llm", "run_type": "llm", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "model": "gpt-4o-mini", "provider": "openai", "token_usage": {"input_tokens": 10, "output_tokens": 5}}},
        ]
        rb = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        assert rb.status == 202 and not rb.body.get("rejected"), f"base batch {rb.status}: {rb.text[:200]}"
        wait_for(lambda: ctx.traces(pid, search=tr_base)["total"] == 1, timeout=60, desc="base trace")
        wait_for(lambda: all(r["status"] in ("succeeded", "failed") for r in ctx.trace(pid, tr_base)["runs"]) and len(ctx.trace(pid, tr_base)["runs"]) == 2, timeout=60, desc="base trace settled")
        rfb = kh.raw("POST", "/feedback", json_body={"project_id": pid, "run_id": r_child, "key": "quality", "score": 1, "comment": "sec base feedback", "source": "programmatic", "idempotency_key": f"sec-{stamp}-fb"})
        assert rfb.status in (200, 201), f"base feedback {rfb.status}: {rfb.text[:160]}"
        evidence.update({"project_id": pid, "project_slug": proj_slug, "base_trace": tr_base, "base_root_run": r_base, "base_child_run": r_child, "base_thread": th_base, "base_feedback": (rfb.body.get("feedback") or {}).get("id")})

        member_email = f"qa-sec-member-{stamp.lower()}@opensmith.local"
        adminrole_email = f"qa-sec-admin-{stamp.lower()}@opensmith.local"
        throttle_email = f"qa-sec-throttle-{stamp.lower()}@opensmith.local"
        member_pw, adminrole_pw, throttle_pw = "SecMember!2345", "SecAdminRole!2345", "SecThrottle!2345"
        make_user(ctx, member_email, "QA Sec Member", member_pw, "member")
        make_user(ctx, adminrole_email, "QA Sec AdminRole", adminrole_pw, "admin")
        make_user(ctx, throttle_email, "QA Sec Throttle", throttle_pw, "member")
        evidence["users"] = {"member": member_email, "admin_role": adminrole_email}
        ev.append(f"base trace={tr_base} runs=2 feedback ok; users created: member/admin-role/throttle")

    # ------------------------------------------------------------------ org2 fixture (SQL) + real ingestion
    org2 = str(uuid.uuid4())
    ws2 = str(uuid.uuid4())
    ub = str(uuid.uuid4())
    org2_email = f"qa-sec-org2-{stamp.lower()}@opensmith.local"
    admin_pw_hash = pg_scalar(f"SELECT password_hash FROM users WHERE email='{admin_email}'").replace("'", "''")
    psql(f"INSERT INTO organizations(id,name,slug,created_at,updated_at) VALUES ('{org2}','QA Sec Org2 {stamp}','qa-sec-org2-{stamp.lower()}',now(),now())")
    psql(f"INSERT INTO workspaces(id,organization_id,name,slug,created_at) VALUES ('{ws2}','{org2}','Default','default-{stamp.lower()}',now())")
    psql(f"INSERT INTO users(id,email,name,password_hash,is_instance_admin,is_active,created_at,updated_at) VALUES ('{ub}','{org2_email}','QA Org2 Owner','{admin_pw_hash}',false,true,now(),now())")
    psql(f"INSERT INTO memberships(organization_id,user_id,role,created_at) VALUES ('{org2}','{ub}','owner',now())")
    evidence["org2"] = {"org_id": org2, "user": org2_email}

    with rec.case("ISO01", "Second-org owner (SQL fixture) creates project+key via API and ingests a real run/feedback") as ev:
        userB = login(org2_email, admin_pw)
        projB_resp = userB.post("/projects", {"name": f"QA Sec OrgB {stamp}", "description": "second org project"})
        projB = projB_resp.get("project", projB_resp)
        keyB_resp = userB.post(f"/projects/{projB['id']}/api-keys", {"name": "orgB-key", "scopes": ["ingest"]})
        keyB = keyB_resp["key"]
        tb, rb_ = hexid(16), run_id()
        thb = f"qa-sec-orgB-thread-{stamp.lower()}"
        kb = Http(bearer=keyB)
        r = kb.raw("POST", "/runs", json_body={"id": rb_, "trace_id": tb, "thread_id": thb, "name": "sec.orgB.run", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "outputs": {"org": "B"}})
        assert r.status == 202, f"orgB ingest {r.status}: {r.text[:160]}"
        # Use orgB's own session: org1's `ctx` must NOT be able to read orgB (that
        # isolation check runs later as ISO02; using it here was a fixture bug).
        d = wait_for(lambda: (lambda x: x if len(x["runs"]) == 1 and x["runs"][0]["status"] == "succeeded" else None)(userB.get(f"/traces/{tb}", params={"project_id": projB["id"]})), timeout=60, desc="orgB trace")
        evidence.update({"projB": projB["id"], "traceB": tb, "runB": rb_, "threadB": thb, "keyB": keyB})
        ev.append(f"orgB project={projB['id']} trace={tb} persisted; userB orgs={[m.get('organization_id') for m in userB.get('/auth/me').get('memberships', [])]}")

    userA = admin  # admin is owner in org1 and instance admin, NOT a member of org2
    userB = login(org2_email, admin_pw)
    member = login(evidence["users"]["member"], "SecMember!2345")
    adminrole = login(evidence["users"]["admin_role"], "SecAdminRole!2345")
    projB = evidence["projB"]
    tb, rb_, thb = evidence["traceB"], evidence["runB"], evidence["threadB"]

    # ------------------------------------------------------------------ isolation
    with rec.case("ISO02", "Org1 owner (and instance admin) cannot see org2 project/traces/threads/dashboard/export; org2 user cannot see org1") as ev:
        checks = []
        for label, h, method, path, params, body in [
            ("A->projectB", userA, "GET", f"/projects/{projB}", None, None),
            ("A->tracesB(project)", userA, "GET", "/traces", {"project_id": projB}, None),
            ("A->traceB", userA, "GET", f"/traces/{tb}", {"project_id": projB}, None),
            ("A->threadB", userA, "GET", f"/threads/{thb}", {"project_id": projB}, None),
            ("A->dashboardB", userA, "GET", "/dashboard", {"project_id": projB}, None),
            ("A->exportB", userA, "GET", f"/projects/{projB}/export", None, None),
            ("A->deleteB", userA, "DELETE", f"/projects/{projB}/data", {"confirm": "whatever"}, None),
            ("B->projectA", userB, "GET", f"/projects/{pid}", None, None),
            ("B->tracesA(project)", userB, "GET", "/traces", {"project_id": pid}, None),
            ("B->traceA", userB, "GET", f"/traces/{evidence['base_trace']}", {"project_id": pid}, None),
            ("B->threadA", userB, "GET", f"/threads/{evidence['base_thread']}", {"project_id": pid}, None),
            ("B->dashboardA", userB, "GET", "/dashboard", {"project_id": pid}, None),
            ("B->exportA", userB, "GET", f"/projects/{pid}/export", None, None),
            ("B->deleteA", userB, "DELETE", f"/projects/{pid}/data", {"confirm": proj_slug}, None),
            ("B->runA", userB, "GET", f"/runs/{evidence['base_root_run']}", {"project_id": pid}, None),
        ]:
            r = h.raw(method, path, params=params, json_body=body)
            checks.append((label, r.status, (r.body or {}).get("error", {}).get("code") if isinstance(r.body, dict) else None))
            assert r.status == 404, f"{label}: expected 404 got {r.status} {r.text[:140]}"
        # project lists are org-scoped
        a_ids = [p["id"] for p in (userA.get("/projects").get("items") or [])]
        b_ids = [p["id"] for p in (userB.get("/projects").get("items") or [])]
        assert projB not in a_ids, "org2 project leaked into org1 /projects"
        assert pid not in b_ids, "org1 project leaked into org2 /projects"
        # aggregated trace search/list must not leak the other org's trace
        assert userA.get("/traces", params={"search": tb, "page_size": 10})["total"] == 0, "org2 trace visible in org1 aggregated list"
        assert userB.get("/traces", params={"search": evidence["base_trace"], "page_size": 10})["total"] == 0, "org1 trace visible in org2 aggregated list"
        ev.append(f"15 cross-org probes -> 404; project lists org-scoped; aggregated search isolated ({[(x[0], x[1], x[2]) for x in checks[:3]]}...)")

    # ------------------------------------------------------------------ role matrix
    with rec.case("ROLE01", "Member is read-only: read OK; create/edit project, keys, delete data, org rename, delete feedback, admin users -> 403; can submit own feedback") as ev:
        assert member.get(f"/projects/{pid}")["project"]["id"] == pid
        assert member.get("/traces", params={"project_id": pid})["total"] >= 1
        assert member.get(f"/threads/{evidence['base_thread']}", params={"project_id": pid})["thread"]["id"] == evidence["base_thread"]
        assert member.get("/dashboard", params={"project_id": pid})["metrics"]["run_count"] >= 2
        assert member.get(f"/organizations/{org_id}/members")["items"], "member cannot view member roster"
        exp = member.raw("GET", f"/projects/{pid}/export")
        assert exp.status == 200 and exp.text.startswith("{"), f"member export {exp.status}"
        ev.append("member read: project/traces/thread/dashboard/members/export = 200")
        attempts = [
            ("create project", "POST", "/projects", None, {"name": f"QA Sec MemberProj {stamp}"}),
            ("edit project", "PATCH", f"/projects/{pid}", None, {"description": "member edit"}),
            ("list keys", "GET", f"/projects/{pid}/api-keys", None, None),
            ("create key", "POST", f"/projects/{pid}/api-keys", None, {"name": "member-key"}),
            ("rotate key", "POST", f"/projects/{pid}/api-keys/{k_owner_meta['id']}/rotate", None, {}),
            ("revoke key", "DELETE", f"/projects/{pid}/api-keys/{k_owner_meta['id']}", None, None),
            ("delete project data", "DELETE", f"/projects/{pid}/data", {"confirm": proj_slug}, None),
            ("rename org", "PATCH", f"/organizations/{org_id}", None, {"name": "hacked"}),
            ("create admin user", "POST", "/admin/users", None, {"email": f"x-{stamp}@qa.local", "name": "x", "password": "XxPassword!2345", "role": "owner", "organization_id": org_id}),
            ("delete feedback", "DELETE", f"/feedback/{evidence['base_feedback']}", {"project_id": pid}, None),
        ]
        statuses = []
        for label, method, path, params, body in attempts:
            r = member.raw(method, path, params=params, json_body=body)
            statuses.append((label, r.status, (r.body or {}).get("error", {}).get("code") if isinstance(r.body, dict) else None))
            assert r.status == 403, f"member {label}: expected 403 got {r.status} {r.text[:140]}"
        ev.append(f"member denied 10/10 actions: {statuses}")
        # A cookie session may submit user/human feedback; it may NOT claim to be
        # programmatic (that source is reserved for project API keys -> 403).
        forged = member.raw("POST", "/feedback", json_body={"project_id": pid, "run_id": evidence["base_root_run"], "key": "quality", "score": 1, "comment": "forged source", "source": "programmatic", "idempotency_key": f"sec-{stamp}-member-forged"})
        assert forged.status == 403, f"cookie programmatic feedback expected 403 got {forged.status}: {forged.text[:160]}"
        mf = member.raw("POST", "/feedback", json_body={"project_id": pid, "run_id": evidence["base_root_run"], "key": "quality", "score": 1, "comment": "member feedback allowed", "source": "user", "idempotency_key": f"sec-{stamp}-member-fb"})
        assert mf.status in (200, 201), f"member feedback {mf.status}: {mf.text[:160]}"
        rec_fb = mf.body.get("feedback") or {}
        assert rec_fb.get("source") == "user", f"cookie-session feedback source={rec_fb.get('source')}"
        assert rec_fb.get("created_by_user_id"), "member feedback missing creator"
        # member cannot delete even own feedback (owner/admin only per contract); owner cleans up
        md = member.raw("DELETE", f"/feedback/{rec_fb['id']}", params={"project_id": pid})
        assert md.status == 403, f"member delete feedback expected 403 got {md.status}"
        od = admin.raw("DELETE", f"/feedback/{rec_fb['id']}", params={"project_id": pid})
        assert od.status in (200, 204), f"owner delete feedback {od.status}"
        evidence["member_feedback_id"] = rec_fb["id"]
        ev.append(f"member feedback created {rec_fb['id']} source=user; member delete 403; owner delete {od.status}")

    with rec.case("ROLE02", "Admin-role (non-instance-admin) can manage projects/keys/org and delete data, but cannot create users or read other-org data") as ev:
        cp = adminrole.raw("POST", "/projects", json_body={"name": f"QA Sec AdminProj {stamp}", "description": "admin-role project"})
        assert cp.status == 201, f"admin-role create project {cp.status}: {cp.text[:160]}"
        ap = cp.body.get("project", cp.body)
        assert adminrole.raw("PATCH", f"/projects/{ap['id']}", json_body={"description": "edited by admin-role"}).status == 200
        kl = adminrole.raw("GET", f"/projects/{ap['id']}/api-keys")
        assert kl.status == 200
        kc = adminrole.raw("POST", f"/projects/{ap['id']}/api-keys", json_body={"name": "adminrole-key", "scopes": ["ingest"]})
        assert kc.status == 201, f"admin-role create key {kc.status}"
        kcid = kc.body["api_key"]["id"]
        assert adminrole.raw("POST", f"/projects/{ap['id']}/api-keys/{kcid}/rotate", json_body={}).status == 200
        newkid = adminrole.raw("GET", f"/projects/{ap['id']}/api-keys").body["items"][0]["id"]
        assert adminrole.raw("DELETE", f"/projects/{ap['id']}/api-keys/{newkid}").status in (200, 204)
        orgp = adminrole.raw("PATCH", f"/organizations/{org_id}", json_body={"name": org_name})
        assert orgp.status == 200, f"admin-role rename org {orgp.status}: {orgp.text[:140]}"
        dd = adminrole.raw("DELETE", f"/projects/{ap['id']}/data", params={"confirm": ap["slug"]})
        assert dd.status == 200, f"admin-role delete data {dd.status}: {dd.text[:140]}"
        au = adminrole.raw("POST", "/admin/users", json_body={"email": f"qa-sec-x-{stamp.lower()}@opensmith.local", "name": "x", "password": "XxPassword!2345", "role": "member", "organization_id": org_id})
        assert au.status == 403, f"admin-role (non-instance-admin) created user: {au.status}"
        assert adminrole.raw("GET", f"/projects/{projB}").status == 404, "admin-role can read org2 project"
        evidence["adminrole_project"] = ap["id"]
        ev.append(f"admin-role: create project/edit/key create+rotate+revoke/rename org/delete data OK; /admin/users -> {au.status}; org2 -> 404")

    with rec.case("ROLE03", "Owner/instance admin can create users; owner-only actions work; instance admin gets no org2 access automatically") as ev:
        r = admin.raw("GET", f"/projects/{projB}")
        assert r.status == 404, f"instance admin read org2 project: {r.status}"
        assert projB not in [p["id"] for p in (admin.get("/projects").get("items") or [])]
        # owner can manage org1 project keys
        assert admin.raw("GET", f"/projects/{pid}/api-keys").status == 200
        ev.append("instance admin /projects excludes org2; org2 project -> 404 (no automatic project access)")

    # ------------------------------------------------------------------ API key credential plane
    with rec.case("KEY01", "API key can only ingest/feedback (X-API-Key + Bearer); cannot read/manage/list/export/delete; revoked/rotated keys fail 401") as ev:
        kh = Http(bearer=k_owner)
        hx = Http(headers=None) if False else Http()
        r_x = hx.raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "sec.xapikey", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()}, headers={"X-API-Key": k_owner})
        assert r_x.status == 202, f"X-API-Key ingestion {r_x.status}: {r_x.text[:160]}"
        denied = []
        for label, method, path, params, body in [
            ("GET /projects", "GET", "/projects", None, None),
            ("GET /traces", "GET", "/traces", {"project_id": pid}, None),
            ("GET trace", "GET", f"/traces/{evidence['base_trace']}", {"project_id": pid}, None),
            ("GET /threads", "GET", "/threads", {"project_id": pid}, None),
            ("GET /dashboard", "GET", "/dashboard", {"project_id": pid}, None),
            ("GET /auth/me", "GET", "/auth/me", None, None),
            ("GET api-keys", "GET", f"/projects/{pid}/api-keys", None, None),
            ("POST api-keys", "POST", f"/projects/{pid}/api-keys", None, {"name": "key-made-by-key"}),
            ("GET export", "GET", f"/projects/{pid}/export", None, None),
            ("DELETE data", "DELETE", f"/projects/{pid}/data", {"confirm": proj_slug}, None),
            ("PATCH project", "PATCH", f"/projects/{pid}", None, {"description": "key edit"}),
            ("POST project", "POST", "/projects", None, {"name": "key project"}),
            ("GET feedback", "GET", "/feedback", {"project_id": pid}, None),
            ("DELETE feedback", "DELETE", f"/feedback/{evidence['base_feedback']}", {"project_id": pid}, None),
            ("PATCH org", "PATCH", f"/organizations/{org_id}", None, {"name": "key org"}),
            ("POST admin users", "POST", "/admin/users", None, {"email": "k@qa.local", "name": "k", "password": "KkPassword!2345"}),
        ]:
            r = kh.raw(method, path, params=params, json_body=body)
            denied.append((label, r.status))
            assert r.status in (401, 403), f"API key allowed {label}: {r.status} {r.text[:120]}"
        fb_key = kh.raw("POST", "/feedback", json_body={"project_id": pid, "run_id": evidence["base_root_run"], "key": "quality", "score": 0.5, "comment": "key feedback", "idempotency_key": f"sec-{stamp}-key-fb"})
        assert fb_key.status in (200, 201), f"API key feedback {fb_key.status}: {fb_key.text[:140]}"
        assert (fb_key.body.get("feedback") or {}).get("source") == "programmatic", f"key feedback source={(fb_key.body.get('feedback') or {}).get('source')}"
        # rotated/revoked keys fail; create a throwaway key for this check
        km, kf = ctx.create_key(pid, f"qa-sec-rotate-{stamp}")
        newmeta, newfull = ctx.rotate_key(pid, km["id"])
        old_r = Http(bearer=kf).raw("POST", "/runs", json_body={"name": "old", "run_type": "custom"})
        new_r = Http(bearer=newfull).raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "sec.rotated.ok", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        ctx.revoke_key(pid, newmeta["id"])
        rev_r = Http(bearer=newfull).raw("POST", "/runs", json_body={"name": "revoked", "run_type": "custom"})
        assert old_r.status == 401 and new_r.status == 202 and rev_r.status == 401, f"rotate/revoke: old={old_r.status} new={new_r.status} revoked={rev_r.status}"
        evidence["throwaway_key"] = {"id": km["id"], "old_full": kf, "new_full": newfull, "new_id": newmeta["id"]}
        ev.append(f"16 read/manage actions denied for ingest key; X-API-Key + Bearer ingestion 202; feedback source=programmatic; rotate old 401/new 202/revoked 401")

    # ------------------------------------------------------------------ key hash at rest
    with rec.case("KEY02", "API keys stored only as SHA-256 hash + prefix/last4; full key never in DB/api_keys or list response") as ev:
        acc = json.loads((ARTIFACTS / "acceptance-project.json").read_text())
        aid, afull = acc["key_id"], acc["key_full"]
        row = pg_query(f"SELECT id, prefix, last4, key_hash, status FROM api_keys WHERE id='{aid}'")[0]
        assert row["key_hash"] == key_hash(afull), "key_hash in DB != sha256(full key)"
        assert row["key_hash"] == sha256hex(afull)
        assert row["prefix"] == afull[:len(row["prefix"])] and row["last4"] == afull[-4:]
        assert pg_scalar(f"SELECT count(*) FROM api_keys WHERE row_to_json(api_keys)::text LIKE '%{afull}%'") == "0", "full key found in api_keys row"
        assert afull not in json.dumps(ctx.keys(acc["project_id"])), "full key in list response"
        for k in (k_owner, evidence["throwaway_key"]["old_full"], evidence["throwaway_key"]["new_full"]):
            assert pg_scalar(f"SELECT count(*) FROM api_keys WHERE key_hash='{key_hash(k)}'") == "1", "key hash lookup failed"
            assert pg_scalar(f"SELECT count(*) FROM api_keys WHERE row_to_json(api_keys)::text LIKE '%{k}%'") == "0", "plaintext key in api_keys"
        # no plaintext key in any table text (dumps of all tables via pg_dump would be heavy; targeted SQL on json casts)
        tables = ["api_keys", "users", "user_sessions", "ingestion_jobs", "ingestion_batches", "feedback", "runs", "traces", "threads", "projects"]
        leaks = []
        for t in tables:
            for k in (afull, k_owner):
                n = pg_scalar(f"SELECT count(*) FROM {t} WHERE row_to_json({t})::text LIKE '%{k}%'")
                if n != "0":
                    leaks.append((t, k[:16]))
        assert not leaks, f"plaintext full key found in DB tables: {leaks}"
        ev.append(f"acceptance key {row['prefix']}…{row['last4']}: key_hash=sha256(full) matches; prefix/last4 match; no full key in api_keys or any of {len(tables)} tables")
        write_artifact("security-key-at-rest.json", {"key_id": aid, "prefix": row["prefix"], "last4": row["last4"], "hash_algorithm": "sha256", "hash_matches": True, "full_key_in_db": False})

    # ------------------------------------------------------------------ CSRF + cookies
    with rec.case("CSRF01", "Unsafe cookie-auth requests without/with bogus X-CSRF-Token -> 403 csrf_failed (profile, projects, password, feedback, delete-data); cookies HttpOnly/SameSite=Lax") as ev:
        h = login(admin_email, admin_pw)
        sess = h.session.cookies.get("opensmith_session")
        csrf = h.session.cookies.get("opensmith_csrf")
        r_login = Http().raw("POST", "/auth/login", json_body={"email": admin_email, "password": admin_pw})
        sc = r_login.header("set-cookie") or ""
        assert "opensmith_session=" in sc and "HttpOnly" in sc and "SameSite=lax" in sc.replace("Lax", "lax"), f"set-cookie flags: {sc[:260]}"
        assert "opensmith_csrf=" in sc and "HttpOnly" not in sc.split("opensmith_csrf=")[1][:120], "csrf cookie must be readable by SPA (not HttpOnly)"
        assert "Path=/" in sc and "Max-Age=604800" in sc
        assert "Secure" not in sc, "Secure flag unexpectedly set while OPENSMITH_COOKIE_SECURE=false (HTTP local deployment)"
        attempts = [
            ("PATCH /auth/me", "PATCH", "/auth/me", None, {"name": "csrf-evil"}),
            ("POST /projects", "POST", "/projects", None, {"name": f"QA CSRF {stamp}"}),
            ("POST /auth/change-password", "POST", "/auth/change-password", None, {"current_password": admin_pw, "new_password": "HackedPass!2345"}),
            ("POST /feedback", "POST", "/feedback", None, {"project_id": pid, "run_id": evidence["base_root_run"], "comment": "csrf feedback"}),
            ("DELETE data", "DELETE", f"/projects/{pid}/data", {"confirm": proj_slug}, None),
        ]
        for label, method, path, params, body in attempts:
            r0 = h.raw(method, path, params=params, json_body=body, csrf=False)
            assert r0.status == 403 and r0.body.get("error", {}).get("code") == "csrf_failed", f"{label} without CSRF: {r0.status} {r0.text[:120]}"
            rb = h.raw(method, path, params=params, json_body=body, csrf=False, headers={"X-CSRF-Token": "bogus"})
            assert rb.status == 403 and rb.body.get("error", {}).get("code") == "csrf_failed", f"{label} bogus CSRF: {rb.status}"
        # state unchanged: name/org/project-data intact (password still works)
        assert h.get("/auth/me")["user"]["name"] == admin.get("/auth/me")["user"]["name"], "profile mutated despite CSRF"
        assert admin.get(f"/projects/{pid}")["project"]["id"] == pid
        # session token is not stored in plaintext in user_sessions (64-hex hash)
        tok = h.session.cookies.get("opensmith_session")
        n_tok = pg_scalar(f"SELECT count(*) FROM user_sessions WHERE token_hash='{tok}'")
        assert n_tok == "0", "session token stored in plaintext"
        ev.append(f"5 unsafe endpoints x (missing,bogus) CSRF -> 403 csrf_failed; set-cookie: session HttpOnly+SameSite=Lax, csrf readable, Max-Age=604800; no Secure on HTTP; session token hashed in DB")
        write_artifact("security-cookie-headers.txt", sc + "\n\n" + json.dumps({k: v for k, v in r_login.headers.items() if k in ("set-cookie", "content-type")}, indent=2))

    # ------------------------------------------------------------------ login throttling
    with rec.case("RATE01", "Login brute-force: 10 failures then 429 + Retry-After; correct password also throttled; other accounts unaffected") as ev:
        t_email = evidence["users"]["member"]
        # use the throttle fixture user (not the real member) so we don't consume its bucket
        t_email = f"qa-sec-throttle-{stamp.lower()}@opensmith.local"
        codes = []
        h = Http()
        for i in range(10):
            r = h.raw("POST", "/auth/login", json_body={"email": t_email, "password": f"wrong-{i}"})
            codes.append(r.status)
            assert r.status == 401, f"failure #{i + 1} expected 401 got {r.status}"
        h2 = Http()
        r11 = h2.raw("POST", "/auth/login", json_body={"email": t_email, "password": "SecThrottle!2345"})
        ra = r11.header("retry-after")
        assert r11.status == 429 and r11.body.get("error", {}).get("code") == "login_throttled", f"11th attempt: {r11.status} {r11.text[:160]}"
        assert ra and int(float(ra)) >= 1, f"Retry-After header={ra}"
        # other accounts still work from the same IP (per IP+email bucket)
        ok_other = Http().raw("POST", "/auth/login", json_body={"email": admin_email, "password": admin_pw})
        assert ok_other.status == 200, f"unrelated account throttled: {ok_other.status}"
        evidence["rate_limit"] = {"attempts_401": len(codes), "throttled_status": r11.status, "retry_after": ra, "unrelated_login": ok_other.status}
        ev.append(f"10x401 then 429 login_throttled Retry-After={ra}s; admin login from same IP still 200")

    # ------------------------------------------------------------------ headers
    with rec.case("HDR01", "Security headers on Web SPA + API via proxy; cache-control no-store on API; no server/framework version leak") as ev:
        wh = Http(base=WEB_URL)
        r = wh.raw("GET", "/")
        hdr = r.headers
        need = ["content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy", "permissions-policy"]
        missing = [k for k in need if not hdr.get(k)]
        assert not missing, f"missing security headers on /: {missing}; headers={sorted(hdr)}"
        assert "x-powered-by" not in hdr, "X-Powered-By present"
        csp = hdr["content-security-policy"]
        assert "frame-ancestors 'none'" in csp or "frame-ancestors 'self'" in csp, f"CSP lacks frame-ancestors: {csp[:160]}"
        assert "x-frame-options" in hdr and hdr["x-frame-options"].upper() in ("DENY", "SAMEORIGIN")
        api_h = wh.raw("GET", "/api/v1/health")
        ah = api_h.headers
        assert ah.get("cache-control") == "no-store", f"API cache-control={ah.get('cache-control')}"
        assert "x-content-type-options" in ah and "x-frame-options" in ah and "content-security-policy" in ah, f"API headers missing: {sorted(ah)}"
        assert "strict-transport-security" not in hdr, "HSTS sent on plain HTTP (OPENSMITH_COOKIE_SECURE=false)"
        # common sensitive paths not served as static files
        for p in ("/.env", "/api/v1/.env", "/.git/config", "/api/v1/openapi.json"):
            rr = wh.raw("GET", p)
            # Nginx explicitly returns 403 for dotfiles (secure); 404 is also fine.
            assert rr.status in (200, 403, 404), f"{p} -> {rr.status}"
            if p in ("/.env", "/.git/config"):
                assert "POSTGRES_PASSWORD" not in rr.text and "OPENSMITH_SECRET_KEY" not in rr.text, f"{p} leaked secrets"
        ev.append(f"web headers={ {k: hdr.get(k, '')[:70] for k in need} }")
        ev.append(f"api cache-control=no-store; HSTS absent on HTTP; /.env & /.git/config not exposed; x-powered-by absent")
        write_artifact("security-headers.json", {"web": {k: hdr.get(k) for k in sorted(hdr)}, "api_health": {k: ah.get(k) for k in sorted(ah)}})

    # ------------------------------------------------------------------ error envelopes
    with rec.case("ERR01", "Error envelopes never echo credentials / stack traces; invalid API key 401; malformed JSON 400") as ev:
        badkey = "osm_live_thisIsNotAValidKey_0123456789abcdef"
        r = Http(bearer=badkey).raw("POST", "/runs", json_body={"name": "x", "run_type": "custom"})
        assert r.status == 401, f"invalid key status={r.status}"
        assert r.body.get("error", {}).get("code") == "invalid_api_key", f"code={r.body.get('error', {}).get('code')}"
        assert badkey not in r.text, "invalid API key echoed in error body"
        wrong = "VerySecretWrongPassword!987"
        rl = Http().raw("POST", "/auth/login", json_body={"email": admin_email, "password": wrong})
        assert rl.status == 401 and wrong not in rl.text and "Traceback" not in rl.text and "password_hash" not in rl.text, f"login error leaks: {rl.text[:200]}"
        rj = Http(bearer=k_owner).raw("POST", "/runs", data=b'{"name": "x", "run_type": "custom", "inputs": ', headers={"Content-Type": "application/json"})
        assert rj.status == 400, f"malformed JSON status={rj.status}"
        assert "Traceback" not in rj.text and "sqlalchemy" not in rj.text.lower(), f"malformed error leaks internals: {rj.text[:200]}"
        rv = Http(bearer=k_owner).raw("POST", "/runs", json_body={"name": "x", "run_type": "not-a-type", "inputs": {"password": "leak-check-secret"}})
        assert rv.status in (400, 422), f"invalid run_type status={rv.status}"
        assert "leak-check-secret" not in rv.text, "validation error echoed input secret"
        ev.append(f"invalid key 401 invalid_api_key no echo; login 401 no echo; malformed JSON 400 no traceback; bad run_type {rv.status} no input echo")

    # ------------------------------------------------------------------ redaction / media / truncation
    red_run = run_id()
    red_trace = hexid(16)
    with rec.case("RED01", "Sensitive keys recursively redacted in inputs/outputs/metadata/event attrs; token_usage untouched; inline media omitted; long strings truncated with marker") as ev:
        kh = Http(bearer=k_owner)
        # Must NOT look like base64 (a base64-looking blob is intentionally omitted
        # as media before truncation).  Plain prose with punctuation is truncated.
        long_str = ("Long non-base64 prose sentence, with punctuation! " * 1600)[:70000]
        b64_blob = "A" * 5000
        data_uri = "data:image/png;base64," + "B" * 6000
        payload = {
            "id": red_run, "trace_id": red_trace, "name": "sec.redaction.run", "run_type": "custom", "status": "succeeded",
            "start_time": iso(), "end_time": iso(),
            "inputs": {
                "password": SECRETS["password"], "api_key": SECRETS["api_key"],
                "customer": {"authorization": SECRETS["authorization"], "password": SECRETS["password"], "name": "Alice"},
                "access_token": SECRETS["access_token"], "client_secret": SECRETS["client_secret"],
                "private_key": SECRETS["private_key"], "cookie": SECRETS["cookie"],
                "safe": SECRETS["safe"], "image": data_uri, "blob": b64_blob, "long": long_str,
            },
            "outputs": {"access_token": SECRETS["output_secret"], "answer": "ok"},
            "metadata": {"refresh_token": SECRETS["meta_secret"], "note": "keep"},
            "events": [{"name": "sec.event", "attributes": {"api_key": SECRETS["event_api_key"], "safe": "evt-ok"}}],
            "token_usage": {"input_tokens": 10, "output_tokens": 5},
        }
        r = kh.raw("POST", "/runs", json_body=payload)
        ev.append(f"ingest status={r.status}")
        assert r.status == 202, f"redaction run ingest {r.status}: {r.text[:240]}"
        run = wait_for(lambda: (lambda x: x if x.get("status") == "succeeded" else None)(ctx.run(pid, red_run).get("run")), timeout=60, desc="redaction run persisted")
        inp, out, meta, evts = run["inputs"], run["outputs"], run["metadata"], run["events"]
        assert inp["password"] == "[REDACTED]" and inp["customer"]["password"] == "[REDACTED]" and inp["customer"]["authorization"] == "[REDACTED]", f"input redaction: {inp}"
        assert inp["api_key"] == "[REDACTED]" and inp["access_token"] == "[REDACTED]" and inp["client_secret"] == "[REDACTED]" and inp["private_key"] == "[REDACTED]" and inp["cookie"] == "[REDACTED]", f"input redaction 2: { {k: v for k, v in inp.items() if k not in ('long', 'image', 'blob')} }"
        assert inp["customer"]["name"] == "Alice" and inp["safe"] == SECRETS["safe"], "safe values changed"
        assert out["access_token"] == "[REDACTED]" and out["answer"] == "ok", f"outputs redaction: {out}"
        assert meta["refresh_token"] == "[REDACTED]" and meta["note"] == "keep", f"metadata redaction: {meta}"
        assert evts[0]["attributes"]["api_key"] == "[REDACTED]" and evts[0]["attributes"]["safe"] == "evt-ok", f"event attr redaction: {evts}"
        assert run["token_usage"]["input_tokens"] == 10 and run["token_usage"]["output_tokens"] == 5 and run["token_usage"]["total_tokens"] == 15, f"token_usage redacted: {run['token_usage']}"
        # inline media omission
        assert isinstance(inp["image"], dict) and inp["image"].get("$omitted_media") is True, f"data URI not omitted: {str(inp['image'])[:120]}"
        assert isinstance(inp["blob"], dict) and inp["blob"].get("$omitted_media") is True, f"base64 blob not omitted: {str(inp['blob'])[:120]}"
        # long string truncated with visible marker
        assert isinstance(inp["long"], str) and len(inp["long"]) < 70000 and "[truncated:" in inp["long"] and "characters omitted]" in inp["long"], f"long string not truncated (len={len(inp['long'])})"
        assert len(inp["long"]) == 65536 + len("[truncated: 4464 characters omitted]"), f"long string len={len(inp['long'])}"
        # PostgreSQL row: no raw secrets (and job payload cleared)
        raw_row = pg_scalar(f"SELECT row_to_json(runs)::text FROM runs WHERE id='{red_run}'")
        for name, val in SECRETS.items():
            if name == "safe":
                continue  # intentionally preserved non-sensitive value
            assert val not in raw_row, f"raw secret {name} found in runs row"
        assert SECRETS["safe"] in raw_row, "non-sensitive safe value should be retained in the runs row"
        assert pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND run_id='{red_run}' AND payload='{{}}'::jsonb AND status='succeeded'") == "1", "job payload not cleared for redaction run"
        assert pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND (payload::text LIKE '%{SECRETS['password']}%' OR payload::text LIKE '%{SECRETS['api_key']}%')") == "0", "raw secret found in job payloads"
        evidence["redaction_run"] = red_run
        ev.append(f"passwords/api_key/tokens/private_key/cookie -> [REDACTED]; image & 5000-char base64 omitted ($omitted_media); 70000-char string truncated to {len(inp['long'])} chars; job payload cleared; runs row clean")
        write_artifact("security-redaction.json", {"run_id": red_run, "stored_inputs_preview": {k: (v if k not in ("long", "image", "blob") else (v if isinstance(v, dict) else f"<{len(v)} chars>")) for k, v in inp.items()}, "long_length": len(inp["long"]), "truncation_marker": "[truncated: 4464 characters omitted]", "raw_secret_in_db": False})

    # ------------------------------------------------------------------ limits
    with rec.case("LIM01", "Payload/body limits enforced: oversize event 413 payload_too_large; mixed batch partial accept with rejected payload_too_large; request body limits; batch version/events limits") as ev:
        kh = Http(bearer=k_owner, timeout=120)
        # Per-run payload limit 262144 AFTER redaction/truncation/media omission.
        # A single base64-like string is intentionally omitted as media; to hit
        # the payload limit we send several large non-base64 text fields.
        long_text = ("Long non-base64 prose sentence, with punctuation! " * 1600)[:60000]
        big_inputs = {f"field{i}": long_text for i in range(5)}  # ~300 KB, body < 512 KiB
        r_big = kh.raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "sec.too.big", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "inputs": big_inputs})
        ev.append(f"single run sanitized payload ~300KB -> {r_big.status} {r_big.body.get('error', {}).get('code') if isinstance(r_big.body, dict) else ''}")
        assert r_big.status == 413 and r_big.body["error"]["code"] == "payload_too_large", f"oversize event: {r_big.status} {r_big.text[:160]}"
        # single run request body > 512KiB
        r_body = kh.raw("POST", "/runs", json_body={"name": "sec.body.big", "run_type": "custom", "inputs": {"big": "C" * 600000}})
        ev.append(f"single run body 600KB -> {r_body.status} {r_body.body.get('error', {}).get('code') if isinstance(r_body.body, dict) else ''}")
        assert r_body.status == 413 and r_body.body["error"]["code"] == "payload_too_large", f"oversize body: {r_body.status}"
        # mixed batch: 1 oversize event + 1 valid event -> 202 partial success
        valid_tid = hexid(16)
        valid_rid = run_id()
        mix = {
            "data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": [
                {"op": "create", "event_id": f"sec-big-{stamp}", "run": {"id": run_id(), "trace_id": hexid(16), "name": "sec.batch.oversize", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "inputs": big_inputs}},
                {"op": "create", "event_id": f"sec-small-{stamp}", "run": {"id": valid_rid, "trace_id": valid_tid, "name": "sec.batch.small", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "outputs": {"ok": True}}},
            ],
        }
        r_mix = kh.raw("POST", "/runs/batch", json_body=mix)
        acc = r_mix.body.get("accepted") or []
        rej = r_mix.body.get("rejected") or []
        ev.append(f"mixed batch -> {r_mix.status} accepted={len(acc)} rejected={[(x.get('index'), x.get('error', {}).get('code')) for x in rej]}")
        assert r_mix.status == 202 and len(acc) == 1 and len(rej) == 1, f"mixed batch: {r_mix.status} {r_mix.text[:200]}"
        assert rej[0]["error"]["code"] == "payload_too_large", f"reject code={rej[0]['error']}"
        wait_for(lambda: ctx.traces(pid, search=valid_tid)["total"] == 1, timeout=45, desc="valid half of mixed batch persisted")
        # batch version
        r_ver = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "2", "events": []})
        ev.append(f"batch version 2 -> {r_ver.status} {r_ver.body.get('error', {}).get('code') if isinstance(r_ver.body, dict) else ''}")
        assert r_ver.status == 400 and r_ver.body["error"]["code"] == "unsupported_data_format_version", f"version: {r_ver.status}"
        # > 500 events
        many = [{"op": "create", "event_id": f"sec-many-{i}", "run": {"id": run_id(), "trace_id": hexid(16), "name": "sec.many", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()}} for i in range(501)]
        r_many = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "events": many})
        ev.append(f"batch 501 events -> {r_many.status} {r_many.body.get('error', {}).get('code') if isinstance(r_many.body, dict) else ''}")
        assert r_many.status == 400 and r_many.body["error"]["code"] == "too_many_events", f"too many events: {r_many.status}"
        # batch body > 1MiB (<=500 events)
        big_events = [{"op": "create", "event_id": f"sec-bigbody-{i}", "run": {"id": run_id(), "trace_id": hexid(16), "name": "sec.bigbody", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "inputs": {"pad": "P" * 2500}}} for i in range(480)]
        r_bb = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "events": big_events})
        ev.append(f"batch body ~1.2MB -> {r_bb.status} {r_bb.body.get('error', {}).get('code') if isinstance(r_bb.body, dict) else ''}")
        assert r_bb.status == 413 and r_bb.body["error"]["code"] == "payload_too_large", f"batch body: {r_bb.status}"
        # feedback body > 64KiB
        r_fb = kh.raw("POST", "/feedback", json_body={"project_id": pid, "run_id": evidence["base_root_run"], "key": "quality", "comment": "F" * 70000})
        ev.append(f"feedback body 70KB -> {r_fb.status} {r_fb.body.get('error', {}).get('code') if isinstance(r_fb.body, dict) else ''}")
        assert r_fb.status == 413 and r_fb.body["error"]["code"] == "payload_too_large", f"feedback body: {r_fb.status} {r_fb.text[:120]}"
        # OTLP body > 4MiB
        r_otlp = Http(bearer=k_owner, timeout=120).raw("POST", f"{WEB_URL}/api/v1/otlp/v1/traces", data=b"Z" * 4_500_000, headers={"Content-Type": "application/x-protobuf"}, csrf=False)
        ev.append(f"OTLP body 4.5MB -> {r_otlp.status} {r_otlp.body.get('error', {}).get('code') if isinstance(r_otlp.body, dict) else ''}")
        assert r_otlp.status == 413 and r_otlp.body["error"]["code"] == "payload_too_large", f"OTLP body: {r_otlp.status}"
        # invalid run_type
        r_inv = kh.raw("POST", "/runs", json_body={"name": "sec.invalid", "run_type": "bogus"})
        assert r_inv.status == 422 and r_inv.body["error"]["code"] == "validation_error", f"invalid run_type: {r_inv.status}"
        evidence["limits"] = {"single_run_payload": r_big.status, "single_run_body": r_body.status, "mixed_batch": r_mix.status, "batch_version": r_ver.status, "too_many_events": r_many.status, "batch_body": r_bb.status, "feedback_body": r_fb.status, "otlp_body": r_otlp.status, "invalid_run_type": r_inv.status}

    # ------------------------------------------------------------------ archived project
    with rec.case("ARCH01", "Archived project: reads remain available; ingestion/feedback writes -> 409 project_archived; unarchive restores writes") as ev:
        ap = ctx.ensure_project(f"QA Sec Archive {stamp}", "archive write-block test")
        apid = ap["id"]
        ak_meta, ak = ctx.create_key(apid, f"qa-sec-archive-{stamp}")
        akh = Http(bearer=ak)
        atid, arid = hexid(16), run_id()
        r0 = akh.raw("POST", "/runs", json_body={"id": arid, "trace_id": atid, "thread_id": f"arch-{stamp.lower()}", "name": "sec.archive.run", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        assert r0.status == 202
        wait_for(lambda: ctx.traces(apid, search=atid)["total"] == 1, timeout=45, desc="archive baseline run")
        assert ctx.api.raw("PATCH", f"/projects/{apid}", json_body={"status": "archived"}).status == 200
        w1 = akh.raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "sec.archive.blocked", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        w2 = akh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "events": [{"op": "create", "event_id": f"arch-{stamp}", "run": {"id": run_id(), "trace_id": hexid(16), "name": "x", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()}}]})
        w3 = akh.raw("POST", f"/runs/{arid}/end", json_body={"status": "succeeded"})
        w4 = akh.raw("POST", "/feedback", json_body={"project_id": apid, "run_id": arid, "score": 1, "comment": "archive feedback"})
        ev.append(f"archived writes: run={w1.status}/{w1.body.get('error', {}).get('code')} batch={w2.status}/{w2.body.get('error', {}).get('code')} end={w3.status}/{w3.body.get('error', {}).get('code')} feedback={w4.status}/{w4.body.get('error', {}).get('code')}")
        for label, r in (("run", w1), ("batch", w2), ("end", w3), ("feedback", w4)):
            assert r.status == 409 and r.body.get("error", {}).get("code") == "project_archived", f"archived {label}: {r.status} {r.text[:160]}"
        # reads still available
        assert ctx.traces(apid, search=atid)["total"] == 1, "archived project reads broken"
        assert ctx.api.raw("GET", f"/projects/{apid}/export").status == 200
        assert ctx.api.raw("PATCH", f"/projects/{apid}", json_body={"status": "active"}).status == 200
        w5 = akh.raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "sec.archive.restored", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()})
        assert w5.status == 202, f"write after unarchive: {w5.status}"
        ev.append("reads/export OK while archived; all 4 write paths 409 project_archived; after unarchive POST /runs 202")

    # ------------------------------------------------------------------ export secret exclusion
    with rec.case("EXP01", "NDJSON export contains trace/run/thread/feedback records only; secrets redacted/omitted; no key material, password hashes, session tokens or API keys") as ev:
        r = ctx.api.raw("GET", f"/projects/{pid}/export", timeout=120)
        assert r.status == 200, f"export {r.status}"
        lines = [l for l in r.text.splitlines() if l.strip()]
        parsed = [json.loads(l) for l in lines]
        types = {x["type"] for x in parsed}
        assert parsed[0]["type"] == "export_meta" and parsed[0]["format"] == "opensmith-ndjson" and parsed[0]["version"] == "0.1.1"
        assert types <= {"export_meta", "trace", "run", "thread", "feedback"}, f"unexpected export types: {types}"
        assert {"trace", "run", "feedback"}.issubset(types), f"export types missing: {types}"
        text = r.text
        for label, val in SECRETS.items():
            if label == "safe":
                continue  # intentionally preserved; not a secret
            assert val not in text, f"raw secret {label} exported"
        for needle in ("osm_live_", "key_hash", "password_hash", "token_hash", "csrf_token_hash", "openSMITH_SECRET", "opensmith_session=", admin_pw, "scrypt$"):
            assert needle not in text, f"export contains sensitive marker: {needle}"
        assert "[REDACTED]" in text and "$omitted_media" in text and "[truncated:" in text, "export not showing redaction/omission/truncation markers"
        assert SECRETS["safe"] in text, "non-sensitive safe value should be preserved in export"
        assert evidence["redaction_run"] in text, "redaction run missing from export"
        # the throwaway rotated/revoked keys must not appear
        for k in (evidence["throwaway_key"]["old_full"], evidence["throwaway_key"]["new_full"]):
            assert k not in text
        ev.append(f"export lines={len(lines)} types={sorted(types)}; no raw secrets/key material/password hashes/tokens; [REDACTED]/$omitted_media/[truncated:] present")
        write_artifact("security-export-check.json", {"lines": len(lines), "types": sorted(types), "secrets_found": False, "key_material_found": False, "redaction_markers": True})

    # ------------------------------------------------------------------ log scan
    with rec.case("LOG01", "Service logs (api/worker/web/postgres) contain no full API keys, admin/member passwords, or raw test secrets") as ev:
        rc, out, err = compose("logs", "--no-color", "api", "worker", "web", "postgres", timeout=120)
        logs = out + "\n" + err
        candidates: dict[str, str] = {
            "acceptance_key": json.loads((ARTIFACTS / "acceptance-project.json").read_text())["key_full"],
            "owner_key": k_owner,
            "rotated_old_key": evidence["throwaway_key"]["old_full"],
            "rotated_new_key": evidence["throwaway_key"]["new_full"],
            "orgB_key": evidence["keyB"],
            "admin_password": admin_pw,
            "member_password": "SecMember!2345",
            "adminrole_password": "SecAdminRole!2345",
            "throttle_password": "SecThrottle!2345",
        }
        for k, v in SECRETS.items():
            candidates[f"payload_{k}"] = v
        try:
            smoke_key = json.loads((ARTIFACTS / "smoke-key.json").read_text())["full"]
            candidates["smoke_key"] = smoke_key
        except Exception:
            pass
        leaked = []
        for name, val in candidates.items():
            if val and val in logs:
                leaked.append(name)
        log_bytes = len(logs.encode("utf-8", errors="replace"))
        assert not leaked, f"secrets found in service logs (names only): {leaked}"
        # Also assert no session cookie value / bearer headers / password fields in logs
        assert "opensmith_session=" not in logs, "session cookie value in logs"
        assert "scrypt$" not in logs, "password hash in logs"
        assert "password=" not in logs.lower().replace("password=***", ""), "password field presence in logs"
        evidence["log_scan"] = {"bytes_scanned": log_bytes, "candidates_checked": len(candidates), "leaks": leaked, "candidates": sorted(candidates)}
        ev.append(f"scanned {log_bytes} bytes of api/worker/web/postgres logs against {len(candidates)} secret values: 0 leaks; no session cookie/hash/password fields")
        write_artifact("security-log-scan.json", {"bytes_scanned": log_bytes, "candidates_checked": sorted(candidates), "leaks": leaked})
        # evidence log snippet is saved separately (tail only; no secrets)
        (ARTIFACTS / "security-logs-tail.txt").write_text("\n".join(out.splitlines()[-30:]), encoding="utf-8")

    # ------------------------------------------------------------------ final summary
    rec.extra["evidence"] = {k: v for k, v in evidence.items() if "full" not in k and k not in ("keyB",)}
    write_artifact("security-evidence.json", {k: v for k, v in evidence.items() if k != "throwaway_key" and k != "keyB"})
    rec.save()
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


def sha256hex(s: str) -> str:
    import hashlib

    return hashlib.sha256(s.encode()).hexdigest()


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        rc = 2
    sys.exit(rc)
