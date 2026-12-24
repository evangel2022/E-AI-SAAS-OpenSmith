"""NDJSON export and bulk project data deletion."""

from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Feedback, IngestionBatch, IngestionJob, Run, Thread, Trace
from app.timeutil import utcnow
from conftest import new_run_ids, run_payload


def seed_export_data(admin, api_key, drain):
    """2 traces, 3 runs, 1 thread, 1 feedback, 1 stored batch."""

    t1, t2 = uuid.uuid4().hex, uuid.uuid4().hex
    events = [
        {"op": "create", "event_id": "x1", "run": {"id": "run-exp-0000001", "trace_id": t1, "name": "root.one", "run_type": "agent", "status": "succeeded", "start_time": "2026-04-01T00:00:00Z", "end_time": "2026-04-01T00:00:02Z", "thread_id": "exp-thread", "tags": ["exp"], "outputs": {"answer": "42"}}},
        {"op": "create", "event_id": "x2", "run": {"id": "run-exp-0000002", "trace_id": t1, "name": "child.two", "run_type": "llm", "status": "succeeded", "start_time": "2026-04-01T00:00:00.500000Z", "end_time": "2026-04-01T00:00:01Z", "parent_run_id": "run-exp-0000001", "thread_id": "exp-thread", "model": "gpt-4o-mini", "provider": "openai", "token_usage": {"input_tokens": 1000, "output_tokens": 100, "cached_tokens": 200}}},
        {"op": "create", "event_id": "x3", "run": {"id": "run-exp-0000003", "trace_id": t2, "name": "second.trace", "run_type": "tool", "status": "succeeded", "start_time": "2026-04-02T00:00:00Z", "end_time": "2026-04-02T00:00:01Z"}},
    ]
    resp = admin.client.post(
        "/api/v1/runs/batch", headers=api_key["headers"], json={"data_format_version": "1", "events": events}
    )
    assert resp.status_code == 202, resp.text
    drain()
    fb = admin.client.post(
        "/api/v1/feedback",
        headers=api_key["headers"],
        json={"run_id": "run-exp-0000001", "score": 1, "comment": "exported feedback"},
    )
    assert fb.status_code == 201
    return t1, t2, fb.json()["feedback"]["id"]


def export(admin, project, client=None):
    return (client or admin.client).get(f"/api/v1/projects/{project['id']}/export")


def test_export_ndjson_structure_order_and_safety(admin, project, api_key, member, drain):
    t1, t2, fb_id = seed_export_data(admin, api_key, drain)
    resp = export(admin, project)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/x-ndjson")
    assert "no-store" in resp.headers.get("cache-control", "")
    cd = resp.headers["content-disposition"]
    match = re.fullmatch(r'attachment; filename="opensmith-support-copilot-(\d{8}T\d{6}Z)\.ndjson"', cd)
    assert match, cd

    lines = [ln for ln in resp.text.splitlines() if ln.strip()]
    records = [json.loads(ln) for ln in lines]
    assert records[0]["type"] == "export_meta"
    meta = records[0]
    assert meta["format"] == "opensmith-ndjson"
    assert meta["version"] == "0.1.1" and meta["data_format_version"] == "1"
    assert meta["project"]["id"] == project["id"] and meta["project"]["slug"] == "support-copilot"
    assert meta["counts"] == {"traces": 2, "runs": 3, "threads": 1, "feedback": 1}
    assert meta["exported_at"].endswith("Z")

    types = [r["type"] for r in records[1:]]
    # Deterministic order: all traces, then all runs, then all threads, then all feedback.
    assert types == ["trace", "trace", "run", "run", "run", "thread", "feedback"]
    traces = [r["data"] for r in records if r["type"] == "trace"]
    runs = [r["data"] for r in records if r["type"] == "run"]
    threads = [r["data"] for r in records if r["type"] == "thread"]
    feedback = [r["data"] for r in records if r["type"] == "feedback"]

    assert [t["trace_id"] for t in traces] == [t1, t2]  # start_time ASC
    # child: 800 uncached*0.15 + 200 cached*0.075 + 100 output*0.60 = 0.000195
    assert traces[0]["run_count"] == 2 and traces[0]["cost_estimate"]["estimated_cost"] == 0.000195
    assert traces[0]["cost_estimate"]["status"] == "estimated"
    # Runs sorted by start_time ASC.
    assert [r["id"] for r in runs] == ["run-exp-0000001", "run-exp-0000002", "run-exp-0000003"]
    assert runs[1]["parent_run_id"] == "run-exp-0000001"
    assert runs[0]["outputs"] == {"answer": "42"}
    assert threads[0]["id"] == "exp-thread" and threads[0]["run_count"] == 2 and threads[0]["trace_count"] == 1
    assert feedback[0]["id"] == fb_id and feedback[0]["comment"] == "exported feedback"

    # No credentials/secrets in the export.
    text = resp.text
    for forbidden in (api_key["key"], "osm_live_", "key_hash", "password_hash", "token_hash", admin.password, "scrypt$"):
        assert forbidden not in text, forbidden
    # Members can export; archived projects remain exportable.
    assert export(admin, project, member["client"]).status_code == 200
    admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "archived"})
    assert export(admin, project).status_code == 200


def test_export_is_deterministic_and_empty_project_has_meta_only(admin, project, make_project, api_key, drain):
    empty = make_project("Empty Project")
    resp = export(admin, empty)
    assert resp.status_code == 200
    records = [json.loads(ln) for ln in resp.text.splitlines() if ln.strip()]
    assert len(records) == 1 and records[0]["type"] == "export_meta"
    assert records[0]["counts"] == {"traces": 0, "runs": 0, "threads": 0, "feedback": 0}

    seed_export_data(admin, api_key, drain)
    first = [json.loads(ln) for ln in export(admin, project).text.splitlines() if ln.strip()]
    second = [json.loads(ln) for ln in export(admin, project).text.splitlines() if ln.strip()]
    assert first[0]["exported_at"] != "" and second[0]["exported_at"] != ""

    def strip_volatile(value):
        # exported_at and aggregate cost_estimate.estimated_at are "computed at
        # query time"; everything else (order, ids, data) must be identical.
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("exported_at", "estimated_at"):
                    out[k] = "<volatile>"
                else:
                    out[k] = strip_volatile(v)
            return out
        if isinstance(value, list):
            return [strip_volatile(v) for v in value]
        return value

    assert [r["type"] for r in first] == [r["type"] for r in second]
    assert strip_volatile(first) == strip_volatile(second)


def test_export_access_control(admin, project, api_key, other_org, client_factory, member, drain):
    seed_export_data(admin, api_key, drain)
    # Anonymous -> 401.
    anon = client_factory()
    assert anon.get(f"/api/v1/projects/{project['id']}/export").status_code == 401
    # Inaccessible project -> 404 (no existence leak).
    for client in (admin.client, member["client"]):
        r = client.get(f"/api/v1/projects/{other_org['project_id']}/export")
        assert r.status_code == 404 and r.json()["error"]["code"] == "project_not_found"


def test_delete_project_data_confirm_and_permissions(admin, project, api_key, member, other_org, client_factory, drain):
    seed_export_data(admin, api_key, drain)
    pid = project["id"]
    url = f"/api/v1/projects/{pid}/data"

    # confirm missing / wrong -> 400 validation_error with fields.confirm.
    for q in ("", "?confirm=wrong-slug", f"?confirm={pid}"):
        r = admin.client.delete(url + q)
        assert r.status_code == 400, (q, r.text)
        err = r.json()["error"]
        assert err["code"] == "validation_error" and "confirm" in err["fields"]
    # Data is still intact.
    assert admin.client.get(f"/api/v1/traces?project_id={pid}").json()["total"] == 2

    # Member -> 403; inaccessible project -> 404; CSRF required.
    assert member["client"].delete(f"{url}?confirm={project['slug']}").status_code == 403
    assert admin.client.delete(f"/api/v1/projects/{other_org['project_id']}/data?confirm={other_org['slug']}").status_code == 404
    no_csrf = client_factory()
    from conftest import login

    login(no_csrf)
    del no_csrf.headers["X-CSRF-Token"]
    assert no_csrf.delete(f"{url}?confirm={project['slug']}").status_code == 403
    assert admin.client.get(f"/api/v1/traces?project_id={pid}").json()["total"] == 2


def test_delete_project_data_counts_and_cleanup(admin, project, api_key, make_project, make_key, drain):
    pid = project["id"]
    seed_export_data(admin, api_key, drain)

    # A second project's data must be untouched (seed and drain it before the
    # queued job below, so it is not picked up by this drain).
    p2 = make_project("Untouched Project")
    k2 = make_key(p2["id"])
    r2, tr2 = new_run_ids()
    admin.client.post("/api/v1/runs", headers=k2["headers"], json=run_payload(r2, tr2, status="succeeded"))
    drain()

    # One queued (not yet processed) creation job -> must be cancelled by deletion.
    queued_run, queued_trace = new_run_ids()
    assert admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], json=run_payload(queued_run, queued_trace, thread_id="exp-thread")
    ).status_code == 202

    resp = admin.client.delete(f"/api/v1/projects/{pid}/data?confirm={project['slug']}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"deleted", "project_id", "deleted_at"}
    assert body["project_id"] == pid and body["deleted_at"].endswith("Z")
    # traces: T1, T2; runs: 3; threads: exp-thread; feedback: 1; jobs: 3 succeeded + 1 queued; batches: 1
    assert body["deleted"] == {"traces": 2, "runs": 3, "threads": 1, "feedback": 1, "jobs": 4, "batches": 1}

    with SessionLocal() as s:
        pid_u = uuid.UUID(pid)
        assert s.execute(select(func.count()).select_from(Trace).where(Trace.project_id == pid_u)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(Run).where(Run.project_id == pid_u)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(Feedback).where(Feedback.project_id == pid_u)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(Thread).where(Thread.project_id == pid_u)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(IngestionJob).where(IngestionJob.project_id == pid_u)).scalar_one() == 0
        assert s.execute(select(func.count()).select_from(IngestionBatch).where(IngestionBatch.project_id == pid_u)).scalar_one() == 0
        # Other project intact.
        p2_u = uuid.UUID(p2["id"])
        assert s.execute(select(func.count()).select_from(Run).where(Run.project_id == p2_u)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(Trace).where(Trace.project_id == p2_u)).scalar_one() == 1

    # Project itself remains, is usable, and is empty.
    assert admin.client.get(f"/api/v1/projects/{pid}").status_code == 200
    assert admin.client.get(f"/api/v1/traces?project_id={pid}").json()["total"] == 0
    assert admin.client.get(f"/api/v1/threads?project_id={pid}").json()["total"] == 0
    assert admin.client.get(f"/api/v1/feedback?project_id={pid}").json()["items"] == []
    empty_export = [json.loads(ln) for ln in export(admin, project).text.splitlines() if ln.strip()]
    assert len(empty_export) == 1 and empty_export[0]["counts"] == {"traces": 0, "runs": 0, "threads": 0, "feedback": 0}
    # The queued job is gone: running the worker must not resurrect the deleted trace.
    drain()
    assert admin.client.get(f"/api/v1/traces/{queued_trace}?project_id={pid}").status_code == 404

    # Ingesting again after deletion works.
    new_run, new_trace = new_run_ids()
    assert admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], json=run_payload(new_run, new_trace, status="succeeded")
    ).status_code == 202
    drain()
    assert admin.client.get(f"/api/v1/traces/{new_trace}?project_id={pid}").status_code == 200

    # Repeating the delete on an empty project returns zero counts.
    resp2 = admin.client.delete(f"/api/v1/projects/{pid}/data?confirm={project['slug']}")
    assert resp2.status_code == 200
    assert resp2.json()["deleted"] == {"traces": 1, "runs": 1, "threads": 0, "feedback": 0, "jobs": 1, "batches": 0}


def test_feedback_and_runs_cascade_when_traces_removed_by_data_delete(admin, project, api_key, drain):
    t1, t2, fb_id = seed_export_data(admin, api_key, drain)
    assert admin.client.get(f"/api/v1/feedback?project_id={project['id']}").json()["items"][0]["id"] == fb_id
    r = admin.client.delete(f"/api/v1/projects/{project['id']}/data?confirm={project['slug']}")
    assert r.status_code == 200
    with SessionLocal() as s:
        assert s.execute(select(Feedback)).scalars().all() == []
        assert s.execute(select(Run)).scalars().all() == []
        assert s.execute(select(Trace)).scalars().all() == []
    assert admin.client.get(f"/api/v1/runs/run-exp-0000001?project_id={project['id']}").status_code == 404
    assert admin.client.delete(f"/api/v1/feedback/{fb_id}?project_id={project['id']}").status_code == 404
