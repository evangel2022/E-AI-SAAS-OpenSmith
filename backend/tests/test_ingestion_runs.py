"""Run ingestion API + worker application semantics (create/update/end, retries)."""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import ApiKey, IngestionJob, Run, Trace
from app.timeutil import iso, utcnow
from app.worker import claim_jobs, process_job, run_due_jobs
from conftest import new_run_ids, run_payload


def create(api_key, body, client):
    return client.post("/api/v1/runs", headers=api_key["headers"], json=body)


def patch(api_key, run_id, body, client):
    return client.patch(f"/api/v1/runs/{run_id}", headers=api_key["headers"], json=body)


def end(api_key, run_id, body, client):
    return client.post(f"/api/v1/runs/{run_id}/end", headers=api_key["headers"], json=body)


def get_run(client, project, run_id, admin):
    resp = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def jobs(db, **filters):
    db.expire_all()
    stmt = select(IngestionJob).order_by(IngestionJob.created_at.asc(), IngestionJob.id.asc())
    for key, value in filters.items():
        stmt = stmt.where(getattr(IngestionJob, key) == value)
    return db.execute(stmt).scalars().all()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_run_defaults_and_eventual_consistency(admin, project, api_key, client, db, drain):
    resp = create(api_key, {"name": "agent.run", "run_type": "agent"}, admin.client)
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] is True
    assert body["status"] == "accepted"
    assert len(body["run_id"]) == 32 and body["run_id"] == body["run_id"].lower()
    assert len(body["trace_id"]) == 32 and body["trace_id"] == body["trace_id"].lower()
    uuid.UUID(body["job_id"])

    # Not persisted synchronously: only the job row exists.
    assert admin.client.get(f"/api/v1/traces?project_id={project['id']}").json()["total"] == 0
    rows = jobs(db)
    assert len(rows) == 1
    job = rows[0]
    assert job.status == "queued" and job.op == "create" and job.attempts == 0
    assert job.run_id == body["run_id"] and job.trace_id == body["trace_id"]
    assert job.max_attempts == 4
    assert job.payload["name"] == "agent.run"
    assert job.payload["token_usage"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }
    assert job.payload["start_time"].endswith("Z")

    stats = drain()
    assert stats["succeeded"] == 1

    detail = get_run(admin.client, project, body["run_id"], admin)
    run = detail["run"]
    assert run["id"] == body["run_id"]
    assert run["trace_id"] == body["trace_id"]
    assert run["project_id"] == project["id"]
    assert run["name"] == "agent.run" and run["run_type"] == "agent"
    assert run["status"] == "running"
    assert run["end_time"] is None
    assert run["parent_run_id"] is None and run["thread_id"] is None
    assert run["inputs"] == {} and run["outputs"] == {} and run["error"] is None
    assert run["metadata"] == {} and run["tags"] == [] and run["events"] == []
    assert run["source"] == "sdk"
    assert run["model"] is None and run["provider"] is None
    assert run["duration_ms"] is not None and run["duration_ms"] >= 0
    assert run["cost_estimate"]["status"] == "unpriced"
    assert run["cost_estimate"]["estimated_cost"] is None
    assert run["cost_estimate"]["reason"]
    assert detail["feedback"] == []

    # Job payload is cleared after success; success is recorded with attempts.
    db.expire_all()
    job = jobs(db)[0]
    assert job.status == "succeeded" and job.attempts == 1
    assert job.payload == {}
    assert job.completed_at is not None and job.locked_at is None and job.last_error is None
    assert job.trace_id == body["trace_id"]


def test_create_with_explicit_ids_and_terminal_status(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    start = "2026-01-01T00:00:00Z"
    resp = create(
        api_key,
        {
            "id": run_id,
            "trace_id": trace_id,
            "name": "atomic.llm",
            "run_type": "llm",
            "status": "succeeded",
            "start_time": start,
            "inputs": {"prompt": "hi"},
            "outputs": {"text": "hello"},
            "metadata": {"env": "test"},
            "tags": ["a", "b"],
            "events": [{"event_id": "e1", "name": "step", "attributes": {"k": "v"}}],
            "model": "mock-llm-v1",
            "provider": "mock",
            "token_usage": {"input_tokens": 100, "output_tokens": 50},
        },
        admin.client,
    )
    assert resp.status_code == 202
    assert resp.json()["run_id"] == run_id and resp.json()["trace_id"] == trace_id
    assert drain()["succeeded"] == 1

    detail = get_run(admin.client, project, run_id, admin)
    run = detail["run"]
    assert run["status"] == "succeeded"
    # Terminal create without end_time => end_time == start_time.
    assert run["start_time"] == start and run["end_time"] == start
    assert run["duration_ms"] == 0.0
    assert run["token_usage"]["total_tokens"] == 150
    cost = run["cost_estimate"]
    assert cost["status"] == "estimated"
    # mock-llm-v1: $1.00 input / $2.00 output per million => 0.0001 + 0.0001
    assert cost["estimated_cost"] == pytest.approx(0.0002)
    assert cost["billable"] == {
        "uncached_input_tokens": 100,
        "cached_input_tokens": 0,
        "output_tokens": 50,
    }
    # Entry-specific attribution: clearly synthetic, never attributed to OpenAI.
    assert "Synthetic demo rate" in cost["price_source"]
    assert "not a real provider price" in cost["price_source"]
    assert cost["source_url"] is None
    assert cost["currency"] == "USD"
    assert cost["price_version"] == "opensmith-reference-2025-05-v1"
    assert cost["pricing"] == {
        "input_price_per_million": 1.0,
        "output_price_per_million": 2.0,
        "cached_input_price_per_million": 0.5,
    }
    trace_detail = admin.client.get(
        f"/api/v1/traces/{trace_id}?project_id={project['id']}"
    ).json()
    assert trace_detail["trace"]["status"] == "succeeded"

    # Event normalised to include a time (Z).
    assert run["events"][0]["event_id"] == "e1"
    assert run["events"][0]["name"] == "step"
    assert run["events"][0]["time"].endswith("Z")
    assert run["events"][0]["attributes"] == {"k": "v"}


def test_create_openai_model_cost_uses_entry_specific_attribution(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    resp = create(
        api_key,
        run_payload(
            run_id,
            trace_id,
            run_type="llm",
            status="succeeded",
            model="gpt-4o-mini",
            provider="openai",
            token_usage={
                "input_tokens": 1000,
                "output_tokens": 500,
                "cached_tokens": 200,
                "reasoning_tokens": 100,
            },
        ),
        admin.client,
    )
    assert resp.status_code == 202
    drain()
    run = get_run(admin.client, project, run_id, admin)["run"]
    cost = run["cost_estimate"]
    # 800 uncached*0.15 + 200 cached*0.075 + 500 output*0.60 (reasoning is a
    # subset of output and is not added again) = 0.000435
    assert cost["status"] == "estimated"
    assert cost["estimated_cost"] == pytest.approx(0.000435)
    assert cost["billable"] == {
        "uncached_input_tokens": 800,
        "cached_input_tokens": 200,
        "output_tokens": 500,
    }
    assert cost["price_source"] == "OpenAI published standard-tier API list price (reference; not a vendor bill)"
    assert cost["source_url"] == "https://openai.com/api/pricing/"
    assert "not a vendor bill" in cost["price_source"]
    assert run["token_usage"]["total_tokens"] == 1500
    assert run["token_usage"]["reasoning_tokens"] == 100


def test_create_with_unknown_model_is_unpriced_never_zero(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    resp = create(
        api_key,
        run_payload(
            run_id,
            trace_id,
            run_type="llm",
            status="succeeded",
            model="totally-unknown-model",
            provider="acme",
            token_usage={"input_tokens": 100, "output_tokens": 100},
        ),
        admin.client,
    )
    assert resp.status_code == 202
    drain()
    cost = get_run(admin.client, project, run_id, admin)["run"]["cost_estimate"]
    assert cost["status"] == "unpriced"
    assert cost["estimated_cost"] is None
    assert "not in the bundled reference price table" in cost["reason"]


def test_create_known_model_without_usage_is_unpriced(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        api_key,
        run_payload(run_id, trace_id, run_type="llm", status="succeeded", model="gpt-4o", provider="openai"),
        admin.client,
    )
    drain()
    cost = get_run(admin.client, project, run_id, admin)["run"]["cost_estimate"]
    assert cost["status"] == "unpriced"
    assert cost["estimated_cost"] is None
    assert "No token usage reported" in cost["reason"]
    # Entry-specific attribution still applies for a known model.
    assert cost["source_url"] == "https://openai.com/api/pricing/"


def test_create_with_unknown_provider_is_unpriced(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        api_key,
        run_payload(
            run_id,
            trace_id,
            run_type="llm",
            status="succeeded",
            model="gpt-4o",
            provider="some-other-vendor",
            token_usage={"input_tokens": 10, "output_tokens": 10},
        ),
        admin.client,
    )
    drain()
    cost = get_run(admin.client, project, run_id, admin)["run"]["cost_estimate"]
    assert cost["status"] == "unpriced" and cost["estimated_cost"] is None
    assert "some-other-vendor" in cost["reason"]


def test_create_accepts_x_api_key_header(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    resp = admin.client.post(
        "/api/v1/runs",
        headers={"X-API-Key": api_key["key"]},
        json=run_payload(run_id, trace_id, status="succeeded"),
    )
    assert resp.status_code == 202
    drain()
    assert get_run(admin.client, project, run_id, admin)["run"]["id"] == run_id


def test_create_ignores_unknown_fields(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    resp = create(
        api_key,
        run_payload(run_id, trace_id, status="succeeded", future_field={"x": 1}),
        admin.client,
    )
    assert resp.status_code == 202
    drain()
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert "future_field" not in run


# ---------------------------------------------------------------------------
# Update merge rules / events / token usage
# ---------------------------------------------------------------------------


def test_update_merge_rules(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        api_key,
        run_payload(
            run_id,
            trace_id,
            inputs={"prompt": "first"},
            outputs={"partial": 1},
            metadata={"a": 1, "b": 2},
            tags=["one", "two"],
            events=[{"event_id": "e1", "name": "step1", "attributes": {"n": 1}}],
            model="gpt-4o-mini",
            provider="openai",
            token_usage={"input_tokens": 1000, "output_tokens": 100},
        ),
        admin.client,
    )
    drain()

    resp = patch(
        api_key,
        run_id,
        {
            "name": "renamed.run",
            "inputs": {"prompt": "second"},
            "outputs": {"partial": 2},
            "metadata": {"b": 20, "c": 30},
            "tags": ["three"],
            "events": [
                {"event_id": "e1", "name": "duplicate-should-be-ignored"},
                {"event_id": "e2", "name": "step2"},
                {"name": "no-id-event"},
            ],
            "token_usage": {"output_tokens": 500, "cached_tokens": 200},
        },
        admin.client,
    )
    assert resp.status_code == 202
    assert drain()["succeeded"] == 1
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["name"] == "renamed.run"
    assert run["inputs"] == {"prompt": "second"}  # replaced
    assert run["outputs"] == {"partial": 2}  # replaced
    assert run["metadata"] == {"a": 1, "b": 20, "c": 30}  # shallow merge
    assert run["tags"] == ["three"]  # replaced
    names = [e["name"] for e in run["events"]]
    assert names == ["step1", "step2", "no-id-event"]  # appended, event_id deduped
    # token_usage shallow merge; total recomputed from merged input+output.
    assert run["token_usage"] == {
        "input_tokens": 1000,
        "output_tokens": 500,
        "total_tokens": 1500,
        "cached_tokens": 200,
        "reasoning_tokens": 0,
    }
    # cost recomputed on each mutation (1000 in, 200 cached, 500 out -> 0.000435)
    assert run["cost_estimate"]["estimated_cost"] == pytest.approx(0.000435)
    # name update propagates to trace name (single root).
    trace = get_run(admin.client, project, run_id, admin)
    assert admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}").json()["trace"]["name"] == "renamed.run"


def test_update_explicit_nulls_and_replacement(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        api_key,
        run_payload(
            run_id,
            trace_id,
            inputs={"x": 1},
            outputs={"y": 1},
            error={"message": "boom"},
            model="gpt-4o",
            provider="openai",
            token_usage={"input_tokens": 10, "output_tokens": 5},
        ),
        admin.client,
    )
    drain()
    resp = patch(
        api_key,
        run_id,
        {"inputs": None, "outputs": {"z": 2}, "error": None, "model": None, "provider": None},
        admin.client,
    )
    assert resp.status_code == 202
    drain()
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["inputs"] is None
    assert run["outputs"] == {"z": 2}
    assert run["error"] is None
    assert run["model"] is None and run["provider"] is None
    # Now unpriced (model removed), never zero.
    assert run["cost_estimate"]["status"] == "unpriced"
    assert run["cost_estimate"]["estimated_cost"] is None


def test_invalid_patch_bodies_rejected(admin, project, api_key):
    run_id, trace_id = new_run_ids()
    cases = [
        {"metadata": None},
        {"tags": None},
        {"events": None},
        {"name": None},
        {"status": None},
        {"start_time": None},
        {"name": ""},
        {"status": "bogus"},
        {"tags": "not-a-list"},
    ]
    for body in cases:
        resp = patch(api_key, run_id, body, admin.client)
        assert resp.status_code == 422, (body, resp.text)
        assert resp.json()["error"]["code"] == "validation_error", (body, resp.text)
    with SessionLocal() as s:
        assert s.execute(select(IngestionJob)).scalars().all() == []


# ---------------------------------------------------------------------------
# End / terminal semantics / invalid transitions
# ---------------------------------------------------------------------------


def test_end_defaults_to_succeeded_and_empty_body_allowed(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id), admin.client)
    drain()
    resp = admin.client.post(f"/api/v1/runs/{run_id}/end", headers=api_key["headers"])
    assert resp.status_code == 202
    body = resp.json()
    assert body["accepted"] is True and body["run_id"] == run_id
    drain()
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded"
    assert run["end_time"] is not None
    trace = admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}").json()
    assert trace["trace"]["status"] == "succeeded"
    assert trace["trace"]["end_time"] == run["end_time"]


def test_end_accepts_explicit_status_and_end_time(admin, project, api_key, drain):
    for status in ("failed", "cancelled", "interrupted"):
        run_id, trace_id = new_run_ids()
        create(api_key, run_payload(run_id, trace_id), admin.client)
        drain()
        resp = end(
            api_key,
            run_id,
            {
                "status": status,
                "end_time": "2026-02-01T00:00:02Z",
                "error": {"message": "nope"} if status == "failed" else None,
                "outputs": {"x": 1},
            },
            admin.client,
        )
        assert resp.status_code == 202
        drain()
        run = get_run(admin.client, project, run_id, admin)["run"]
        assert run["status"] == status
        assert run["end_time"] == "2026-02-01T00:00:02Z"
        trace = admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}").json()["trace"]
        assert trace["status"] == status
        if status == "failed":
            assert run["error"] == {"message": "nope"}


def test_end_rejects_non_terminal_status(admin, project, api_key):
    run_id, trace_id = new_run_ids()
    for status in ("running", "pending"):
        resp = end(api_key, run_id, {"status": status}, admin.client)
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "validation_error"
        assert "status" in resp.json()["error"]["fields"]


def test_patch_to_terminal_sets_end_time(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id), admin.client)
    drain()
    resp = patch(
        api_key,
        run_id,
        {"status": "failed", "error": {"message": "err", "type": "E"}, "outputs": {"partial": "final"}},
        admin.client,
    )
    assert resp.status_code == 202
    drain()
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "failed"
    assert run["end_time"] is not None
    assert run["error"] == {"message": "err", "type": "E"}
    assert run["outputs"] == {"partial": "final"}


def test_first_terminal_wins_and_late_data_updates_are_applied(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id, outputs={"a": 1}), admin.client)
    drain()
    assert end(api_key, run_id, {"status": "succeeded", "outputs": {"final": "v1"}}, admin.client).status_code == 202
    drain()
    first = get_run(admin.client, project, run_id, admin)["run"]
    first_end = first["end_time"]
    assert first["status"] == "succeeded"

    # Late end with another terminal status + data: status/end_time stay,
    # data fields are merged/applied.
    assert (
        end(
            api_key,
            run_id,
            {
                "status": "failed",
                "end_time": "2030-01-01T00:00:00Z",
                "outputs": {"final": "v2"},
                "metadata": {"late": True},
                "tags": ["late"],
                "events": [{"event_id": "late-e", "name": "late"}],
                "token_usage": {"input_tokens": 7, "output_tokens": 3},
            },
            admin.client,
        ).status_code
        == 202
    )
    assert drain()["succeeded"] == 1
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded"  # first terminal state wins
    assert run["end_time"] == first_end  # first end_time kept
    assert run["outputs"] == {"final": "v2"}  # late outputs applied
    assert run["metadata"] == {"late": True}
    assert run["tags"] == ["late"]
    assert [e["name"] for e in run["events"]] == ["late"]
    assert run["token_usage"]["input_tokens"] == 7 and run["token_usage"]["total_tokens"] == 10

    # Late PATCH with name/inputs/model and a terminal status: data applied,
    # status/end unchanged.
    assert (
        patch(
            api_key,
            run_id,
            {"status": "cancelled", "inputs": {"late_input": 1}, "model": "gpt-4o", "provider": "openai",
             "token_usage": {"input_tokens": 1000, "output_tokens": 100}},
            admin.client,
        ).status_code
        == 202
    )
    assert drain()["succeeded"] == 1
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded" and run["end_time"] == first_end
    assert run["inputs"] == {"late_input": 1}
    assert run["model"] == "gpt-4o"
    assert run["token_usage"]["total_tokens"] == 1100
    assert run["cost_estimate"]["status"] == "estimated"
    assert run["cost_estimate"]["estimated_cost"] == pytest.approx(1000 * 2.5 / 1e6 + 100 * 10 / 1e6)


def test_patch_non_terminal_status_on_terminal_run_dead_letters(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id), admin.client)
    drain()
    end(api_key, run_id, {"status": "succeeded"}, admin.client)
    drain()
    before = get_run(admin.client, project, run_id, admin)["run"]
    resp = patch(api_key, run_id, {"status": "running", "outputs": {"should_not": "apply"}}, admin.client)
    assert resp.status_code == 202  # accepted; outcome is a dead-letter job
    stats = drain()
    assert stats["dead_letter"] == 1
    db.expire_all()
    dead = jobs(db, op="update")[-1]
    assert dead.status == "dead_letter"
    assert dead.last_error.startswith("invalid_transition")
    assert dead.payload == {}
    after = get_run(admin.client, project, run_id, admin)["run"]
    assert after["status"] == "succeeded" and after["outputs"] == before["outputs"]
    assert after["end_time"] == before["end_time"]


def test_end_on_terminal_is_idempotent(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id), admin.client)
    drain()
    end(api_key, run_id, {"status": "succeeded", "outputs": {"v": 1}, "events": [{"event_id": "e", "name": "x"}]}, admin.client)
    drain()
    before = get_run(admin.client, project, run_id, admin)["run"]
    # Same payload again (duplicate delivery): no structural change.
    end(api_key, run_id, {"status": "succeeded", "outputs": {"v": 1}, "events": [{"event_id": "e", "name": "x"}]}, admin.client)
    assert drain()["succeeded"] == 1
    after = get_run(admin.client, project, run_id, admin)["run"]
    assert after["status"] == before["status"]
    assert after["end_time"] == before["end_time"]
    assert after["outputs"] == {"v": 1}
    assert [e["event_id"] for e in after["events"]] == ["e"]


# ---------------------------------------------------------------------------
# Idempotency / out-of-order / retries / dead letters
# ---------------------------------------------------------------------------


def test_duplicate_create_is_idempotent_first_write_wins(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    assert create(api_key, run_payload(run_id, trace_id, name="first.name", inputs={"v": 1}), admin.client).status_code == 202
    assert create(api_key, run_payload(run_id, trace_id, name="second.name", inputs={"v": 2}), admin.client).status_code == 202
    stats = drain()
    assert stats["succeeded"] == 2
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["name"] == "first.name" and run["inputs"] == {"v": 1}
    db.expire_all()
    assert len(jobs(db, op="create")) == 2
    assert all(j.status == "succeeded" for j in jobs(db))
    assert admin.client.get(f"/api/v1/traces?project_id={project['id']}").json()["total"] == 1


def test_conflicting_trace_id_for_same_run_dead_letters(admin, project, api_key, db, drain):
    run_id = uuid.uuid4().hex
    trace_a = uuid.uuid4().hex
    trace_b = uuid.uuid4().hex
    assert create(api_key, run_payload(run_id, trace_a, status="succeeded"), admin.client).status_code == 202
    assert create(api_key, run_payload(run_id, trace_b, status="succeeded"), admin.client).status_code == 202
    stats = drain()
    assert stats["succeeded"] == 1 and stats["dead_letter"] == 1
    db.expire_all()
    all_jobs = jobs(db, op="create")
    assert [j.status for j in all_jobs] == ["succeeded", "dead_letter"]
    assert all_jobs[1].last_error.startswith("run_conflict")
    assert all_jobs[1].payload == {}
    # Trace B was never created.
    assert admin.client.get(f"/api/v1/traces/{trace_b}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/traces/{trace_a}?project_id={project['id']}").status_code == 200


def test_update_before_create_retries_then_applies(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    assert patch(api_key, run_id, {"outputs": {"early": True}, "metadata": {"m": 1}}, admin.client).status_code == 202
    now = utcnow()
    time.sleep(0.01)
    assert create(api_key, run_payload(run_id, trace_id, outputs={"initial": True}), admin.client).status_code == 202

    # First pass: the early update is attempted before create exists.
    first_now = utcnow() + timedelta(seconds=1)
    stats = drain(now=first_now)
    assert stats["succeeded"] == 1 and stats["retry"] == 1
    db.expire_all()
    update_job = jobs(db, op="update")[0]
    assert update_job.status == "queued" and update_job.attempts == 1
    assert update_job.last_error.startswith("run_not_found")
    assert update_job.available_at > first_now
    assert update_job.payload != {}

    # Second pass (after backoff): update applies on top of the created run.
    later = first_now + timedelta(seconds=1)
    stats2 = drain(now=later)
    assert stats2["succeeded"] == 1
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["outputs"] == {"early": True}
    assert run["metadata"] == {"m": 1}
    db.expire_all()
    update_job = jobs(db, op="update")[0]
    assert update_job.status == "succeeded" and update_job.attempts == 2 and update_job.payload == {}


def test_missing_run_exhausts_attempts_and_dead_letters(admin, project, api_key, db, drain):
    run_id, trace_id = new_run_ids()
    assert patch(api_key, run_id, {"outputs": {"x": 1}}, admin.client).status_code == 202
    base = utcnow() + timedelta(seconds=1)
    outcomes = []
    for i in range(4):
        outcomes.append(drain(now=base + timedelta(seconds=i))["retry" if i < 3 else "dead_letter"])
    assert outcomes == [1, 1, 1, 1]
    db.expire_all()
    job = jobs(db, op="update")[0]
    assert job.status == "dead_letter"
    assert job.attempts == 4 and job.max_attempts == 4
    assert job.last_error.startswith("run_not_found")
    assert job.payload == {}
    assert job.completed_at is not None
    # Nothing was persisted.
    assert admin.client.get(f"/api/v1/traces?project_id={project['id']}").json()["total"] == 0
    assert admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").status_code == 404


def test_backoff_is_bounded_exponential(db, drain, admin, project, api_key):
    from app.worker import backoff_seconds

    settings = get_settings()
    assert backoff_seconds(1, settings) == pytest.approx(0.05)
    assert backoff_seconds(2, settings) == pytest.approx(0.1)
    assert backoff_seconds(3, settings) == pytest.approx(0.2)
    assert backoff_seconds(4, settings) == pytest.approx(0.2)  # capped at max
    run_id, trace_id = new_run_ids()
    patch(api_key, run_id, {"name": "x"}, admin.client)
    base = utcnow() + timedelta(seconds=1)
    drain(now=base)
    db.expire_all()
    job = jobs(db)[0]
    assert job.available_at == base + timedelta(seconds=0.05)


def test_update_then_end_before_create_both_apply(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    assert patch(api_key, run_id, {"outputs": {"step": 1}}, admin.client).status_code == 202
    assert end(api_key, run_id, {"outputs": {"step": 2}}, admin.client).status_code == 202
    assert create(api_key, run_payload(run_id, trace_id, outputs={"step": 0}), admin.client).status_code == 202
    now = utcnow() + timedelta(seconds=1)
    drain(now=now)
    # Two early jobs are retried; create succeeds.
    later = now + timedelta(seconds=2)
    drain(now=later)
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded"
    assert run["outputs"] == {"step": 2}  # update then end (available_at order)


def test_reordered_concurrent_processing_converges_to_enqueue_order(admin, project, api_key, db, drain):
    """Even if end(seq3) is applied before update(seq2), the newer end wins.

    We claim the batch jobs and deliberately process them in reverse order
    (simulating two worker threads racing).  The run must still converge to
    outputs={"final": True}; the stale update may only fill missing
    metadata/token fields and append events, never overwrite newer data.
    """

    run_id, trace_id = new_run_ids()
    batch = {
        "data_format_version": "1",
        "events": [
            {
                "op": "create",
                "event_id": "c1",
                "run": {
                    "id": run_id,
                    "trace_id": trace_id,
                    "name": "ordered.run",
                    "run_type": "agent",
                    "outputs": {"initial": True},
                    "metadata": {"base": 1},
                },
            },
            {
                "op": "update",
                "event_id": "u1",
                "run_id": run_id,
                "patch": {
                    "status": "running",
                    "outputs": {"partial": True},
                    "metadata": {"from_update": 1},
                    "events": [{"event_id": "ue", "name": "u"}],
                    "token_usage": {"input_tokens": 5},
                },
            },
            {
                "op": "end",
                "event_id": "e1",
                "run_id": run_id,
                "end": {
                    "status": "succeeded",
                    "outputs": {"final": True},
                    "metadata": {"from_end": 1},
                },
            },
        ],
    }
    resp = admin.client.post("/api/v1/runs/batch", headers=api_key["headers"], json=batch)
    assert resp.status_code == 202
    assert len(resp.json()["accepted"]) == 3

    settings = get_settings()
    t0 = utcnow() + timedelta(seconds=1)
    with SessionLocal() as s:
        claimed = claim_jobs(s, settings, "test-worker", limit=10, now=t0)
    assert [j.op for j in claimed] == ["create", "update", "end"]
    by_op = {j.op: j for j in claimed}

    # Round 1: update & end race ahead of create -> missing-run retries; create wins.
    assert process_job(settings, by_op["end"].id, "test-worker", now=t0) == "retry"
    assert process_job(settings, by_op["update"].id, "test-worker", now=t0) == "retry"
    assert process_job(settings, by_op["create"].id, "test-worker", now=t0) == "succeeded"

    # Round 2: both retries are due. Process end FIRST, then the stale update.
    t1 = t0 + timedelta(seconds=2)
    with SessionLocal() as s:
        retried = claim_jobs(s, settings, "test-worker", limit=10, now=t1)
    assert [j.op for j in retried] == ["update", "end"]
    assert process_job(settings, retried[1].id, "test-worker", now=t1) == "succeeded"
    # The stale update (seq2 < last_job_seq=3) must NOT trigger invalid_transition
    # and must NOT overwrite outputs/status/metadata written by end.
    assert process_job(settings, retried[0].id, "test-worker", now=t1) == "succeeded"

    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded"
    assert run["outputs"] == {"final": True}
    assert run["metadata"] == {"base": 1, "from_end": 1, "from_update": 1}
    assert run["token_usage"]["input_tokens"] == 5
    assert [e["event_id"] for e in run["events"]] == ["ue"]
    assert run["cost_estimate"]["status"] == "unpriced"

    # No job dead-lettered; all three succeeded.
    db.expire_all()
    assert sorted(j.status for j in jobs(db)) == ["succeeded", "succeeded", "succeeded"]

    # A genuinely later update (higher seq) still applies to the terminal run.
    assert patch(api_key, run_id, {"outputs": {"late": True}}, admin.client).status_code == 202
    assert drain()["succeeded"] == 1
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["outputs"] == {"late": True}
    assert run["status"] == "succeeded"


def test_batch_in_order_create_update_end_keeps_final_outputs(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    batch = {
        "data_format_version": "1",
        "events": [
            {"op": "create", "event_id": "c", "run": {"id": run_id, "trace_id": trace_id, "name": "r", "run_type": "agent"}},
            {"op": "update", "event_id": "u", "run_id": run_id, "patch": {"outputs": {"partial": True}}},
            {"op": "end", "event_id": "e", "run_id": run_id, "end": {"status": "succeeded", "outputs": {"final": True}}},
        ],
    }
    resp = admin.client.post("/api/v1/runs/batch", headers=api_key["headers"], json=batch)
    assert resp.status_code == 202
    assert len(resp.json()["accepted"]) == 3 and resp.json()["rejected"] == []
    stats = drain()
    assert stats["succeeded"] == 3 and stats["dead_letter"] == 0
    run = get_run(admin.client, project, run_id, admin)["run"]
    assert run["status"] == "succeeded"
    assert run["outputs"] == {"final": True}


# ---------------------------------------------------------------------------
# Auth / project state / request limits
# ---------------------------------------------------------------------------


def test_api_key_auth_failures(admin, project, api_key, db):
    body = {"name": "x", "run_type": "agent"}
    cases = [
        ({}, 401, "invalid_api_key"),
        ({"Authorization": "Bearer osm_live_not-a-real-key"}, 401, "invalid_api_key"),
        ({"Authorization": "Basic abc"}, 401, "invalid_api_key"),
        ({"X-API-Key": "garbage"}, 401, "invalid_api_key"),
    ]
    for headers, status, code in cases:
        resp = admin.client.post("/api/v1/runs", headers=headers, json=body)
        assert resp.status_code == status, (headers, resp.text)
        assert resp.json()["error"]["code"] == code
    # Wrong header on PATCH/end/batch too.
    for method, path in (
        ("PATCH", "/api/v1/runs/aaaaaaaa"),
        ("POST", "/api/v1/runs/aaaaaaaa/end"),
        ("POST", "/api/v1/runs/batch"),
    ):
        resp = admin.client.request(method, path, headers={"Authorization": "Bearer nope"}, json={})
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "invalid_api_key"


def test_revoked_key_is_rejected(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    assert create(api_key, run_payload(run_id, trace_id), admin.client).status_code == 202
    drain()
    assert admin.client.delete(
        f"/api/v1/projects/{project['id']}/api-keys/{api_key['api_key']['id']}"
    ).status_code == 200
    resp = admin.client.post("/api/v1/runs", headers=api_key["headers"], json={"name": "x", "run_type": "agent"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"


def test_key_without_ingest_scope_gets_403(admin, project, api_key, db):
    row = db.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(api_key["api_key"]["id"]))).scalar_one()
    row.scopes = ["read"]
    db.commit()
    resp = admin.client.post("/api/v1/runs", headers=api_key["headers"], json={"name": "x", "run_type": "agent"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "api_key_scope"


def test_archived_project_rejects_ingestion_writes(admin, project, api_key, client):
    assert (
        admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "archived"}).status_code
        == 200
    )
    run_id, trace_id = new_run_ids()
    resp = create(api_key, run_payload(run_id, trace_id), admin.client)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "project_archived"
    assert patch(api_key, run_id, {"name": "x"}, admin.client).status_code == 409
    assert end(api_key, run_id, {}, admin.client).status_code == 409
    batch = admin.client.post(
        "/api/v1/runs/batch",
        headers=api_key["headers"],
        json={"data_format_version": "1", "events": [{"op": "create", "event_id": "e", "run": {"name": "a", "run_type": "agent"}}]},
    )
    assert batch.status_code == 409 and batch.json()["error"]["code"] == "project_archived"
    # Re-activating allows writes again.
    admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "active"})
    assert create(api_key, run_payload(run_id, trace_id), admin.client).status_code == 202


def test_last_used_at_is_updated_on_ingestion(admin, project, api_key, client, db):
    key_id = uuid.UUID(api_key["api_key"]["id"])
    assert admin.client.get(f"/api/v1/projects/{project['id']}/api-keys").json()["items"][0]["last_used_at"] is None
    run_id, trace_id = new_run_ids()
    create(api_key, run_payload(run_id, trace_id), admin.client)
    db.expire_all()
    row = db.execute(select(ApiKey).where(ApiKey.id == key_id)).scalar_one()
    assert row.last_used_at is not None


def test_validation_errors_use_422_fields(admin, project, api_key):
    cases = [
        ({"run_type": "agent"}, "name"),
        ({"name": "x"}, "run_type"),
        ({"name": "x", "run_type": "bogus"}, "run_type"),
        ({"name": "x", "run_type": "agent", "trace_id": "short"}, "trace_id"),
        ({"name": "x", "run_type": "agent", "parent_run_id": "bad id!"}, "parent_run_id"),
        ({"name": "x", "run_type": "agent", "thread_id": "bad thread id"}, "thread_id"),
        ({"name": "x", "run_type": "agent", "status": "nope"}, "status"),
        ({"name": "x", "run_type": "agent", "start_time": "not-a-date"}, "start_time"),
        ({"name": "x", "run_type": "agent", "token_usage": {"input_tokens": -1}}, "token_usage.input_tokens"),
    ]
    for body, field in cases:
        resp = create(api_key, body, admin.client)
        assert resp.status_code == 422, (body, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "validation_error"
        assert field in err["fields"], (body, err)


def test_malformed_and_non_object_bodies(admin, project, api_key):
    r = admin.client.post("/api/v1/runs", headers={**api_key["headers"], "Content-Type": "application/json"}, content=b"{not json")
    assert r.status_code == 400 and r.json()["error"]["code"] == "validation_error"
    r = admin.client.post("/api/v1/runs", headers=api_key["headers"], json=[1, 2, 3])
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    run_id, trace_id = new_run_ids()
    r = admin.client.patch(f"/api/v1/runs/{run_id}", headers=api_key["headers"], content=b"")
    assert r.status_code == 400
    r = admin.client.post(f"/api/v1/runs/{run_id}/end", headers={**api_key["headers"], "Content-Type": "application/json"}, content=b"{bad")
    assert r.status_code == 400
    r = admin.client.patch("/api/v1/runs/not a valid id", headers=api_key["headers"], json={"name": "x"})
    assert r.status_code == 422 and "run_id" in r.json()["error"]["fields"]


def test_single_run_body_limit_413(admin, project, api_key):
    big = "x" * 600_000
    r = admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], content=('{"name":"x","run_type":"agent","inputs":{"big":"' + big + '"}}').encode()
    )
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_per_run_payload_limit_413_on_create_update_end(admin, project, api_key, override_settings):
    override_settings(max_payload_bytes=2000)
    run_id, trace_id = new_run_ids()
    large_inputs = {"a": "x" * 1500, "b": "y" * 1500}
    r = create(api_key, run_payload(run_id, trace_id, inputs=large_inputs), admin.client)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    # Create a tiny run, then oversize update / end payloads.
    assert create(api_key, run_payload(run_id, trace_id), admin.client).status_code == 202
    r = patch(api_key, run_id, {"outputs": large_inputs}, admin.client)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"
    r = end(api_key, run_id, {"outputs": large_inputs}, admin.client)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"
    # No job was enqueued by the rejected requests (only the tiny create).
    with SessionLocal() as s:
        assert len(s.execute(select(IngestionJob)).scalars().all()) == 1
