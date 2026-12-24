"""Feedback: dual auth, source rules, idempotency, validation, listing, deletion."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import func, select

from app.models import Feedback
from app.timeutil import utcnow
from conftest import login, new_run_ids, run_payload


def seed_run(admin, api_key, drain, *, status="succeeded", thread="fb-thread", name="fb.run"):
    run_id, trace_id = new_run_ids()
    resp = admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(run_id, trace_id, status=status, thread_id=thread, name=name),
    )
    assert resp.status_code == 202
    drain()
    return run_id, trace_id


def fb_count(db):
    db.expire_all()
    return int(db.execute(select(func.count()).select_from(Feedback)).scalar_one())


# ---------------------------------------------------------------------------
# Creation + attribution
# ---------------------------------------------------------------------------


def test_api_key_feedback_is_programmatic(admin, project, api_key, db, drain):
    run_id, trace_id = seed_run(admin, api_key, drain)
    resp = admin.client.post(
        "/api/v1/feedback",
        headers=api_key["headers"],
        json={
            "run_id": run_id,
            "key": "quality",
            "score": 1,
            "comment": "helpful",
            "metadata": {"source": "eval", "score_version": 2},
            "created_by_label": "eval-bot",
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"feedback", "deduplicated"}
    assert body["deduplicated"] is False
    fb = body["feedback"]
    assert set(fb) == {
        "id",
        "project_id",
        "run_id",
        "trace_id",
        "key",
        "score",
        "comment",
        "source",
        "created_by_user_id",
        "created_by_label",
        "metadata",
        "created_at",
    }
    uuid.UUID(fb["id"])
    assert fb["project_id"] == project["id"]
    assert fb["run_id"] == run_id and fb["trace_id"] == trace_id
    assert fb["key"] == "quality" and fb["score"] == 1 and fb["comment"] == "helpful"
    assert fb["source"] == "programmatic"
    assert fb["created_by_user_id"] is None
    assert fb["created_by_label"] == "eval-bot"
    assert fb["metadata"] == {"source": "eval", "score_version": 2}
    assert fb["created_at"].endswith("Z")
    assert fb_count(db) == 1

    # Label defaults to the API key name.
    resp2 = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "comment": "second"}
    )
    assert resp2.status_code == 201
    fb2 = resp2.json()["feedback"]
    assert fb2["created_by_label"] == api_key["api_key"]["name"]
    assert fb2["score"] is None and fb2["comment"] == "second"
    assert fb2["key"] == "quality"  # default key


def test_api_key_source_is_forced_and_user_sources_are_forbidden(admin, project, api_key, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    for source in ("user", "human"):
        resp = admin.client.post(
            "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1, "source": source}
        )
        assert resp.status_code == 403, resp.text
        assert resp.json()["error"]["code"] == "forbidden"
    # source "programmatic" is accepted (and is the same as omitting it).
    ok = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1, "source": "programmatic"}
    )
    assert ok.status_code == 201 and ok.json()["feedback"]["source"] == "programmatic"


def test_session_feedback_user_human_and_programmatic_forbidden(admin, project, api_key, member, db, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    c = member["client"]
    # default source user
    resp = c.post("/api/v1/feedback", json={"run_id": run_id, "project_id": project["id"], "score": 1, "comment": "nice"})
    assert resp.status_code == 201
    fb = resp.json()["feedback"]
    assert fb["source"] == "user"
    assert fb["created_by_user_id"] == member["user"]["id"]
    assert fb["created_by_label"] == member["user"]["name"]
    # human + label override
    resp = c.post(
        "/api/v1/feedback",
        json={"run_id": run_id, "project_id": project["id"], "score": -1, "source": "human", "created_by_label": "Reviewer A"},
    )
    assert resp.status_code == 201
    fb = resp.json()["feedback"]
    assert fb["source"] == "human" and fb["created_by_label"] == "Reviewer A"
    assert fb["score"] == -1
    # web users may not submit programmatic feedback
    denied = c.post(
        "/api/v1/feedback", json={"run_id": run_id, "project_id": project["id"], "score": 1, "source": "programmatic"}
    )
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden"
    # Session feedback requires CSRF.
    other = member["client"]
    del other.headers["X-CSRF-Token"]
    no_csrf = other.post("/api/v1/feedback", json={"run_id": run_id, "project_id": project["id"], "score": 1})
    assert no_csrf.status_code == 403 and no_csrf.json()["error"]["code"] == "csrf_failed"
    other.headers["X-CSRF-Token"] = member["csrf"]
    # The owner can also submit user feedback.
    owner = admin.client.post("/api/v1/feedback", json={"run_id": run_id, "score": 0.5, "comment": "owner"})
    assert owner.status_code == 201
    assert owner.json()["feedback"]["score"] == 0.5
    assert owner.json()["feedback"]["created_by_user_id"] == admin.user["id"]


def test_feedback_requires_score_or_non_empty_comment(admin, project, api_key, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    for payload in (
        {"run_id": run_id},
        {"run_id": run_id, "score": None, "comment": None},
        {"run_id": run_id, "comment": "   "},
        {"run_id": run_id, "score": None, "comment": ""},
    ):
        resp = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json=payload)
        assert resp.status_code == 422, (payload, resp.text)
        assert resp.json()["error"]["code"] == "validation_error"
    # score 0 alone is a valid numeric score.
    r0 = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 0})
    assert r0.status_code == 201 and r0.json()["feedback"]["score"] == 0
    # comment alone is valid; custom key allowed.
    rc = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "key": "helpfulness", "comment": "ok"}
    )
    assert rc.status_code == 201 and rc.json()["feedback"]["key"] == "helpfulness"


def test_feedback_validation_fields(admin, project, api_key, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    cases = [
        ({"run_id": "bad run id", "score": 1}, "run_id"),
        ({"run_id": run_id, "score": 1, "key": ""}, "key"),
        ({"run_id": run_id, "score": 1, "key": "k" * 101}, "key"),
        ({"run_id": run_id, "comment": "c" * 10001}, "comment"),
        ({"run_id": run_id, "score": 1, "source": "bot"}, "source"),
        ({"run_id": run_id, "score": 1, "metadata": "not-object"}, "metadata"),
        ({"run_id": run_id, "score": 1, "idempotency_key": "i" * 201}, "idempotency_key"),
        ({"run_id": run_id, "score": 1, "project_id": "not-a-uuid"}, "project_id"),
        ({"run_id": run_id, "score": 1, "created_by_label": "l" * 121}, "created_by_label"),
    ]
    for payload, field in cases:
        resp = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json=payload)
        assert resp.status_code == 422, (payload, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "validation_error" and field in err["fields"], (payload, err)
    # Malformed JSON body (NaN is not valid JSON here).
    raw = ('{"run_id":"' + run_id + '","score": NaN}').encode()
    resp = admin.client.post(
        "/api/v1/feedback", headers={**api_key["headers"], "Content-Type": "application/json"}, content=raw
    )
    assert resp.status_code == 400
    assert "validation_error" in resp.text


def test_feedback_idempotency_body_key_and_header(admin, project, api_key, db, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    payload = {"run_id": run_id, "score": 1, "comment": "once", "idempotency_key": "idem-1"}
    first = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json=payload)
    assert first.status_code == 201
    assert first.json()["deduplicated"] is False
    fid = first.json()["feedback"]["id"]

    replay = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json=payload)
    assert replay.status_code == 200
    assert replay.json()["deduplicated"] is True
    assert replay.json()["feedback"]["id"] == fid
    assert fb_count(db) == 1

    # Same idempotency key but different body => original row, no overwrite.
    replay2 = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={**payload, "score": -1, "comment": "changed"}
    )
    assert replay2.status_code == 200
    assert replay2.json()["feedback"]["id"] == fid and replay2.json()["feedback"]["score"] == 1
    assert replay2.json()["feedback"]["comment"] == "once"
    assert fb_count(db) == 1

    # A different key creates a new row.
    other = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={**payload, "idempotency_key": "idem-2"}
    )
    assert other.status_code == 201 and other.json()["feedback"]["id"] != fid

    # Idempotency-Key header fallback.
    hdr = {"Idempotency-Key": "hdr-1"}
    h1 = admin.client.post("/api/v1/feedback", headers={**api_key["headers"], **hdr}, json={"run_id": run_id, "score": 1})
    assert h1.status_code == 201 and h1.json()["deduplicated"] is False
    h2 = admin.client.post("/api/v1/feedback", headers={**api_key["headers"], **hdr}, json={"run_id": run_id, "score": 1})
    assert h2.status_code == 200 and h2.json()["deduplicated"] is True
    assert h2.json()["feedback"]["id"] == h1.json()["feedback"]["id"]
    # Too-long header fallback is rejected.
    bad = admin.client.post(
        "/api/v1/feedback",
        headers={**api_key["headers"], "Idempotency-Key": "x" * 201},
        json={"run_id": run_id, "score": 1},
    )
    assert bad.status_code == 422 and "idempotency_key" in bad.json()["error"]["fields"]


def test_feedback_idempotency_is_scoped_per_project(admin, project, api_key, make_project, make_key, db, drain):
    run_a, _ = seed_run(admin, api_key, drain)
    p2 = make_project("Feedback Project 2")
    k2 = make_key(p2["id"])
    run_b, _ = seed_run(admin, k2, drain)
    a = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_a, "score": 1, "idempotency_key": "shared-idem"}
    )
    b = admin.client.post(
        "/api/v1/feedback", headers=k2["headers"], json={"run_id": run_b, "score": 1, "idempotency_key": "shared-idem"}
    )
    assert a.status_code == 201 and b.status_code == 201
    assert a.json()["feedback"]["id"] != b.json()["feedback"]["id"]
    assert fb_count(db) == 2
    assert a.json()["feedback"]["project_id"] == project["id"]
    assert b.json()["feedback"]["project_id"] == p2["id"]


# ---------------------------------------------------------------------------
# Run existence / project rules
# ---------------------------------------------------------------------------


def test_feedback_requires_persisted_run(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    # Run is queued but not yet persisted -> 404 (feedback is not queued).
    admin.client.post(
        "/api/v1/runs", headers=api_key["headers"], json=run_payload(run_id, trace_id, status="succeeded")
    )
    queued = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1})
    assert queued.status_code == 404
    assert queued.json()["error"]["code"] == "run_not_found"
    drain()
    ok = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1})
    assert ok.status_code == 201
    assert ok.json()["feedback"]["trace_id"] == trace_id

    missing = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": "run-does-not-exist", "score": 1}
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "run_not_found"


def test_feedback_project_mismatch_and_isolation(admin, project, api_key, make_project, make_key, other_org, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    p2 = make_project("Project Two")
    # API key cannot target another project via body project_id.
    mismatch = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1, "project_id": p2["id"]}
    )
    assert mismatch.status_code == 404
    assert mismatch.json()["error"]["code"] == "project_not_found"
    # API key for p2 cannot submit feedback for p1's run.
    k2 = make_key(p2["id"])
    cross = admin.client.post("/api/v1/feedback", headers=k2["headers"], json={"run_id": run_id, "score": 1})
    assert cross.status_code == 404 and cross.json()["error"]["code"] == "run_not_found"
    # Session user: project_id must match the run's project.
    wrong = admin.client.post(
        "/api/v1/feedback", json={"run_id": run_id, "score": 1, "project_id": p2["id"]}
    )
    assert wrong.status_code == 404 and wrong.json()["error"]["code"] == "run_not_found"
    # A project from an org the user doesn't belong to is 404 project_not_found.
    inaccessible = admin.client.post(
        "/api/v1/feedback", json={"run_id": run_id, "score": 1, "project_id": other_org["project_id"]}
    )
    assert inaccessible.status_code == 404 and inaccessible.json()["error"]["code"] == "project_not_found"
    # Without project_id, the session resolves the run across accessible projects.
    ok = admin.client.post("/api/v1/feedback", json={"run_id": run_id, "score": 1})
    assert ok.status_code == 201 and ok.json()["feedback"]["project_id"] == project["id"]


def test_feedback_rejected_on_archived_project(admin, project, api_key, member, drain):
    run_id, _ = seed_run(admin, api_key, drain)
    assert admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "archived"}).status_code == 200
    r = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "project_archived"
    r = admin.client.post("/api/v1/feedback", json={"run_id": run_id, "score": 1})
    assert r.status_code == 409 and r.json()["error"]["code"] == "project_archived"


# ---------------------------------------------------------------------------
# Listing / detail inclusion / deletion
# ---------------------------------------------------------------------------


def test_feedback_listing_and_detail_inclusion(admin, project, api_key, drain):
    run_a, trace_a = seed_run(admin, api_key, drain, thread="fb-thread-1", name="a.run")
    run_b, trace_b = seed_run(admin, api_key, drain, thread="fb-thread-1", name="b.run")
    f1 = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_a, "score": 1, "comment": "one"}).json()["feedback"]
    f2 = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_a, "score": -1, "comment": "two"}).json()["feedback"]
    f3 = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_b, "score": 1, "comment": "three"}).json()["feedback"]

    listed = admin.client.get(f"/api/v1/feedback?project_id={project['id']}").json()
    assert [f["id"] for f in listed["items"]] == [f1["id"], f2["id"], f3["id"]]  # created_at ASC
    by_run = admin.client.get(f"/api/v1/feedback?project_id={project['id']}&run_id={run_a}").json()
    assert [f["id"] for f in by_run["items"]] == [f1["id"], f2["id"]]
    # run_id filter for a run with no feedback -> empty.
    assert admin.client.get(f"/api/v1/feedback?project_id={project['id']}&run_id=run-no-feedback").json()["items"] == []
    # Without project_id: all accessible feedback.
    assert len(admin.client.get("/api/v1/feedback").json()["items"]) == 3

    trace_detail = admin.client.get(f"/api/v1/traces/{trace_a}?project_id={project['id']}").json()
    assert [f["id"] for f in trace_detail["feedback"]] == [f1["id"], f2["id"]]
    run_detail = admin.client.get(f"/api/v1/runs/{run_a}?project_id={project['id']}").json()
    assert [f["id"] for f in run_detail["feedback"]] == [f1["id"], f2["id"]]
    thread_detail = admin.client.get("/api/v1/threads/fb-thread-1").json()
    assert [f["id"] for f in thread_detail["feedback"]] == [f1["id"], f2["id"], f3["id"]]

    # Wrong project_id / inaccessible project -> 404.
    assert admin.client.get(f"/api/v1/feedback?project_id={uuid.uuid4()}").status_code == 404
    other = admin.client.get(f"/api/v1/traces/{trace_a}?project_id={uuid.uuid4()}")
    assert other.status_code == 404


def test_feedback_delete_by_owner_member_outsider(admin, project, api_key, member, other_org, drain):
    run_id, trace_id = seed_run(admin, api_key, drain)
    fb = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"], json={"run_id": run_id, "score": 1, "comment": "to delete"}
    ).json()["feedback"]
    fid = fb["id"]
    # Member cannot delete.
    r = member["client"].delete(f"/api/v1/feedback/{fid}?project_id={project['id']}")
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    # Missing CSRF -> 403 (owner client has CSRF; use a fresh login without header).
    from fastapi.testclient import TestClient
    from app.main import app

    no_csrf = TestClient(app)
    login(no_csrf, admin.email, admin.password)
    del no_csrf.headers["X-CSRF-Token"]
    assert no_csrf.delete(f"/api/v1/feedback/{fid}?project_id={project['id']}").status_code == 403
    no_csrf.close()

    # Wrong project -> 404.
    assert admin.client.delete(f"/api/v1/feedback/{fid}?project_id={uuid.uuid4()}").status_code == 404
    # Unknown / malformed id -> 404.
    assert admin.client.delete(f"/api/v1/feedback/{uuid.uuid4()}?project_id={project['id']}").status_code == 404
    assert admin.client.delete(f"/api/v1/feedback/not-a-uuid?project_id={project['id']}").status_code == 404

    # Owner deletes (without project_id, resolving via the accessible project).
    r = admin.client.delete(f"/api/v1/feedback/{fid}")
    assert r.status_code == 204 and r.content == b""
    assert admin.client.get(f"/api/v1/feedback?project_id={project['id']}").json()["items"] == []
    assert admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}").json()["feedback"] == []
    # Deleting again -> 404.
    r2 = admin.client.delete(f"/api/v1/feedback/{fid}?project_id={project['id']}")
    assert r2.status_code == 404 and r2.json()["error"]["code"] == "feedback_not_found"

    # Feedback in another org is invisible and undeletable for the admin (404).
    from app.db import SessionLocal
    from app.models import Feedback, Run
    from app.security import new_uuid

    with SessionLocal() as s:
        # Create a synthetic feedback row in the other org's project (needs a run).
        other_pid = uuid.UUID(other_org["project_id"])
        run = Run(
            project_id=other_pid,
            id="run-other-org-01",
            trace_id="e" * 32,
            name="other.run",
            run_type="agent",
            status="succeeded",
            start_time=utcnow(),
            end_time=utcnow(),
            inputs={},
            outputs={},
            metadata_={},
            tags=[],
            events=[],
            token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0, "reasoning_tokens": 0},
            cost_estimate={},
            source="sdk",
        )
        from app.models import Trace

        trace = Trace(
            project_id=other_pid, id="e" * 32, start_time=utcnow(), end_time=utcnow(),
            root_run_id="run-other-org-01", name="other.run", status="succeeded",
            tags=[], metadata_={},
        )
        s.add(trace)
        s.flush()
        s.add(run)
        s.flush()
        other_fb = Feedback(
            id=new_uuid(), project_id=other_pid, run_id="run-other-org-01", trace_id="e" * 32,
            key="quality", score=1, comment="other", source="user", metadata_={}, created_at=utcnow(),
        )
        s.add(other_fb)
        s.commit()
        other_fid = str(other_fb.id)
    r3 = admin.client.delete(f"/api/v1/feedback/{other_fid}?project_id={other_org['project_id']}")
    assert r3.status_code == 404
    r4 = admin.client.delete(f"/api/v1/feedback/{other_fid}")
    assert r4.status_code == 404
    assert admin.client.get(f"/api/v1/feedback?project_id={other_org['project_id']}").status_code == 404
