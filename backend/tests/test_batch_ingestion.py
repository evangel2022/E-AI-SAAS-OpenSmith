"""Batch ingestion: per-event validation, dedupe, replay, limits."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import IngestionBatch, IngestionJob
from app.timeutil import utcnow
from conftest import new_run_ids


def post_batch(api_key, client, events, **extra):
    body = {"data_format_version": "1", "events": events, **extra}
    return client.post("/api/v1/runs/batch", headers=api_key["headers"], json=body)


def jobs():
    with SessionLocal() as s:
        return s.execute(select(IngestionJob).order_by(IngestionJob.seq.asc())).scalars().all()


def run_exists(admin, project, run_id):
    return admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").status_code == 200


def test_batch_mixed_events_and_response_shape(admin, project, api_key, drain):
    run_a, trace_a = new_run_ids()
    run_b, trace_b = new_run_ids()
    events = [
        {"op": "create", "event_id": "evt-c-a", "run": {"id": run_a, "trace_id": trace_a, "name": "a.run", "run_type": "agent"}},
        {"op": "update", "event_id": "evt-u-a", "run_id": run_a, "patch": {"outputs": {"partial": True}, "metadata": {"m": 1}}},
        {"op": "end", "event_id": "evt-e-a", "run_id": run_a, "end": {"status": "succeeded", "outputs": {"final": True}}},
        {"op": "create", "event_id": "evt-c-b", "run": {"id": run_b, "trace_id": trace_b, "name": "b.run", "run_type": "llm", "status": "succeeded"}},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert set(body) == {"data_format_version", "batch_id", "replayed", "accepted", "rejected"}
    assert body["data_format_version"] == "1"
    assert body["replayed"] is False
    uuid.UUID(body["batch_id"])
    assert body["rejected"] == []
    assert [a["index"] for a in body["accepted"]] == [0, 1, 2, 3]
    assert [a["event_id"] for a in body["accepted"]] == ["evt-c-a", "evt-u-a", "evt-e-a", "evt-c-b"]
    assert [a["op"] for a in body["accepted"]] == ["create", "update", "end", "create"]
    assert [a["run_id"] for a in body["accepted"]] == [run_a, run_a, run_a, run_b]
    for item in body["accepted"]:
        uuid.UUID(item["job_id"])
    # All jobs enqueued in event order with batch_id recorded.
    rows = jobs()
    assert [j.seq for j in rows] == sorted(j.seq for j in rows)
    assert [j.event_id for j in rows] == ["evt-c-a", "evt-u-a", "evt-e-a", "evt-c-b"]
    assert all(str(j.batch_id) == body["batch_id"] for j in rows)

    stats = drain()
    assert stats["succeeded"] == 4 and stats["dead_letter"] == 0
    detail_a = admin.client.get(f"/api/v1/runs/{run_a}?project_id={project['id']}").json()["run"]
    assert detail_a["status"] == "succeeded"
    assert detail_a["outputs"] == {"final": True}
    assert detail_a["metadata"] == {"m": 1}
    detail_b = admin.client.get(f"/api/v1/runs/{run_b}?project_id={project['id']}").json()["run"]
    assert detail_b["status"] == "succeeded" and detail_b["run_type"] == "llm"


def test_batch_partial_rejects_are_independent(admin, project, api_key, drain):
    good_run, good_trace = new_run_ids()
    events = [
        {"op": "create", "event_id": "e0", "run": {"id": good_run, "trace_id": good_trace, "name": "good", "run_type": "agent"}},
        {"op": "create", "event_id": "e1", "run": {"id": "run-missing-name-1", "trace_id": uuid.uuid4().hex, "run_type": "agent"}},
        {"op": "bogus", "event_id": "e2", "run_id": "run-x-12345"},
        {"op": "update", "event_id": "e3", "patch": {"outputs": {"x": 1}}},
        {"op": "end", "event_id": "e4", "run_id": "run-x-12345", "end": {"status": "running"}},
        "not-an-object",
        {"op": "create", "event_id": "e6", "run": {"name": "badtype", "run_type": "bogus"}},
        {"op": "update", "event_id": "e7", "run_id": "run-x-12345", "patch": {"outputs": {"partial": True}}},
        {"op": "end", "event_id": "e8", "run_id": "run-x-12345"},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202
    body = resp.json()
    accepted_idx = [a["index"] for a in body["accepted"]]
    rejected_idx = [r["index"] for r in body["rejected"]]
    assert accepted_idx == [0, 7, 8]
    assert rejected_idx == [1, 2, 3, 4, 5, 6]

    rej = {r["index"]: r for r in body["rejected"]}
    assert rej[1]["error"]["code"] == "validation_error"
    assert rej[1]["error"]["field"] == "name"
    assert rej[1]["event_id"] == "e1" and rej[1]["op"] == "create"
    assert rej[1]["run_id"] == "run-missing-name-1"  # valid client-supplied run id echoed
    assert rej[2]["error"]["field"] == "op"
    assert rej[2]["event_id"] == "e2" and rej[2]["op"] == "bogus"
    assert rej[3]["error"]["field"] == "run_id"
    assert rej[3]["op"] == "update"
    assert rej[4]["error"]["field"] == "status"
    assert rej[4]["run_id"] == "run-x-12345"
    assert rej[5]["error"]["code"] == "validation_error"
    assert "event_id" not in rej[5] and "op" not in rej[5]
    assert rej[6]["error"]["field"] == "run_type"
    assert "run_id" not in rej[6]  # no client-supplied run id; generated only on accept

    # Only valid events enqueued.
    rows = jobs()
    assert [j.event_id for j in rows] == ["e0", "e7", "e8"]
    stats = drain()
    assert stats["succeeded"] == 1 and stats["retry"] == 2
    assert run_exists(admin, project, good_run)


def test_batch_all_events_rejected_still_202(admin, project, api_key):
    events = [
        {"op": "create", "event_id": "x1", "run": {"name": "", "run_type": "agent"}},
        {"op": "update", "event_id": "x2", "run_id": "short", "patch": {}},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] == [] and len(body["rejected"]) == 2
    assert jobs() == []


def test_batch_event_id_dedupe_within_batch_returns_existing_job(admin, project, api_key, drain):
    run1, trace1 = new_run_ids()
    run2, trace2 = new_run_ids()
    events = [
        {"op": "create", "event_id": "dupe", "run": {"id": run1, "trace_id": trace1, "name": "first", "run_type": "agent"}},
        {"op": "create", "event_id": "dupe", "run": {"id": run2, "trace_id": trace2, "name": "second", "run_type": "agent"}},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202
    accepted = resp.json()["accepted"]
    assert len(accepted) == 2
    assert accepted[0]["job_id"] == accepted[1]["job_id"]  # existing job id returned
    assert accepted[1]["run_id"] == run2  # the event's own run id still echoed
    assert len(jobs()) == 1
    drain()
    assert run_exists(admin, project, run1)
    assert not run_exists(admin, project, run2)


def test_event_id_dedupe_across_requests(admin, project, api_key, drain):
    run1, trace1 = new_run_ids()
    run2, trace2 = new_run_ids()
    r1 = post_batch(api_key, admin.client, [
        {"op": "create", "event_id": "same-event", "run": {"id": run1, "trace_id": trace1, "name": "one", "run_type": "agent"}}
    ])
    assert r1.status_code == 202
    job1 = r1.json()["accepted"][0]["job_id"]
    r2 = post_batch(api_key, admin.client, [
        {"op": "create", "event_id": "same-event", "run": {"id": run2, "trace_id": trace2, "name": "two", "run_type": "agent"}}
    ])
    assert r2.status_code == 202
    assert r2.json()["replayed"] is False
    assert r2.json()["accepted"][0]["job_id"] == job1
    assert len(jobs()) == 1
    drain()
    assert run_exists(admin, project, run1)
    assert not run_exists(admin, project, run2)


def test_batch_replay_returns_stored_response_without_new_work(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    batch_id = str(uuid.uuid4())
    events = [
        {"op": "create", "event_id": "rc", "run": {"id": run_id, "trace_id": trace_id, "name": "replay.run", "run_type": "agent"}},
        {"op": "create", "event_id": "rb", "run": {"name": "", "run_type": "agent"}},
    ]
    first = post_batch(api_key, admin.client, events, batch_id=batch_id)
    assert first.status_code == 202
    body = first.json()
    assert body["replayed"] is False
    assert len(body["accepted"]) == 1 and len(body["rejected"]) == 1
    assert len(jobs()) == 1

    # Replay before the worker has run: no new jobs; identical stored response.
    replay = post_batch(api_key, admin.client, events, batch_id=batch_id)
    assert replay.status_code == 202
    rbody = replay.json()
    assert rbody["replayed"] is True
    assert rbody["batch_id"] == batch_id
    assert rbody["accepted"] == body["accepted"]
    assert rbody["rejected"] == body["rejected"]
    assert len(jobs()) == 1

    drain()
    # Replay after processing: still stored response, no re-enqueue.
    replay2 = post_batch(api_key, admin.client, events, batch_id=batch_id)
    assert replay2.status_code == 202 and replay2.json()["replayed"] is True
    assert len(jobs()) == 1
    assert run_exists(admin, project, run_id)
    with SessionLocal() as s:
        stored = s.execute(select(IngestionBatch)).scalars().all()
        assert len(stored) == 1
        assert str(stored[0].batch_id) == batch_id
        # Stored response has replayed=false; replay only flips it in the response.
        assert stored[0].response["replayed"] is False


def test_batch_events_without_event_id_get_generated_ids(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    events = [
        {"op": "create", "run": {"id": run_id, "trace_id": trace_id, "name": "no-event-id", "run_type": "agent"}},
        {"op": "create", "run": {"name": "no-event-id-2", "run_type": "agent"}},
        {"op": "end", "run_id": run_id},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202
    accepted = resp.json()["accepted"]
    assert len(accepted) == 3
    for item in accepted:
        assert isinstance(item["event_id"], str) and len(item["event_id"]) >= 16
    ids = [item["event_id"] for item in accepted]
    assert len(set(ids)) == 3
    drain()
    assert run_exists(admin, project, run_id)
    run = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").json()["run"]
    assert run["status"] == "succeeded"


def test_batch_create_generates_ids(admin, project, api_key, drain):
    resp = post_batch(api_key, admin.client, [
        {"op": "create", "event_id": "gen", "run": {"name": "generated", "run_type": "custom"}}
    ])
    assert resp.status_code == 202
    run_id = resp.json()["accepted"][0]["run_id"]
    assert len(run_id) == 32
    drain()
    assert run_exists(admin, project, run_id)
    assert len(jobs()) == 1


def test_batch_data_format_version(admin, project, api_key):
    for extra, expected in (
        ({"data_format_version": "2"}, 400),
        ({"data_format_version": 1}, 400),
        ({}, 400),
        ({"data_format_version": None}, 400),
    ):
        body = {"events": [], **extra}
        resp = admin.client.post("/api/v1/runs/batch", headers=api_key["headers"], json=body)
        assert resp.status_code == expected, (extra, resp.text)
        assert resp.json()["error"]["code"] == "unsupported_data_format_version"
        assert "data_format_version" in resp.json()["error"]["fields"]
    assert jobs() == []


def test_batch_too_many_events(admin, project, api_key):
    events = [{"op": "end", "event_id": f"e{i}", "run_id": "run-12345678"} for i in range(501)]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "too_many_events"
    assert jobs() == []
    # Exactly the configured maximum is accepted by the envelope.
    resp = post_batch(api_key, admin.client, events[:500])
    assert resp.status_code == 202
    assert len(resp.json()["accepted"]) == 500
    assert len(jobs()) == 500


def test_batch_events_must_be_array(admin, project, api_key):
    resp = admin.client.post(
        "/api/v1/runs/batch", headers=api_key["headers"], json={"data_format_version": "1", "events": {"op": "create"}}
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "validation_error"
    assert "events" in resp.json()["error"]["fields"]


def test_batch_invalid_batch_id_422(admin, project, api_key):
    resp = post_batch(api_key, admin.client, [], batch_id="not-a-uuid")
    assert resp.status_code == 422
    assert "batch_id" in resp.json()["error"]["fields"]


def test_batch_empty_events_is_accepted(admin, project, api_key, drain):
    resp = post_batch(api_key, admin.client, [], batch_id=str(uuid.uuid4()))
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] == [] and body["rejected"] == [] and body["replayed"] is False
    # Stored for replay.
    assert post_batch(api_key, admin.client, [], batch_id=body["batch_id"]).json()["replayed"] is True


def test_batch_body_limit_413(admin, project, api_key):
    big = "x" * 1_100_000
    payload = {"data_format_version": "1", "events": [{"op": "create", "event_id": "big", "run": {"name": "big", "run_type": "agent", "inputs": {"big": big}}}]}
    raw = json.dumps(payload).encode()
    assert len(raw) > 1_048_576
    resp = admin.client.post(
        "/api/v1/runs/batch",
        headers={**api_key["headers"], "Content-Type": "application/json"},
        content=raw,
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "payload_too_large"
    assert jobs() == []


def test_batch_per_event_payload_limit_rejects_only_that_event(admin, project, api_key, override_settings, drain):
    override_settings(max_payload_bytes=2000)
    good_run, good_trace = new_run_ids()
    events = [
        {"op": "create", "event_id": "bad-big", "run": {"name": "big", "run_type": "agent", "inputs": {"a": "x" * 1000, "b": "y" * 1000}}},
        {"op": "create", "event_id": "good-small", "run": {"id": good_run, "trace_id": good_trace, "name": "small", "run_type": "agent"}},
        {"op": "update", "event_id": "bad-update", "run_id": good_run, "patch": {"outputs": {"a": "x" * 1000, "b": "y" * 1000}}},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202
    body = resp.json()
    assert [a["index"] for a in body["accepted"]] == [1]
    assert [r["index"] for r in body["rejected"]] == [0, 2]
    for rej in body["rejected"]:
        assert rej["error"]["code"] == "payload_too_large"
        assert rej["error"]["field"] == "inputs" if rej["index"] == 0 else True
        assert "payload limit" in rej["error"]["message"]
    assert body["rejected"][0]["event_id"] == "bad-big"
    assert body["rejected"][1]["event_id"] == "bad-update" and body["rejected"][1]["op"] == "update"
    assert len(jobs()) == 1
    drain()
    assert run_exists(admin, project, good_run)


def test_batch_invalid_event_id_is_rejected(admin, project, api_key):
    resp = post_batch(api_key, admin.client, [
        {"op": "create", "event_id": 12345, "run": {"name": "x", "run_type": "agent"}},
        {"op": "create", "event_id": "", "run": {"name": "x", "run_type": "agent"}},
        {"op": "create", "event_id": "x" * 201, "run": {"name": "x", "run_type": "agent"}},
    ])
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 3
    for rej in body["rejected"]:
        assert rej["error"]["field"] == "event_id"
        assert "event_id" not in rej


def test_batch_duplicate_create_run_id_in_batch_idempotent(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    events = [
        {"op": "create", "event_id": "d1", "run": {"id": run_id, "trace_id": trace_id, "name": "first", "run_type": "agent"}},
        {"op": "create", "event_id": "d2", "run": {"id": run_id, "trace_id": trace_id, "name": "second", "run_type": "agent"}},
    ]
    resp = post_batch(api_key, admin.client, events)
    assert resp.status_code == 202 and len(resp.json()["accepted"]) == 2
    stats = drain()
    assert stats["succeeded"] == 2 and stats["dead_letter"] == 0
    run = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").json()["run"]
    assert run["name"] == "first"
