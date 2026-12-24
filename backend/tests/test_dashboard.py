"""Dashboard analytics: real SQL aggregates, ranges, buckets, rates, latency, cost."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from conftest import new_run_ids, run_payload

FROM = "2026-03-01T00:00:00Z"
TO = "2026-03-03T00:00:00Z"


def ev(event_id, run_id, trace_id, name, *, run_type="llm", status="succeeded", start, end=None, parent=None, thread=None, tags=None, model=None, provider=None, tokens=None, **extra):
    run = {"id": run_id, "trace_id": trace_id, "name": name, "run_type": run_type, "status": status, "start_time": start}
    if end is not None:
        run["end_time"] = end
    if parent:
        run["parent_run_id"] = parent
    if thread:
        run["thread_id"] = thread
    if tags:
        run["tags"] = tags
    if model:
        run["model"] = model
    if provider:
        run["provider"] = provider
    if tokens:
        run["token_usage"] = tokens
    run.update(extra)
    return {"op": "create", "event_id": event_id, "run": run}


TA, TB, TC, TD, TE, TF, TG, TS = (
    "a" * 31 + "1",
    "b" * 31 + "1",
    "c" * 31 + "1",
    "d" * 31 + "1",
    "e" * 31 + "1",
    "f" * 31 + "1",
    "0" * 31 + "1",
    "9" * 31 + "1",
)

EVENTS = [
    # --- 2026-03-01 ---
    ev("a1", "run-da-0000001", TA, "chat.a", run_type="llm", status="succeeded",
       start="2026-03-01T00:00:00Z", end="2026-03-01T00:00:01Z", thread="dash-thread", tags=["dash"],
       model="gpt-4o-mini", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 500, "cached_tokens": 200}),
    ev("a2", "run-da-0000002", TA, "tool.a", run_type="tool", status="failed",
       start="2026-03-01T00:00:01Z", end="2026-03-01T00:00:01.500000Z", parent="run-da-0000001",
       thread="dash-thread", error={"message": "tool failed"}),
    ev("b1", "run-db-0000001", TB, "agent.b", run_type="agent", status="cancelled",
       start="2026-03-01T01:00:00Z", end="2026-03-01T01:00:02Z", thread="dash-thread-2",
       model="gpt-4o", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 1000}),
    ev("c1", "run-dc-0000001", TC, "unknown.c", run_type="llm", status="interrupted",
       start="2026-03-01T02:00:00Z", end="2026-03-01T02:00:00.500000Z",
       model="unknown-model", tokens={"input_tokens": 50, "output_tokens": 5}),
    ev("s1", "run-ds-0000001", TS, "span.first", run_type="llm", status="succeeded",
       start="2026-03-01T03:00:00Z", end="2026-03-01T03:00:01Z",
       model="gpt-4o-mini", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 500}),
    # --- 2026-03-02 ---
    ev("d1", "run-dd-0000001", TD, "failed.d", run_type="llm", status="failed",
       start="2026-03-02T00:00:00Z", end="2026-03-02T00:00:03Z",
       model="gpt-4o-mini", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 100}),
    ev("e1", "run-de-0000001", TE, "running.e", run_type="custom", status="running",
       start="2026-03-02T00:00:00Z", thread="dash-thread-2"),
    ev("f1", "run-df-0000001", TF, "good.f", run_type="llm", status="succeeded",
       start="2026-03-02T00:00:00Z", end="2026-03-02T00:00:10Z",
       model="gpt-4o", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 1000}),
    # --- outside the custom window ---
    ev("g1", "run-dg-0000001", TG, "before.g", run_type="llm", status="succeeded",
       start="2026-02-28T23:00:00Z", end="2026-02-28T23:00:01Z",
       model="gpt-4o-mini", provider="openai", tokens={"input_tokens": 1000, "output_tokens": 500}),
    ev("s2", "run-ds-0000002", TS, "span.last", run_type="tool", status="succeeded",
       start="2026-03-04T00:00:00Z", end="2026-03-04T00:00:02Z", parent="run-ds-0000001"),
]


def seed_dashboard(admin, api_key, drain):
    resp = admin.client.post(
        "/api/v1/runs/batch",
        headers=api_key["headers"],
        json={"data_format_version": "1", "events": EVENTS},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["rejected"] == [], resp.json()["rejected"]
    stats = drain()
    assert stats["succeeded"] == len(EVENTS) and stats["dead_letter"] == 0, stats


def get_dash(admin, project_id, query=""):
    resp = admin.client.get(f"/api/v1/dashboard?project_id={project_id}{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def metric(body):
    return body["metrics"]


def test_dashboard_custom_range_metrics(admin, project, api_key, drain):
    seed_dashboard(admin, api_key, drain)
    body = get_dash(admin, project["id"], f"&from={FROM}&to={TO}")
    assert body["project_id"] == project["id"]
    assert body["generated_at"].endswith("Z")
    rng = body["range"]
    assert rng == {"preset": "custom", "from": "2026-03-01T00:00:00Z", "to": "2026-03-03T00:00:00Z", "bucket": "day"}

    m = metric(body)
    assert m["trace_count"] == 7  # TA TB TC TD TE TF TS (TG outside)
    assert m["run_count"] == 8  # 7 in-window + rS1; rG1 and rS2 (Mar 4) excluded
    assert m["terminal_run_count"] == 7
    assert m["running_run_count"] == 1
    assert m["success_rate"] == pytest.approx(3 / 7, abs=1e-6)
    assert m["error_rate"] == pytest.approx(2 / 7, abs=1e-6)
    # Latencies (ms): 500, 500, 1000, 1000, 2000, 3000, 10000
    assert m["avg_latency_ms"] == pytest.approx(18000 / 7, abs=0.001)
    assert m["p50_latency_ms"] == 1000.0
    assert m["p95_latency_ms"] == pytest.approx(7900.0, abs=0.001)
    assert m["input_tokens"] == 5050
    assert m["output_tokens"] == 3105
    assert m["total_tokens"] == 8155
    assert m["cached_tokens"] == 200
    assert m["reasoning_tokens"] == 0
    assert m["estimated_cost_usd"] == pytest.approx(0.026095, abs=1e-9)
    assert m["priced_run_count"] == 5
    assert m["unpriced_run_count"] == 3  # rA2 (no model), rC1 (unknown), rE1 (no model)
    assert set(m) == {
        "trace_count",
        "run_count",
        "terminal_run_count",
        "success_rate",
        "error_rate",
        "running_run_count",
        "avg_latency_ms",
        "p50_latency_ms",
        "p95_latency_ms",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "estimated_cost_usd",
        "priced_run_count",
        "unpriced_run_count",
    }

    # Trends: daily buckets for Mar 1, Mar 2, Mar 3 (to inclusive); contiguous.
    trends = body["trends"]
    assert [t["bucket_start"] for t in trends] == [
        "2026-03-01T00:00:00Z",
        "2026-03-02T00:00:00Z",
        "2026-03-03T00:00:00Z",
    ]
    d1, d2, d3 = trends
    assert d1["trace_count"] == 4 and d1["run_count"] == 5 and d1["terminal_run_count"] == 5
    assert d1["error_rate"] == pytest.approx(0.2)
    assert d1["avg_latency_ms"] == pytest.approx(1000.0)
    assert d1["total_tokens"] == 5055
    assert d1["estimated_cost_usd"] == pytest.approx(0.013385, abs=1e-9)
    # rS1 has tokens 1500, so Mar 1 tokens = 1500+2000+55+1500 = 5055.
    assert d2["trace_count"] == 3 and d2["run_count"] == 3 and d2["terminal_run_count"] == 2
    assert d2["error_rate"] == pytest.approx(0.5)
    assert d2["avg_latency_ms"] == pytest.approx(6500.0)
    assert d2["total_tokens"] == 3100
    assert d2["estimated_cost_usd"] == pytest.approx(0.01271, abs=1e-9)
    assert d3 == {
        "bucket_start": "2026-03-03T00:00:00Z",
        "trace_count": 0,
        "run_count": 0,
        "terminal_run_count": 0,
        "error_rate": None,
        "avg_latency_ms": None,
        "total_tokens": 0,
        "estimated_cost_usd": 0.0,
    }

    # Model distribution.
    assert body["models"] == [
        {"model": "gpt-4o-mini", "provider": "openai", "run_count": 3, "total_tokens": 4100, "estimated_cost_usd": pytest.approx(0.001095, abs=1e-9), "unpriced_run_count": 0},
        {"model": "gpt-4o", "provider": "openai", "run_count": 2, "total_tokens": 4000, "estimated_cost_usd": pytest.approx(0.025, abs=1e-9), "unpriced_run_count": 0},
        {"model": "unknown-model", "provider": None, "run_count": 1, "total_tokens": 55, "estimated_cost_usd": 0.0, "unpriced_run_count": 1},
    ]

    # Run-type distribution.
    assert body["run_types"] == [
        {"run_type": "llm", "run_count": 5},
        {"run_type": "agent", "run_count": 1},
        {"run_type": "custom", "run_count": 1},
        {"run_type": "tool", "run_count": 1},
    ]

    # Latency histogram: cumulative, overflow keyed by le_ms null.
    assert [(h["le_ms"], h["count"]) for h in body["latency_histogram"]] == [
        (50, 0),
        (100, 0),
        (250, 0),
        (500, 2),
        (1000, 4),
        (2500, 5),
        (5000, 6),
        (10000, 7),
        (30000, 7),
        (None, 0),
    ]

    # Recent runs: max 10, newest start first, only in-range runs.
    recent = body["recent_runs"]
    assert len(recent) == 8
    assert {r["id"] for r in recent} == {
        "run-da-0000001", "run-da-0000002", "run-db-0000001", "run-dc-0000001",
        "run-ds-0000001", "run-dd-0000001", "run-de-0000001", "run-df-0000001",
    }
    assert "run-dg-0000001" not in {r["id"] for r in recent}
    assert "run-ds-0000002" not in {r["id"] for r in recent}
    starts = [r["start_time"] for r in recent]
    assert starts == sorted(starts, reverse=True)
    assert all("cost_estimate" in r and "token_usage" in r for r in recent)

    dq = body["data_quality"]
    assert dq["rates_basis"] == "succeeded and failed / terminal runs in range"
    assert dq["latency_basis"] == "terminal runs in range with start_time/end_time"
    assert dq["cost_basis"] == "sum of estimated_cost for priced runs; unpriced runs excluded and counted"
    assert isinstance(dq["notes"], list) and len(dq["notes"]) >= 5
    assert any("terminal" in n.lower() for n in dq["notes"])


def test_dashboard_bucket_edges_and_custom_week(admin, project, api_key):
    # 91-day custom range => weekly buckets starting on Monday.
    body = get_dash(admin, project["id"], "&from=2026-01-01T00:00:00Z&to=2026-04-02T00:00:00Z")
    rng = body["range"]
    assert rng["preset"] == "custom" and rng["bucket"] == "week"
    starts = [datetime.fromisoformat(t["bucket_start"].replace("Z", "+00:00")) for t in body["trends"]]
    assert starts[0] == datetime(2025, 12, 29, tzinfo=timezone.utc)  # Monday of the week containing Jan 1
    assert all(s.weekday() == 0 and s.hour == 0 for s in starts)
    assert starts == sorted(starts)
    assert all((starts[i + 1] - starts[i]) == timedelta(days=7) for i in range(len(starts) - 1))
    assert body["metrics"]["run_count"] == 0 and body["metrics"]["success_rate"] is None

    # Exactly 90 days remains daily (> 90 days switches to weekly).
    body90 = get_dash(admin, project["id"], "&from=2026-01-01T00:00:00Z&to=2026-04-01T00:00:00Z")
    assert body90["range"]["bucket"] == "day"
    assert len(body90["trends"]) == 91  # inclusive of both ends


def test_dashboard_presets_and_empty_ranges(admin, project):
    # The seeded-world timestamps are historical; with no data all presets are empty.
    for preset, expected_buckets, bucket in (
        ("24h", 25, "hour"),
        ("7d", 8, "day"),
        ("30d", 31, "day"),
    ):
        body = get_dash(admin, project["id"], f"&range={preset}")
        assert body["range"]["preset"] == preset
        assert body["range"]["bucket"] == bucket
        assert len(body["trends"]) == expected_buckets, preset
        assert body["range"]["from"].endswith("Z") and body["range"]["to"].endswith("Z")
        m = body["metrics"]
        assert m["trace_count"] == 0 and m["run_count"] == 0
        assert m["success_rate"] is None and m["error_rate"] is None
        assert m["avg_latency_ms"] is None and m["p50_latency_ms"] is None and m["p95_latency_ms"] is None
        assert m["estimated_cost_usd"] == 0.0 and m["total_tokens"] == 0
        assert m["priced_run_count"] == 0 and m["unpriced_run_count"] == 0
        assert body["models"] == [] and body["run_types"] == [] and body["recent_runs"] == []
        assert [(h["le_ms"], h["count"]) for h in body["latency_histogram"]] == [
            (50, 0), (100, 0), (250, 0), (500, 0), (1000, 0), (2500, 0),
            (5000, 0), (10000, 0), (30000, 0), (None, 0),
        ]
        assert all(
            t["run_count"] == 0 and t["trace_count"] == 0 and t["error_rate"] is None
            and t["avg_latency_ms"] is None and t["total_tokens"] == 0 and t["estimated_cost_usd"] == 0.0
            for t in body["trends"]
        )
    default = get_dash(admin, project["id"])
    assert default["range"]["preset"] == "24h"


def test_dashboard_all_range_and_spanning_trace(admin, project, api_key, drain):
    seed_dashboard(admin, api_key, drain)
    body = get_dash(admin, project["id"], "&range=all")
    rng = body["range"]
    assert rng["preset"] == "all" and rng["bucket"] == "week"
    assert rng["from"] == "2026-02-28T23:00:00Z"  # earliest data start
    m = metric(body)
    assert m["trace_count"] == 8  # all 8 traces
    assert m["run_count"] == 10  # all 10 runs (incl TG and the Mar 4 run)
    assert m["terminal_run_count"] == 9
    assert m["success_rate"] == pytest.approx(5 / 9, abs=1e-6)
    assert m["error_rate"] == pytest.approx(2 / 9, abs=1e-6)
    assert m["priced_run_count"] == 6  # includes TG (gpt-4o-mini)
    assert m["unpriced_run_count"] == 4  # rA2, rC1, rE1, rS2 (no model)
    assert m["estimated_cost_usd"] == pytest.approx(0.026545, abs=1e-9)
    assert m["input_tokens"] == 5050 + 1000  # + TG
    assert m["total_tokens"] == 8155 + 1500  # + TG
    # Trace TS spans beyond the custom window: counted by trace start, runs by run start.
    custom = get_dash(admin, project["id"], f"&from={FROM}&to={TO}")
    assert custom["metrics"]["trace_count"] == 7 and custom["metrics"]["run_count"] == 8
    # All weekly trends sum to the totals.
    assert sum(t["run_count"] for t in body["trends"]) == 10
    assert sum(t["trace_count"] for t in body["trends"]) == 8
    assert sum(t["estimated_cost_usd"] for t in body["trends"]) == pytest.approx(0.026545, abs=1e-9)


def test_dashboard_inclusive_bounds(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(
            run_id, trace_id, name="edge.run", run_type="llm", status="succeeded",
            start_time="2026-05-01T12:00:00Z", end_time="2026-05-01T12:00:01Z",
            model="gpt-4o-mini", provider="openai", token_usage={"input_tokens": 100, "output_tokens": 10},
        ),
    )
    drain()
    # A window that starts exactly at the run's start_time includes it.
    exact = get_dash(admin, project["id"], "&from=2026-05-01T12:00:00Z&to=2026-05-01T12:00:00.500000Z")
    assert exact["metrics"]["run_count"] == 1 and exact["metrics"]["trace_count"] == 1
    assert exact["metrics"]["terminal_run_count"] == 1
    # to == run start => included; a window ending 1ms before => excluded.
    assert get_dash(admin, project["id"], "&from=2026-05-01T11:59:59Z&to=2026-05-01T12:00:00Z")["metrics"]["run_count"] == 1
    assert get_dash(admin, project["id"], "&from=2026-05-01T11:59:59Z&to=2026-05-01T11:59:59.999000Z")["metrics"]["run_count"] == 0
    # from is inclusive; 1ms later excludes the run.
    assert get_dash(admin, project["id"], "&from=2026-05-01T12:00:00.001000Z&to=2026-05-01T12:00:05Z")["metrics"]["run_count"] == 0


def test_dashboard_recent_24h_with_live_data(admin, project, api_key, drain):
    now = datetime.now(timezone.utc)
    recent_id, recent_trace = new_run_ids()
    old_id, old_trace = new_run_ids()
    admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(
            recent_id, recent_trace, name="recent.run", run_type="llm", status="succeeded",
            start_time=(now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            end_time=(now - timedelta(minutes=59)).isoformat().replace("+00:00", "Z"),
            model="gpt-4o-mini", provider="openai", token_usage={"input_tokens": 1000, "output_tokens": 500, "cached_tokens": 200},
        ),
    )
    admin.client.post(
        "/api/v1/runs",
        headers=api_key["headers"],
        json=run_payload(
            old_id, old_trace, name="old.run", run_type="llm", status="succeeded",
            start_time=(now - timedelta(hours=25)).isoformat().replace("+00:00", "Z"),
            end_time=(now - timedelta(hours=24, minutes=59)).isoformat().replace("+00:00", "Z"),
            model="gpt-4o-mini", provider="openai", token_usage={"input_tokens": 1000, "output_tokens": 500},
        ),
    )
    drain()
    body = get_dash(admin, project["id"], "&range=24h")
    m = metric(body)
    assert m["trace_count"] == 1 and m["run_count"] == 1 and m["terminal_run_count"] == 1
    assert m["success_rate"] == 1.0 and m["error_rate"] == 0.0
    assert m["avg_latency_ms"] == pytest.approx(60000.0, abs=1.0)
    assert m["cached_tokens"] == 200
    assert m["estimated_cost_usd"] == pytest.approx(0.000435, abs=1e-9)
    assert len(body["trends"]) == 25
    nonempty = [t for t in body["trends"] if t["run_count"] > 0]
    assert len(nonempty) == 1 and nonempty[0]["run_count"] == 1 and nonempty[0]["error_rate"] == 0.0
    assert [r["id"] for r in body["recent_runs"]] == [recent_id]


def test_dashboard_range_validation(admin, project):
    for query, field in (
        ("&from=2026-03-01T00:00:00Z", "to"),
        ("&to=2026-03-03T00:00:00Z", "from"),
        ("&from=2026-03-03T00:00:00Z&to=2026-03-01T00:00:00Z", "to"),
        ("&from=2026-03-03T00:00:00Z&to=2026-03-03T00:00:00Z", "to"),
        ("&from=nope&to=2026-03-03T00:00:00Z", "from"),
        ("&range=90d", "range"),
    ):
        resp = admin.client.get(f"/api/v1/dashboard?project_id={project['id']}{query}")
        assert resp.status_code == 422, (query, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "validation_error" and field in err["fields"], (query, err)


def test_dashboard_project_filter_and_isolation(admin, project, api_key, make_project, make_key, other_org, drain):
    seed_dashboard(admin, api_key, drain)
    p2 = make_project("Dash Project 2")
    k2 = make_key(p2["id"])
    run2, trace2 = new_run_ids()
    admin.client.post(
        "/api/v1/runs",
        headers=k2["headers"],
        json=run_payload(
            run2, trace2, name="p2.run", run_type="llm", status="succeeded",
            start_time="2026-03-01T05:00:00Z", end_time="2026-03-01T05:00:02Z",
            model="gpt-4o-mini", provider="openai", token_usage={"input_tokens": 1000, "output_tokens": 500},
        ),
    )
    drain()

    only_a = get_dash(admin, project["id"], f"&from={FROM}&to={TO}")
    assert only_a["metrics"]["run_count"] == 8 and only_a["metrics"]["trace_count"] == 7
    only_b = get_dash(admin, p2["id"], f"&from={FROM}&to={TO}")
    assert only_b["metrics"]["run_count"] == 1 and only_b["metrics"]["trace_count"] == 1
    assert only_b["metrics"]["estimated_cost_usd"] == pytest.approx(0.00045, abs=1e-9)
    assert only_b["project_id"] == p2["id"]

    # Omitting project_id aggregates all accessible projects (both A and B here).
    both = admin.client.get(f"/api/v1/dashboard?from={FROM}&to={TO}")
    assert both.status_code == 200
    both_body = both.json()
    assert both_body["project_id"] is None
    assert both_body["metrics"]["run_count"] == 9
    assert both_body["metrics"]["trace_count"] == 8
    assert both_body["metrics"]["estimated_cost_usd"] == pytest.approx(0.026095 + 0.00045, abs=1e-9)

    # Inaccessible project (other org) -> 404 project_not_found, never its data.
    denied = admin.client.get(f"/api/v1/dashboard?project_id={other_org['project_id']}")
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "project_not_found"


def test_dashboard_member_reads_and_archived_project(admin, project, api_key, member, drain):
    seed_dashboard(admin, api_key, drain)
    m = member["client"]
    body = m.get(f"/api/v1/dashboard?project_id={project['id']}&from={FROM}&to={TO}")
    assert body.status_code == 200 and body.json()["metrics"]["run_count"] == 8
    # Archived projects remain readable for analytics.
    admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "archived"})
    body2 = m.get(f"/api/v1/dashboard?project_id={project['id']}&from={FROM}&to={TO}")
    assert body2.status_code == 200 and body2.json()["metrics"]["run_count"] == 8
