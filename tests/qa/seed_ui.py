"""Seed the real Compose stack for Playwright browser acceptance (no SQL inserts).

Creates:
  * "QA UI <stamp>" project: 4 targeted traces (nested success, failure, orphan,
    second thread) + 27 bulk traces (for pagination + time-range filters), real
    feedback via API key, real API key.
  * "QA UI Delete <stamp>" dedicated project (2 traces / 3 runs) for UI deletion.
  * A member user in the same org (via admin API) for Settings password/theme
    and read-only checks, so the admin password is never changed.

Writes artifacts/qa/ui-fixture.json (read by tests/e2e/specs/acceptance.spec.ts).

Usage: tests/qa/.venv/Scripts/python.exe tests/qa/seed_ui.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

from common import (
    ARTIFACTS, API_URL, WEB_URL, ApiError, Ctx, Http, hexid, iso, run_id, thread_id, utcnow, wait_for,
    write_artifact,
)
from results import Recorder


def run_obj(rid, tid, name, run_type, status, start, end, **kw):
    r = {
        "id": rid, "trace_id": tid, "name": name, "run_type": run_type, "status": status,
        "start_time": iso(start), "end_time": iso(end), "inputs": {}, "outputs": {}, "error": None,
        "metadata": {}, "tags": [], "events": [], "model": None, "provider": None,
    }
    r.update(kw)
    return r


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--use-acceptance", action="store_true",
                        help="Seed the UI-created 'OpenSmith Acceptance' project/key from artifacts/qa/acceptance-project.json")
    args = parser.parse_args()
    rec = Recorder("seed-ui")
    now = utcnow()
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    marker = f"qa-ui-{stamp}"
    ctx = Ctx()
    acceptance = None
    acc_path = ARTIFACTS / "acceptance-project.json"
    if args.use_acceptance and acc_path.exists():
        acceptance = json.loads(acc_path.read_text(encoding="utf-8"))
        project = {"id": acceptance["project_id"], "name": acceptance["project_name"], "slug": acceptance["project_slug"]}
        key_meta = {"id": acceptance["key_id"], "prefix": acceptance["key_prefix"], "last4": acceptance["key_last4"]}
        full_key = acceptance["key_full"]
        pid = project["id"]
        rec.info("SEED00", "Using the project + API key created through the browser bootstrap UI", f"project={pid} key={key_meta['id']}")
        # Remove the bootstrap key-check trace so seeded counts are deterministic. This only
        # clears trace data for this project; project, key and audit rows are kept.
        wipe = ctx.api.raw("DELETE", f"/projects/{pid}/data", params={"confirm": project["slug"]})
        rec.info("SEED00b", "Cleared bootstrap key-check trace data before seeding", f"status={wipe.status} body={wipe.text[:160]}")
        assert wipe.status in (200, 204), f"could not clear acceptance project data: {wipe.status} {wipe.text[:200]}"
        time.sleep(1.0)
    else:
        project = ctx.ensure_project(f"QA UI {stamp}", "Playwright browser acceptance seed (real HTTP ingestion)")
        pid = project["id"]
        key_meta, full_key = ctx.create_key(pid, f"qa-ui-seed-{stamp}")
    keyh = Http(bearer=full_key)

    # ------------------------------------------------------------------ IDs
    thread_main = f"qa-ui-thread-{stamp.lower()}-{hexid(3)}"
    thread_other = f"qa-ui-other-{stamp.lower()}-{hexid(3)}"
    t_success, t_fail, t_orphan, t_other = hexid(16), hexid(16), hexid(16), hexid(16)
    ids = {
        "success": {"root": run_id(), "llm1": run_id(), "tool": run_id(), "llm2": run_id()},
        "failure": {"root": run_id(), "llm": run_id()},
        "orphan": {"child": run_id()},
        "other": {"root": run_id(), "child": run_id()},
    }
    missing_parent = "missing-parent-" + hexid(8)

    events: list[dict] = []

    def add_create(run: dict):
        events.append({"op": "create", "event_id": f"qa-ui-{stamp}-{run['id']}", "run": run})

    # -------- trace 1: nested success (4 runs)
    t0 = now - timedelta(seconds=8)
    add_create(run_obj(
        ids["success"]["root"], t_success, "qa.research.agent", "agent", "succeeded", t0, t0 + timedelta(seconds=5),
        inputs={"question": "What was Q3 revenue?", "customer": {"email": "buyer@example.test", "password": "ui-secret-password-123"}},
        outputs={"answer": "Q3 revenue was $12.4M, up 18% YoY, driven by enterprise expansion."},
        metadata={"suite": "qa-ui", "api_key": "sk-ui-metadata-secret", "attempt": 1, "scenario": "nested success"},
        tags=[marker, "acceptance", "research"],
        events=[
            {"name": "plan.created", "time": iso(t0 + timedelta(milliseconds=200)), "attributes": {"step": 1, "note": "decompose question"}},
            {"name": "tool.selected", "time": iso(t0 + timedelta(milliseconds=900)), "attributes": {"tool": "revenue_search"}},
        ],
    ))
    add_create(run_obj(
        ids["success"]["llm1"], t_success, "qa.research.llm.plan", "llm", "succeeded",
        t0 + timedelta(milliseconds=300), t0 + timedelta(milliseconds=1300),
        parent_run_id=ids["success"]["root"], thread_id=thread_main,
        inputs={"messages": [{"role": "user", "content": "Plan how to answer the Q3 revenue question"}]},
        outputs={"text": "Search finance docs, then summarize with a citation."},
        model="gpt-4o-mini", provider="openai",
        token_usage={"input_tokens": 1200, "output_tokens": 300, "cached_tokens": 200},
        metadata={"purpose": "planning", "temperature": 0.2},
        tags=[marker, "llm"],
        events=[{"name": "llm.response", "time": iso(t0 + timedelta(milliseconds=1250)), "attributes": {"finish_reason": "stop", "latency_ms": 1000}}],
    ))
    add_create(run_obj(
        ids["success"]["tool"], t_success, "qa.research.tool.search", "tool", "succeeded",
        t0 + timedelta(milliseconds=1400), t0 + timedelta(milliseconds=2200),
        parent_run_id=ids["success"]["root"], thread_id=thread_main,
        inputs={"query": "Q3 revenue 10-Q", "top_k": 3},
        outputs={"hits": 3, "sources": ["10-Q filing"]},
        metadata={"tool": "revenue_search", "authorization": "Bearer tool-token-secret"},
        tags=[marker, "tool"],
        events=[{"name": "tool.result", "time": iso(t0 + timedelta(milliseconds=2150)), "attributes": {"hits": 3}}],
    ))
    add_create(run_obj(
        ids["success"]["llm2"], t_success, "qa.research.llm.synthesize", "llm", "succeeded",
        t0 + timedelta(milliseconds=2300), t0 + timedelta(milliseconds=3600),
        parent_run_id=ids["success"]["root"], thread_id=thread_main,
        inputs={"messages": [{"role": "user", "content": "Summarize the Q3 revenue findings"}]},
        outputs={"text": "Q3 revenue was $12.4M, up 18% YoY, driven by enterprise expansion."},
        model="gpt-4o", provider="openai",
        token_usage={"input_tokens": 900, "output_tokens": 200, "reasoning_tokens": 50},
        metadata={"purpose": "synthesis"},
        tags=[marker, "llm"],
        events=[{"name": "llm.response", "time": iso(t0 + timedelta(milliseconds=3550)), "attributes": {"finish_reason": "stop"}}],
    ))

    # -------- trace 2: failure in same thread
    t1 = now - timedelta(seconds=4)
    add_create(run_obj(
        ids["failure"]["root"], t_fail, "qa.research.agent.retry", "agent", "failed", t1, t1 + timedelta(seconds=2),
        inputs={"question": "Please retry the revenue lookup"}, outputs={},
        error={
            "message": "Upstream model 503: service overloaded after 2 retries",
            "type": "UpstreamError", "code": "upstream_503",
            "stack": "UpstreamError: service overloaded\n    at callModel (agent.py:42)\n    at run (agent.py:88)",
        },
        metadata={"suite": "qa-ui", "scenario": "failure", "retry_after_ms": 1500},
        tags=[marker, "failure"],
        events=[{"name": "retry.scheduled", "time": iso(t1 + timedelta(milliseconds=800)), "attributes": {"attempt": 2, "backoff_ms": 1500}}],
    ))
    add_create(run_obj(
        ids["failure"]["llm"], t_fail, "qa.research.llm.retry", "llm", "succeeded",
        t1 + timedelta(milliseconds=100), t1 + timedelta(milliseconds=900),
        parent_run_id=ids["failure"]["root"], thread_id=thread_main,
        inputs={"messages": [{"role": "user", "content": "Retry query"}]}, outputs={"text": "Retrying..."},
        model="gpt-4o-mini", provider="openai",
        token_usage={"input_tokens": 300, "output_tokens": 0},
        metadata={"purpose": "retry"}, tags=[marker, "llm"],
        events=[{"name": "llm.request", "time": iso(t1 + timedelta(milliseconds=150)), "attributes": {"attempt": 2}}],
    ))

    # -------- trace 3: orphan run (parent not received)
    t2 = now - timedelta(seconds=20)
    add_create(run_obj(
        ids["orphan"]["child"], t_orphan, "qa.orphan.child", "tool", "succeeded", t2, t2 + timedelta(milliseconds=300),
        parent_run_id=missing_parent, thread_id=thread_other,
        inputs={"orphan_test": True}, outputs={"ok": True},
        metadata={"scenario": "orphan"}, tags=[marker, "orphan"],
        events=[{"name": "orphan.event", "time": iso(t2 + timedelta(milliseconds=100)), "attributes": {"note": "parent never arrived"}}],
    ))

    # -------- trace 4: second thread, chain + retriever (gpt-4o)
    t3 = now - timedelta(seconds=15)
    add_create(run_obj(
        ids["other"]["root"], t_other, "qa.support.triage", "chain", "succeeded", t3, t3 + timedelta(seconds=2),
        inputs={"ticket": "Where is my refund?"}, outputs={"route": "billing"},
        model="gpt-4o", provider="openai",
        token_usage={"input_tokens": 400, "output_tokens": 100, "cached_tokens": 100},
        metadata={"scenario": "other thread"}, tags=[marker, "triage"],
        events=[{"name": "triage.classified", "time": iso(t3 + timedelta(milliseconds=700)), "attributes": {"route": "billing"}}],
    ))
    add_create(run_obj(
        ids["other"]["child"], t_other, "qa.support.retriever.lookup", "retriever", "succeeded",
        t3 + timedelta(milliseconds=300), t3 + timedelta(milliseconds=1100),
        parent_run_id=ids["other"]["root"], thread_id=thread_other,
        inputs={"query": "refund policy"}, outputs={"documents": 2},
        metadata={"index": "help-center"}, tags=[marker, "retriever"],
        events=[{"name": "retriever.result", "time": iso(t3 + timedelta(milliseconds=1000)), "attributes": {"documents": 2}}],
    ))

    # -------- 27 bulk traces: 20 fresh (< 24h), 5 at -3d, 2 at -10d
    bulk = []
    for i in range(27):
        tid = hexid(16)
        rid = run_id()
        if i < 20:
            batch_start = now - timedelta(seconds=15 * (i + 1)) - timedelta(minutes=2)
            bucket = "fresh"
        elif i < 25:
            batch_start = now - timedelta(days=3) - timedelta(minutes=i)
            bucket = "3d"
        else:
            batch_start = now - timedelta(days=10) - timedelta(minutes=i)
            bucket = "10d"
        add_create(run_obj(
            rid, tid, f"qa.bulk.job.{i:02d}", "custom", "succeeded", batch_start, batch_start + timedelta(milliseconds=200 + i * 10),
            inputs={"index": i, "bucket": bucket}, outputs={"processed": i + 1},
            model="mock-llm-v1", provider="mock",
            token_usage={"input_tokens": 10, "output_tokens": 5},
            metadata={"suite": "qa-ui", "bulk": True, "bucket": bucket},
            tags=[marker, "bulk", bucket],
            events=[{"name": "bulk.done", "time": iso(batch_start + timedelta(milliseconds=150)), "attributes": {"index": i}}],
        ))
        bulk.append({"trace_id": tid, "run_id": rid, "bucket": bucket})

    # ------------------------------------------------------------------ ingest
    with rec.case("SEED01", "Batch-ingest 36 runs (9 targeted + 27 bulk) through the real API -> 202 accepted") as ev:
        batch_id = str(uuid.uuid4())  # contract: batch_id must be a UUID (or omitted)
        r = keyh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": batch_id, "events": events})
        ev.append(f"status={r.status} accepted={len((r.body or {}).get('accepted', []))} rejected={len((r.body or {}).get('rejected', []))}")
        assert r.status == 202, f"batch status={r.status}: {r.text[:300]}"
        assert not r.body.get("rejected"), f"rejected events: {r.body.get('rejected')[:2]}"
        assert len(r.body.get("accepted", [])) == len(events), f"accepted {len(r.body.get('accepted', []))} != {len(events)}"
        rec.extra["batch_id"] = batch_id

    with rec.case("SEED02", "All seeded traces/runs persisted (worker processed 36 jobs)") as ev:
        def _all():
            total = ctx.traces(pid, search=marker, page_size=100).get("total", 0)
            return total >= 31
        wait_for(_all, timeout=120, desc="31 seeded traces")
        tr_u = ctx.wait_trace(pid, t_success, runs_expected=4, timeout=90)
        tr_f = ctx.wait_trace(pid, t_fail, runs_expected=2, timeout=90)
        tr_o = ctx.wait_trace(pid, t_orphan, runs_expected=1, timeout=90)
        tr_ot = ctx.wait_trace(pid, t_other, runs_expected=2, timeout=90)
        total = ctx.traces(pid, search=marker, page_size=100).get("total", 0)
        ev.append(f"total(marker)={total} success status={tr_u['trace']['status']} failure status={tr_f['trace']['status']} orphan runs={len(tr_o['runs'])} other status={tr_ot['trace']['status']}")
        assert total == 31, f"expected 31 traces tagged {marker}, got {total}"
        assert tr_u["trace"]["status"] == "succeeded" and tr_f["trace"]["status"] == "failed"
        assert tr_o["runs"][0]["parent_run_id"] == missing_parent
        assert tr_ot["trace"]["thread_id"] == thread_other

    # ------------------------------------------------------------------ feedback (programmatic, via API key)
    with rec.case("SEED03", "Programmatic feedback attached via API key: +1 on success llm, -1 on failure llm") as ev:
        r1 = keyh.raw("POST", "/feedback", json_body={
            "run_id": ids["success"]["llm1"], "project_id": pid, "key": "quality", "score": 1,
            "comment": "Seeded programmatic feedback: grounded answer with a citation.",
            "source": "programmatic", "created_by_label": "qa-seed",
            "idempotency_key": f"qa-ui-{stamp}-fb-success",
        })
        r2 = keyh.raw("POST", "/feedback", json_body={
            "run_id": ids["failure"]["llm"], "project_id": pid, "key": "quality", "score": -1,
            "comment": "Seeded programmatic feedback: retry needed after upstream 503.",
            "source": "programmatic", "created_by_label": "qa-seed",
            "idempotency_key": f"qa-ui-{stamp}-fb-failure",
        })
        ev.append(f"+1 status={r1.status} body={r1.text[:120]} | -1 status={r2.status}")
        assert r1.status in (200, 201) and r2.status in (200, 201), f"feedback status {r1.status}/{r2.status}: {r1.text[:160]} {r2.text[:160]}"

    # ------------------------------------------------------------------ delete project
    dele = ctx.ensure_project(f"QA UI Delete {stamp}", "Dedicated project for Settings data-deletion browser test")
    dpid = dele["id"]
    dkey_meta, dkey = ctx.create_key(dpid, f"qa-ui-delete-{stamp}")
    dkh = Http(bearer=dkey)
    dtids = [hexid(16), hexid(16)]
    devents = []
    ev_times = now - timedelta(seconds=30)
    devents.append({"op": "create", "event_id": f"qa-del-{stamp}-root1", "run": run_obj(run_id(), dtids[0], "qa.delete.root", "agent", "succeeded", ev_times, ev_times + timedelta(seconds=1), tags=["qa-delete"], outputs={"ok": True})})
    devents.append({"op": "create", "event_id": f"qa-del-{stamp}-root2", "run": run_obj(run_id(), dtids[1], "qa.delete.second", "chain", "succeeded", ev_times + timedelta(seconds=2), ev_times + timedelta(seconds=3), tags=["qa-delete"], outputs={"ok": True})})
    dr = dkh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": devents})
    assert dr.status == 202, f"delete-project seed batch status={dr.status}: {dr.text[:200]}"
    wait_for(lambda: ctx.traces(dpid, search="qa-del", page_size=10).get("total", 0) >= 2, timeout=90, desc="delete project traces")
    del_traces = ctx.traces(dpid, search="qa-del", page_size=10)
    del_runs = sum(len(ctx.trace(dpid, x["id"])["runs"]) for x in del_traces["items"])
    rec.info("SEED04", "Dedicated delete project seeded", f"project={dpid} traces={del_traces['total']} runs={del_runs}")

    # ------------------------------------------------------------------ keys project (clean lifecycle screenshot)
    keys_proj = ctx.ensure_project(f"QA Keys {stamp}", "Dedicated API-key lifecycle project for browser acceptance (clean list)")
    kp_meta, _kp_full = ctx.create_key(keys_proj["id"], f"qa-keys-seed-{stamp}")
    rec.info("SEED04b", "Dedicated API-key lifecycle project seeded (1 active key)", f"project={keys_proj['id']} prefix={kp_meta['prefix']}")

    # ------------------------------------------------------------------ member user
    member_email = f"qa-ui-member-{stamp.lower()}@opensmith.local"
    member_pass = "MemberPass!2345"
    member_new_pass = "MemberPass!6789"
    with rec.case("SEED05", "Admin API creates member user in the same organization (for read-only + password settings tests)") as ev:
        mu = ctx.api.raw("POST", "/admin/users", json_body={
            "email": member_email, "name": "QA UI Member", "password": member_pass,
            "role": "member", "organization_id": ctx.org_id,
        })
        ev.append(f"status={mu.status} body={mu.text[:160]}")
        assert mu.status in (200, 201), f"admin user create {mu.status}: {mu.text[:200]}"
        mh = Http()
        lr = mh.raw("POST", "/auth/login", json_body={"email": member_email, "password": member_pass})
        assert lr.status == 200, f"member login {lr.status}: {lr.text[:160]}"
        mme = mh.get("/auth/me")
        orgs = mme.get("organizations") or mme.get("memberships") or []
        assert any(o.get("role") == "member" for o in orgs), f"member role missing: {orgs}"
        # member can read projects + traces, cannot create project / keys / delete
        projs = mh.get("/projects")
        assert any(p["id"] == pid for p in (projs.get("items", projs) if isinstance(projs, dict) else projs)), "member cannot see QA UI project"
        mk = mh.raw("POST", f"/projects/{pid}/api-keys", json_body={"name": "member-should-fail"})
        ev.append(f"member create key -> {mk.status}")
        assert mk.status == 403, f"member could create API key: {mk.status}"
        mdel = mh.raw("DELETE", f"/projects/{pid}/data", params={"confirm": project["slug"]})
        ev.append(f"member delete data -> {mdel.status}")
        assert mdel.status == 403, f"member could delete data: {mdel.status}"

    # ------------------------------------------------------------------ fixture
    fixture = {
        "seeded_at": iso(),
        "acceptance_project": acceptance is not None,
        "marker": marker,
        "thread_id": thread_main,
        "other_thread_id": thread_other,
        "project_id": pid,
        "project_name": project["name"],
        "project_slug": project["slug"],
        "traces": {
            "success": {"trace_id": t_success, "run_ids": ids["success"], "name": "qa.research.agent"},
            "failure": {"trace_id": t_fail, "run_ids": ids["failure"], "name": "qa.research.agent.retry"},
            "orphan": {"trace_id": t_orphan, "run_ids": ids["orphan"], "name": "qa.orphan.child", "missing_parent": missing_parent},
            "other": {"trace_id": t_other, "run_ids": ids["other"], "name": "qa.support.triage"},
        },
        "bulk_count": 27,
        "expected": {
            "total_traces": 31,
            "marker_search": 31,
            "name_search": 1,
            "failed": 1,
            "model_gpt_4o": 2,
            "run_type_tool": 2,
            "thread": 2,
            "last_hour": 24,
            "seven_days": 29,
        },
        "delete_project": {"id": dpid, "name": dele["name"], "slug": dele["slug"], "trace_count": 2, "run_count": del_runs},
        "keys_project": {"id": keys_proj["id"], "name": keys_proj["name"], "slug": keys_proj["slug"],
                         "key_id": kp_meta["id"], "prefix": kp_meta["prefix"], "last4": kp_meta["last4"]},
        "member": {"email": member_email, "password": member_pass, "new_password": member_new_pass, "name": "QA UI Member"},
        "key": {"id": key_meta["id"], "prefix": key_meta["prefix"], "last4": key_meta["last4"]},
    }
    write_artifact("ui-fixture.json", fixture)
    rec.extra["fixture"] = {k: v for k, v in fixture.items() if k != "member"}
    rec.save()
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        rc = 2
    sys.exit(rc)
