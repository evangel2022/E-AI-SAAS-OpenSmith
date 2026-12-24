"""Read-side query tests: Trace Explorer, trace/run/thread detail, ordering, recompute."""

from __future__ import annotations

import uuid

import pytest

from conftest import new_run_ids

T1, T2, T3, T4, T5 = ("1" * 31 + "1", "2" * 31 + "2", "3" * 31 + "3", "4" * 31 + "4", "5" * 31 + "5")


def create_event(event_id, run_id, trace_id, name, *, run_type="agent", status="succeeded", start, end=None, **extra):
    run = {"id": run_id, "trace_id": trace_id, "name": name, "run_type": run_type, "status": status, "start_time": start}
    if end is not None:
        run["end_time"] = end
    run.update(extra)
    return {"op": "create", "event_id": event_id, "run": run}


def seed(admin, api_key, drain, events):
    resp = admin.client.post(
        "/api/v1/runs/batch",
        headers=api_key["headers"],
        json={"data_format_version": "1", "events": events},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["rejected"] == [], resp.json()["rejected"]
    stats = drain()
    assert stats["dead_letter"] == 0, stats
    return resp.json()


def make_dataset(admin, api_key, drain):
    """Five traces with deterministic timestamps, models, tags, threads, statuses."""

    events = [
        # T1: llm root (succeeded) + tool child (failed) => trace failed, 2 runs.
        create_event(
            "e-t1-root", "run-t1-root0001", T1, "chat.completion", run_type="llm", status="succeeded",
            start="2026-01-01T00:00:00Z", end="2026-01-01T00:00:01Z", thread_id="thread-a", tags=["alpha", "shared"],
            model="gpt-4o-mini", provider="openai",
            token_usage={"input_tokens": 1000, "output_tokens": 500, "cached_tokens": 200},
        ),
        create_event(
            "e-t1-child", "run-t1-child002", T1, "db.query", run_type="tool", status="failed",
            start="2026-01-01T00:00:01Z", end="2026-01-01T00:00:03Z", parent_run_id="run-t1-root0001",
            thread_id="thread-a", tags=["shared", "child"], error={"message": "db down"},
        ),
        # T2: agent root, succeeded, thread-b, model gpt-4o, priced.
        create_event(
            "e-t2", "run-t2-0000001", T2, "agent.run", run_type="agent", status="succeeded",
            start="2026-01-02T00:00:00Z", end="2026-01-02T00:00:02Z", thread_id="thread-b", tags=["beta"],
            model="gpt-4o", provider="openai", token_usage={"input_tokens": 1000, "output_tokens": 1000},
        ),
        # T3: running, no model/tokens.
        create_event(
            "e-t3", "run-t3-0000001", T3, "long.run", run_type="custom", status="running",
            start="2026-01-03T00:00:00Z", thread_id="thread-a", tags=["alpha"],
        ),
        # T4: failed single run.
        create_event(
            "e-t4", "run-t4-0000001", T4, "failed.run", run_type="llm", status="failed",
            start="2026-01-04T00:00:00Z", end="2026-01-04T00:00:00.500000Z", tags=["gamma"],
            model="unknown-model", token_usage={"input_tokens": 50, "output_tokens": 5},
        ),
        # T5: cancelled + interrupted in one trace => interrupted (precedence).
        create_event(
            "e-t5-a", "run-t5-0000001", T5, "cancelled.run", run_type="chain", status="cancelled",
            start="2026-01-05T00:00:00Z", end="2026-01-05T00:00:01Z", tags=["delta"],
        ),
        create_event(
            "e-t5-b", "run-t5-0000002", T5, "interrupted.run", run_type="chain", status="interrupted",
            start="2026-01-05T00:00:01Z", end="2026-01-05T00:00:02Z", parent_run_id="run-t5-0000001",
        ),
    ]
    seed(admin, api_key, drain, events)


def list_traces(admin, project, query=""):
    resp = admin.client.get(f"/api/v1/traces?project_id={project['id']}{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def ids(body):
    return [t["trace_id"] for t in body["items"]]


# ---------------------------------------------------------------------------
# Trace Explorer list
# ---------------------------------------------------------------------------


def test_trace_list_order_and_pagination(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    body = list_traces(admin, project)
    assert ids(body) == [T5, T4, T3, T2, T1]  # newest start_time first
    assert body["total"] == 5 and body["page"] == 1 and body["page_size"] == 25 and body["pages"] == 1

    p1 = list_traces(admin, project, "&page=1&page_size=2")
    assert ids(p1) == [T5, T4] and p1["total"] == 5 and p1["pages"] == 3
    p2 = list_traces(admin, project, "&page=2&page_size=2")
    assert ids(p2) == [T3, T2]
    p3 = list_traces(admin, project, "&page=3&page_size=2")
    assert ids(p3) == [T1]
    beyond = list_traces(admin, project, "&page=9&page_size=2")
    assert beyond["items"] == [] and beyond["total"] == 5 and beyond["pages"] == 3

    # Validation of pagination.
    for q in ("&page=0", "&page_size=0", "&page_size=101", "&page=abc"):
        resp = admin.client.get(f"/api/v1/traces?project_id={project['id']}{q}")
        assert resp.status_code == 422, q
        assert resp.json()["error"]["code"] == "validation_error"


def test_trace_list_filters(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    assert ids(list_traces(admin, project, "&status=running")) == [T3]
    assert ids(list_traces(admin, project, "&status=succeeded")) == [T2]
    assert ids(list_traces(admin, project, "&status=failed")) == [T4, T1]
    assert ids(list_traces(admin, project, "&status=cancelled")) == []
    assert ids(list_traces(admin, project, "&status=interrupted")) == [T5]

    # model is exact, case-insensitive, and matches any run in the trace.
    assert ids(list_traces(admin, project, "&model=gpt-4o-mini")) == [T1]
    assert ids(list_traces(admin, project, "&model=GPT-4O-MINI")) == [T1]
    assert ids(list_traces(admin, project, "&model=gpt-4o")) == [T2]
    assert ids(list_traces(admin, project, "&model=unknown-model")) == [T4]
    assert ids(list_traces(admin, project, "&model=not-there")) == []

    # run_type matches any run in the trace.
    assert ids(list_traces(admin, project, "&run_type=llm")) == [T4, T1]
    assert ids(list_traces(admin, project, "&run_type=tool")) == [T1]
    assert ids(list_traces(admin, project, "&run_type=agent")) == [T2]
    assert ids(list_traces(admin, project, "&run_type=chain")) == [T5]

    assert ids(list_traces(admin, project, "&thread_id=thread-a")) == [T3, T1]
    assert ids(list_traces(admin, project, "&thread_id=thread-b")) == [T2]
    assert ids(list_traces(admin, project, "&thread_id=thread-missing")) == []

    # search: trace ID, root run name, any run name, thread ID, tags; case-insensitive.
    assert ids(list_traces(admin, project, f"&search={T1[:10]}")) == [T1]
    assert ids(list_traces(admin, project, "&search=agent")) == [T2]
    assert ids(list_traces(admin, project, "&search=DB.QUERY")) == [T1]  # child run name
    assert ids(list_traces(admin, project, "&search=thread-b")) == [T2]
    assert ids(list_traces(admin, project, "&search=alpha")) == [T3, T1]
    assert ids(list_traces(admin, project, "&search=shared")) == [T1]
    assert ids(list_traces(admin, project, "&search=GAMMA")) == [T4]
    assert ids(list_traces(admin, project, "&search=failed")) == [T4]  # root name
    assert ids(list_traces(admin, project, "&search=does-not-exist")) == []
    assert ids(list_traces(admin, project, "&search=%25")) == []  # literal '%' is escaped

    # from/to are inclusive bounds on trace start_time.
    assert ids(list_traces(admin, project, "&from=2026-01-02T00:00:00Z&to=2026-01-03T00:00:00Z")) == [T3, T2]
    assert ids(list_traces(admin, project, "&from=2026-01-02T00:00:00Z")) == [T5, T4, T3, T2]
    assert ids(list_traces(admin, project, "&to=2026-01-02T00:00:00Z")) == [T2, T1]

    # Combined filters.
    assert ids(list_traces(admin, project, "&status=failed&model=gpt-4o-mini")) == [T1]
    assert ids(list_traces(admin, project, "&status=failed&model=gpt-4o-mini&run_type=tool")) == [T1]
    assert ids(list_traces(admin, project, "&thread_id=thread-a&search=alpha&status=running")) == [T3]


def test_trace_list_invalid_filter_values_422(admin, project):
    for q, field in (
        ("&status=bogus", "status"),
        ("&run_type=bogus", "run_type"),
        ("&from=not-a-time", "from"),
        ("&to=2026-13-45", "to"),
    ):
        resp = admin.client.get(f"/api/v1/traces?project_id={project['id']}{q}")
        assert resp.status_code == 422, (q, resp.text)
        assert field in resp.json()["error"]["fields"], (q, resp.json())


def test_trace_summary_aggregates(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    body = list_traces(admin, project)
    by_id = {t["trace_id"]: t for t in body["items"]}

    t1 = by_id[T1]
    assert t1["name"] == "chat.completion"
    assert t1["root_run_id"] == "run-t1-root0001"
    assert t1["thread_id"] == "thread-a"
    assert t1["run_count"] == 2
    assert t1["models"] == ["gpt-4o-mini"]
    assert t1["run_types"] == ["llm", "tool"]
    assert t1["tags"] == ["alpha", "shared", "child"]  # union, first-seen order
    assert t1["start_time"] == "2026-01-01T00:00:00Z"
    assert t1["end_time"] == "2026-01-01T00:00:03Z"  # latest run end
    assert t1["duration_ms"] == 3000.0
    assert t1["status"] == "failed"
    assert t1["token_usage"] == {
        "input_tokens": 1000,
        "output_tokens": 500,
        "total_tokens": 1500,
        "cached_tokens": 200,
        "reasoning_tokens": 0,
    }
    # root priced 0.000435; child unpriced (no model/usage) -> aggregate estimated.
    cost = t1["cost_estimate"]
    assert cost["status"] == "estimated"
    assert cost["estimated_cost"] == 0.000435
    assert cost["priced_run_count"] == 1 and cost["unpriced_run_count"] == 1
    assert cost["billable"] == {
        "uncached_input_tokens": 800,
        "cached_input_tokens": 200,
        "output_tokens": 500,
    }
    assert cost["currency"] == "USD"
    assert "not a vendor bill" in cost["price_source"]
    assert t1["metadata"] == {
        "root_run_name": "chat.completion",
        "models": ["gpt-4o-mini"],
        "sources": ["sdk"],
        "run_types": ["llm", "tool"],
    }
    # trace_id and id alias match.
    assert t1["id"] == t1["trace_id"] == T1

    t2 = by_id[T2]
    assert t2["status"] == "succeeded" and t2["run_count"] == 1
    assert t2["cost_estimate"]["estimated_cost"] == pytest.approx(1000 * 2.5 / 1e6 + 1000 * 10 / 1e6)

    t3 = by_id[T3]
    assert t3["status"] == "running"
    assert t3["end_time"] is None
    assert t3["duration_ms"] is not None and t3["duration_ms"] >= 0
    assert t3["cost_estimate"]["status"] == "unpriced"
    assert t3["cost_estimate"]["estimated_cost"] is None
    assert "No priced runs" in t3["cost_estimate"]["reason"]
    assert t3["token_usage"]["total_tokens"] == 0

    t4 = by_id[T4]
    # Unknown model -> unpriced, excluded from cost, counted.
    assert t4["cost_estimate"]["status"] == "unpriced"
    assert t4["cost_estimate"]["estimated_cost"] is None
    assert t4["cost_estimate"]["unpriced_run_count"] == 1
    assert t4["models"] == ["unknown-model"]
    assert t4["duration_ms"] == 500.0

    t5 = by_id[T5]
    assert t5["status"] == "interrupted"  # interrupted outranks cancelled
    assert t5["root_run_id"] == "run-t5-0000001"
    assert t5["run_types"] == ["chain"]
    assert t5["duration_ms"] == 2000.0


def test_trace_empty_cost_and_live_duration(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    assert admin.client.post(
        "/api/v1/runs", headers=api_key["headers"],
        json={"id": run_id, "trace_id": trace_id, "name": "only", "run_type": "agent", "status": "running"},
    ).status_code == 202
    drain()
    item = list_traces(admin, project)["items"][0]
    assert item["trace_id"] == trace_id
    assert item["cost_estimate"]["status"] == "unpriced"
    assert item["cost_estimate"]["estimated_cost"] is None
    assert item["end_time"] is None and item["duration_ms"] >= 0
    assert item["thread_id"] is None


# ---------------------------------------------------------------------------
# Trace recomputation
# ---------------------------------------------------------------------------


def test_trace_recompute_child_before_parent_then_late_parent(admin, project, api_key, drain):
    child_id, parent_id = "run-child-0001", "run-parent-001"
    trace = uuid.uuid4().hex
    seed(admin, api_key, drain, [
        create_event("c", child_id, trace, "child.tool", run_type="tool", status="running",
                     start="2026-02-01T00:00:05Z", parent_run_id=parent_id, thread_id="th-r", tags=["c"])
    ])
    t = list_traces(admin, project)["items"][0]
    assert t["root_run_id"] is None and t["name"] == "Untitled trace"
    assert t["status"] == "running" and t["end_time"] is None
    assert t["start_time"] == "2026-02-01T00:00:05Z"
    assert t["thread_id"] == "th-r"
    assert t["metadata"]["root_run_name"] is None

    # Parent arrives later with an earlier start; it becomes root and trace name.
    seed(admin, api_key, drain, [
        create_event("p", parent_id, trace, "agent.parent", run_type="agent", status="running",
                     start="2026-02-01T00:00:01Z", end="2026-02-01T00:00:09Z",
                     thread_id="th-r", tags=["p"])
    ])
    t = list_traces(admin, project)["items"][0]
    assert t["root_run_id"] == parent_id
    assert t["name"] == "agent.parent"
    assert t["start_time"] == "2026-02-01T00:00:01Z"
    assert t["end_time"] is None  # still one non-terminal run
    assert t["status"] == "running"
    assert t["tags"] == ["p", "c"]
    assert t["run_types"] == ["agent", "tool"]

    # End both runs in an order that is not their sort order; end = latest end.
    seed(admin, api_key, drain, [
        {"op": "end", "event_id": "e1", "run_id": child_id, "end": {"status": "succeeded", "end_time": "2026-02-01T00:00:08Z"}},
        {"op": "end", "event_id": "e2", "run_id": parent_id, "end": {"status": "succeeded", "end_time": "2026-02-01T00:00:09Z"}},
    ])
    t = list_traces(admin, project)["items"][0]
    assert t["status"] == "succeeded"
    assert t["end_time"] == "2026-02-01T00:00:09Z"
    assert t["duration_ms"] == 8000.0
    assert t["root_run_id"] == parent_id
    # Metadata updated with both sources/run types.
    assert t["metadata"]["models"] == []
    assert t["metadata"]["run_types"] == ["agent", "tool"]


def test_trace_status_precedence(admin, project, api_key, drain):
    # cancelled + succeeded => cancelled
    t_cancel = uuid.uuid4().hex
    seed(admin, api_key, drain, [
        create_event("c1", "run-cancel-0001", t_cancel, "c", run_type="chain", status="cancelled",
                     start="2026-02-02T00:00:00Z", end="2026-02-02T00:00:01Z"),
        create_event("c2", "run-cancel-0002", t_cancel, "c2", run_type="chain", status="succeeded",
                     start="2026-02-02T00:00:01Z", end="2026-02-02T00:00:02Z"),
    ])
    # failed + succeeded => failed
    t_fail = uuid.uuid4().hex
    seed(admin, api_key, drain, [
        create_event("f1", "run-fail-0000001", t_fail, "f", run_type="llm", status="failed",
                     start="2026-02-02T01:00:00Z", end="2026-02-02T01:00:01Z"),
        create_event("f2", "run-fail-0000002", t_fail, "f2", run_type="llm", status="succeeded",
                     start="2026-02-02T01:00:01Z", end="2026-02-02T01:00:02Z"),
    ])
    # interrupted + failed => failed wins over interrupted
    t_inter = uuid.uuid4().hex
    seed(admin, api_key, drain, [
        create_event("i1", "run-intr-0000001", t_inter, "i", run_type="llm", status="interrupted",
                     start="2026-02-02T02:00:00Z", end="2026-02-02T02:00:01Z"),
        create_event("i2", "run-intr-0000002", t_inter, "i2", run_type="llm", status="failed",
                     start="2026-02-02T02:00:01Z", end="2026-02-02T02:00:02Z"),
    ])
    by_id = {t["trace_id"]: t for t in list_traces(admin, project)["items"]}
    assert by_id[t_cancel]["status"] == "cancelled"
    assert by_id[t_fail]["status"] == "failed"
    assert by_id[t_inter]["status"] == "failed"

    # non-terminal wins over failed; ending it resolves to failed.
    trace = uuid.uuid4().hex
    seed(admin, api_key, drain, [
        create_event("r1", "run-mix-0000001", trace, "r1", run_type="agent", status="failed",
                     start="2026-02-03T00:00:00Z", end="2026-02-03T00:00:01Z"),
        create_event("r2", "run-mix-0000002", trace, "r2", run_type="agent", status="running",
                     start="2026-02-03T00:00:01Z"),
    ])
    t = admin.client.get(f"/api/v1/traces/{trace}?project_id={project['id']}").json()["trace"]
    assert t["status"] == "running" and t["end_time"] is None
    seed(admin, api_key, drain, [
        {"op": "end", "event_id": "r2-end", "run_id": "run-mix-0000002", "end": {"status": "interrupted"}}
    ])
    t = admin.client.get(f"/api/v1/traces/{trace}?project_id={project['id']}").json()["trace"]
    assert t["status"] == "failed"  # failed outranks interrupted even when it ends last
    assert t["end_time"] is not None


# ---------------------------------------------------------------------------
# Trace / run detail
# ---------------------------------------------------------------------------


def test_trace_detail_shape_ordering_and_feedback(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    # Add feedback to the child run and verify it shows up on trace detail.
    fb = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"],
        json={"run_id": "run-t1-child002", "score": -1, "comment": "bad tool"},
    )
    assert fb.status_code == 201
    resp = admin.client.get(f"/api/v1/traces/{T1}?project_id={project['id']}")
    assert resp.status_code == 200
    detail = resp.json()
    assert set(detail) == {"trace", "runs", "feedback", "thread"}
    assert detail["trace"]["trace_id"] == T1
    assert [r["id"] for r in detail["runs"]] == ["run-t1-root0001", "run-t1-child002"]
    assert detail["runs"][1]["parent_run_id"] == "run-t1-root0001"
    assert detail["runs"][1]["error"] == {"message": "db down"}
    assert [f["id"] for f in detail["feedback"]] == [fb.json()["feedback"]["id"]]
    assert detail["thread"]["id"] == "thread-a"
    assert detail["thread"]["trace_count"] == 2
    assert detail["thread"]["run_count"] == 3  # 2 in T1 + 1 in T3

    # 404s: unknown, malformed, wrong project.
    for path in (
        f"/api/v1/traces/{'f' * 32}?project_id={project['id']}",
        f"/api/v1/traces/not-a-trace?project_id={project['id']}",
        f"/api/v1/traces/{T1}?project_id={uuid.uuid4()}",
    ):
        r = admin.client.get(path)
        assert r.status_code == 404, path
    assert admin.client.get(f"/api/v1/traces/{'f' * 32}?project_id={project['id']}").json()["error"]["code"] == "trace_not_found"

    # Without project_id the trace is found across accessible projects.
    assert admin.client.get(f"/api/v1/traces/{T1}").status_code == 200


def test_run_detail_shape_and_404(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    fb = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"],
        json={"run_id": "run-t1-root0001", "score": 1, "comment": "good"},
    )
    assert fb.status_code == 201
    resp = admin.client.get(f"/api/v1/runs/run-t1-root0001?project_id={project['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"run", "feedback"}
    assert body["run"]["id"] == "run-t1-root0001"
    assert body["run"]["cost_estimate"]["status"] == "estimated"
    assert [f["id"] for f in body["feedback"]] == [fb.json()["feedback"]["id"]]

    for path in (
        f"/api/v1/runs/run-missing-0001?project_id={project['id']}",
        f"/api/v1/runs/short?project_id={project['id']}",
        f"/api/v1/runs/run-t1-root0001?project_id={uuid.uuid4()}",
    ):
        r = admin.client.get(path)
        assert r.status_code == 404, path
    assert admin.client.get(f"/api/v1/runs/run-missing-0001?project_id={project['id']}").json()["error"]["code"] == "run_not_found"
    # Without project_id: found across accessible projects.
    assert admin.client.get("/api/v1/runs/run-t1-root0001").status_code == 200


def test_member_can_read_details(admin, project, api_key, member, drain):
    make_dataset(admin, api_key, drain)
    c = member["client"]
    assert c.get(f"/api/v1/traces?project_id={project['id']}").json()["total"] == 5
    assert c.get(f"/api/v1/traces/{T1}?project_id={project['id']}").status_code == 200
    assert c.get(f"/api/v1/runs/run-t1-root0001?project_id={project['id']}").status_code == 200
    assert c.get(f"/api/v1/threads?project_id={project['id']}").status_code == 200
    assert c.get(f"/api/v1/threads/thread-a?project_id={project['id']}").status_code == 200
    assert c.get(f"/api/v1/feedback?project_id={project['id']}").status_code == 200


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------


def test_threads_list_counts_order_search_pagination(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    resp = admin.client.get(f"/api/v1/threads?project_id={project['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"items", "total", "page", "page_size", "pages", "thread_count"}
    assert body["total"] == 2 and body["thread_count"] == 2 and body["pages"] == 1
    # thread-b's latest run ends 2026-01-02; thread-a's latest is the running T3 (2026-01-03).
    assert [t["id"] for t in body["items"]] == ["thread-a", "thread-b"]
    a, b = body["items"]
    assert a["title"] == "chat.completion"
    assert a["trace_count"] == 2 and a["run_count"] == 3
    assert a["thread_count"] == 2 and b["thread_count"] == 2
    assert a["last_activity_at"] == "2026-01-03T00:00:00Z"
    assert b["trace_count"] == 1 and b["run_count"] == 1
    assert b["last_activity_at"] == "2026-01-02T00:00:02Z"
    assert a["metadata"] == {}

    # Pagination.
    p1 = admin.client.get(f"/api/v1/threads?project_id={project['id']}&page=1&page_size=1").json()
    assert [t["id"] for t in p1["items"]] == ["thread-a"] and p1["pages"] == 2 and p1["total"] == 2
    p2 = admin.client.get(f"/api/v1/threads?project_id={project['id']}&page=2&page_size=1").json()
    assert [t["id"] for t in p2["items"]] == ["thread-b"]
    assert admin.client.get(f"/api/v1/threads?project_id={project['id']}&page=0").status_code == 422
    assert admin.client.get(f"/api/v1/threads?project_id={project['id']}&page_size=101").status_code == 422

    # Search: thread id, title, trace name, run name.
    def search(q):
        r = admin.client.get(f"/api/v1/threads?project_id={project['id']}&search={q}")
        assert r.status_code == 200
        return [t["id"] for t in r.json()["items"]]

    assert search("thread-b") == ["thread-b"]
    assert search("agent.run") == ["thread-b"]
    assert search("chat.completion") == ["thread-a"]
    assert search("db.query") == ["thread-a"]  # run name within thread
    assert search("long.run") == ["thread-a"]
    assert search("nothing-matches") == []
    assert search("THREAD-A") == ["thread-a"]


def test_thread_detail_shape_ordering_and_feedback(admin, project, api_key, drain):
    make_dataset(admin, api_key, drain)
    fb = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"],
        json={"run_id": "run-t3-0000001", "score": 1, "comment": "still running"},
    )
    assert fb.status_code == 201
    resp = admin.client.get(f"/api/v1/threads/thread-a?project_id={project['id']}")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"thread", "traces", "runs", "feedback"}
    th = body["thread"]
    assert th["id"] == "thread-a" and th["trace_count"] == 2 and th["run_count"] == 3
    assert "thread_count" not in th
    assert [t["trace_id"] for t in body["traces"]] == [T1, T3]  # start_time ASC
    assert [r["id"] for r in body["runs"]] == ["run-t1-root0001", "run-t1-child002", "run-t3-0000001"]
    assert [f["id"] for f in body["feedback"]] == [fb.json()["feedback"]["id"]]

    # Unknown / wrong project / invalid thread id.
    assert admin.client.get(f"/api/v1/threads/nope?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/threads/thread-a?project_id={uuid.uuid4()}").status_code == 404
    assert admin.client.get(f"/api/v1/threads/thread a?project_id={project['id']}").status_code == 404
    assert admin.client.get("/api/v1/threads/thread-a").status_code == 200


def test_thread_includes_runs_without_thread_in_its_trace(admin, project, api_key, drain):
    """A run that reported no thread_id but belongs to a threaded trace is part of
    the thread (e.g. OTLP child spans when only the root carries session.id)."""

    trace, thread = uuid.uuid4().hex, "thread-parent-only"
    seed(admin, api_key, drain, [
        create_event("root", "run-threadroot01", trace, "root", run_type="agent", status="succeeded",
                     start="2026-02-05T00:00:00Z", end="2026-02-05T00:00:05Z", thread_id=thread),
        create_event("child", "run-threadchild1", trace, "child", run_type="tool", status="succeeded",
                     start="2026-02-05T00:00:01Z", end="2026-02-05T00:00:02Z",
                     parent_run_id="run-threadroot01"),  # no thread_id
    ])
    detail = admin.client.get(f"/api/v1/threads/{thread}?project_id={project['id']}").json()
    assert detail["thread"]["trace_count"] == 1
    assert detail["thread"]["run_count"] == 2
    assert [r["id"] for r in detail["runs"]] == ["run-threadroot01", "run-threadchild1"]
    listed = admin.client.get(f"/api/v1/threads?project_id={project['id']}").json()["items"][0]
    assert listed["id"] == thread and listed["run_count"] == 2
    # Feedback on the child is part of the thread's feedback.
    fb = admin.client.post(
        "/api/v1/feedback", headers=api_key["headers"],
        json={"run_id": "run-threadchild1", "score": 1},
    )
    assert fb.status_code == 201
    detail = admin.client.get(f"/api/v1/threads/{thread}?project_id={project['id']}").json()
    assert [f["id"] for f in detail["feedback"]] == [fb.json()["feedback"]["id"]]
    # Trace detail's thread summary uses the same run count.
    tr = admin.client.get(f"/api/v1/traces/{trace}?project_id={project['id']}").json()
    assert tr["thread"]["run_count"] == 2


def test_threads_are_project_scoped(admin, project, api_key, make_project, make_key, drain):
    p2 = make_project("Other Thread Project")
    k2 = make_key(p2["id"])
    trace = uuid.uuid4().hex
    shared_thread = "same-thread-id"
    seed(admin, api_key, drain, [
        create_event("a", "run-thread-aaaa1", trace, "a", thread_id=shared_thread, start="2026-02-06T00:00:00Z", end="2026-02-06T00:00:01Z")
    ])
    trace2 = uuid.uuid4().hex
    seed(admin, k2, drain, [
        create_event("b", "run-thread-bbbb1", trace2, "b", thread_id=shared_thread, start="2026-02-06T00:00:00Z", end="2026-02-06T00:00:01Z")
    ])
    # Thread IDs are scoped per project: each project sees only its own thread data.
    a = admin.client.get(f"/api/v1/threads/{shared_thread}?project_id={project['id']}").json()
    b = admin.client.get(f"/api/v1/threads/{shared_thread}?project_id={p2['id']}").json()
    assert [r["id"] for r in a["runs"]] == ["run-thread-aaaa1"]
    assert [r["id"] for r in b["runs"]] == ["run-thread-bbbb1"]
    assert a["thread"]["trace_count"] == 1 and b["thread"]["trace_count"] == 1
