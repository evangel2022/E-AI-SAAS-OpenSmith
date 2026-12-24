"""OpenSmith v0.1.1 — performance & ingestion reliability measurements (real stack).

Phases (all against the real HTTP API + Worker + PostgreSQL):
  A. Write 10,000 runs = 2,000 traces x 5 runs via batch ingestion (20 x 500 events).
  B. Query/filter timings on the 10k-run dataset (5 repetitions each; P50/P95).
  C. 100 concurrent Python SDK clients (each 1 trace x 2 nested runs + feedback-free).
  D. Idempotency / ordering edge cases on a separate project:
     duplicate batch replay, duplicate event, child-before-parent,
     update-before-create, end-before-create, duplicate create, conflicting create.

Worker-restart recovery lives in tests/qa/reliability.py (separate, coordinated).

Outputs: artifacts/qa/perf.json, artifacts/qa/perf-*.log
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/perf.py [--runs 10000] [--skip-sdk]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from common import (
    ARTIFACTS, ROOT, WEB_URL, Ctx, Http, hexid, iso, latency_stats, pg_query, pg_scalar, run_id, utcnow,
    wait_for, write_artifact,
)
from results import Recorder


def build_dataset(ctx: Ctx, pid: str, key: str, n_traces: int, stamp: str = "perf") -> dict:
    """Create n_traces x 5 runs as terminal create events; ingest in batches of 500 events."""
    now = utcnow()
    h = Http(bearer=key, timeout=120)
    batches: list[list[dict]] = []
    events: list[dict] = []
    for i in range(n_traces):
        tid = hexid(16)
        base = now - timedelta(hours=i * 0.2)
        # First 100 traces share ONE hot thread (to exercise the exact thread filter on 100 traces);
        # the rest get distinct threads.
        hot_thread = f"qa-perf-hot-thread-{stamp}" if i < 100 else f"perf-thread-{stamp}-{i}"
        root = run_id()
        llm1, tool, llm2, retr = run_id(), run_id(), run_id(), run_id()
        fail = (i % 10 == 0)
        common_tags = ["qa-perf", "perf-bulk"]
        specs = [
            (root, "perf.agent", "agent", "succeeded", 0, 100, None, None, None, {"prompt_tokens": 0}),
            (llm1, "perf.llm.plan", "llm", "succeeded", 5, 55, "gpt-4o-mini", "openai", {"input_tokens": 100, "output_tokens": 20}, None),
            (tool, "perf.tool.lookup", "tool", "succeeded", 60, 80, None, None, None, None),
            (llm2, "perf.llm.synth", "llm", "failed" if fail else "succeeded", 85, 145, "gpt-4o", "openai",
             {"input_tokens": 80, "output_tokens": 10}, {"message": "simulated upstream error", "type": "UpstreamError", "code": "perf_503"} if fail else None),
            (retr, "perf.retriever.docs", "retriever", "succeeded", 150, 160, None, None, None, None),
        ]
        for rid, name, rtype, status, off_ms, dur_ms, model, provider, tokens, error in specs:
            run = {
                "id": rid, "trace_id": tid, "parent_run_id": None if rid == root else root,
                "thread_id": hot_thread, "name": name, "run_type": rtype, "status": status,
                "start_time": iso(base + timedelta(milliseconds=off_ms)),
                "end_time": iso(base + timedelta(milliseconds=off_ms + dur_ms)),
                "inputs": {"index": i, "step": name}, "outputs": {"ok": status == "succeeded"},
                "error": error, "metadata": {"qa": "perf", "i": i}, "tags": common_tags,
                "events": [{"name": f"{name}.done", "attributes": {"i": i}}],
                "model": model, "provider": provider,
            }
            if tokens:
                run["token_usage"] = tokens
            events.append({"op": "create", "event_id": f"{tid}-{rid}", "run": run})
            if len(events) == 500:
                batches.append(events)
                events = []
    if events:
        batches.append(events)
    return {"batches": batches, "n_traces": n_traces}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=10_000)
    parser.add_argument("--skip-sdk", action="store_true")
    args = parser.parse_args()
    n_traces = args.runs // 5
    rec = Recorder("perf")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    project = ctx.ensure_project(f"QA Perf {stamp}", "Independent QA performance dataset (real batch ingestion)")
    pid = project["id"]
    key_meta, key = ctx.create_key(pid, f"qa-perf-{stamp}")
    rec.extra.update({"project_id": pid, "project_name": project["name"], "requested_runs": args.runs, "stamp": stamp})

    # ------------------------------------------------------------------ A: write
    ds = build_dataset(ctx, pid, key, n_traces, stamp=stamp)
    batches = ds["batches"]
    total_events = sum(len(b) for b in batches)
    rec.info("PERF00", f"Dataset built: {n_traces} traces x 5 runs = {total_events} events in {len(batches)} batches", f"max batch events={max(len(b) for b in batches)}")
    h = Http(bearer=key, timeout=180)
    accept_ms: list[float] = []
    accepted_total = 0
    rejected_total = 0
    accept_errors: list[str] = []
    wall0 = time.perf_counter()
    batch_log = []
    for bi, evs in enumerate(batches):
        bid = str(uuid.uuid4())
        r = h.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": bid, "events": evs})
        accept_ms.append(r.elapsed_ms)
        if r.status == 202 and isinstance(r.body, dict):
            accepted_total += len(r.body.get("accepted", []))
            rejected_total += len(r.body.get("rejected", []))
            batch_log.append({"batch": bi, "status": r.status, "events": len(evs), "accepted": len(r.body.get("accepted", [])), "rejected": len(r.body.get("rejected", [])), "ms": round(r.elapsed_ms, 1)})
        else:
            accept_errors.append(f"batch {bi}: HTTP {r.status} {r.text[:160]}")
            batch_log.append({"batch": bi, "status": r.status, "events": len(evs), "error": r.text[:200], "ms": round(r.elapsed_ms, 1)})
    accept_wall = time.perf_counter() - wall0
    rec.extra["write"] = {
        "traces": n_traces, "runs": total_events, "batches": len(batches), "batch_size": max(len(b) for b in batches),
        "accepted": accepted_total, "rejected": rejected_total, "accept_errors": accept_errors[:5],
        "accept_wall_s": round(accept_wall, 3), "accept_throughput_runs_s": round(accepted_total / accept_wall, 1),
        "accept_latency_ms": latency_stats(accept_ms),
        "batch_log": batch_log,
    }
    with rec.case("PERF01", f"Batch-ingest {total_events} runs ({n_traces} traces x 5) returns 202; all events accepted") as ev:
        ev.append(f"accepted={accepted_total}/{total_events} rejected={rejected_total} errors={accept_errors[:2]}")
        assert not accept_errors, f"accept errors: {accept_errors[:2]}"
        assert accepted_total == total_events and rejected_total == 0, f"accepted={accepted_total} rejected={rejected_total}"

    # drain: poll PostgreSQL (system of record) for exact persisted count
    def _count():
        try:
            return int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
        except Exception:
            return 0

    drain0 = time.perf_counter()
    try:
        wait_for(lambda: _count() >= total_events, timeout=420, interval=1.0, desc="10k runs persisted")
        drained = True
    except TimeoutError:
        drained = False
    drain_s = time.perf_counter() - drain0
    persisted = _count()
    rec.extra["drain"] = {"persisted_runs": persisted, "drain_s": round(drain_s, 2), "end_to_end_runs_s": round(persisted / (accept_wall + drain_s), 1)}
    with rec.case("PERF02", f"Worker drains all {total_events} accepted runs to PostgreSQL (end-to-end persistence)") as ev:
        ev.append(f"persisted={persisted}/{total_events} accept={accept_wall:.2f}s drain={drain_s:.2f}s end-to-end={persisted/(accept_wall+drain_s):.1f} runs/s")
        assert drained and persisted == total_events, f"persisted {persisted}/{total_events}"

    # ------------------------------------------------------------------ B: queries
    # Baseline counts as actually stored (before any further writes)
    db_traces = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'"))
    db_runs = persisted
    rec.info("PERF03", "10k dataset persisted", f"traces={db_traces} runs={db_runs}")

    qdefs = [
        ("traces_page1", "/traces", {"project_id": pid, "page": 1, "page_size": 25}),
        ("traces_page20", "/traces", {"project_id": pid, "page": 20, "page_size": 25}),
        ("traces_page40", "/traces", {"project_id": pid, "page": 40, "page_size": 25}),
        ("traces_page80", "/traces", {"project_id": pid, "page": 80, "page_size": 25}),
        ("traces_page_size100", "/traces", {"project_id": pid, "page": 1, "page_size": 100}),
        ("search_name", "/traces", {"project_id": pid, "search": "perf.llm.synth"}),
        ("search_trace_id", "/traces", {"project_id": pid, "search": None}),  # filled below
        ("filter_status_failed", "/traces", {"project_id": pid, "status": "failed"}),
        ("filter_run_type_llm", "/traces", {"project_id": pid, "run_type": "llm"}),
        ("filter_model_gpt4o", "/traces", {"project_id": pid, "model": "gpt-4o"}),
        ("filter_thread_hot", "/traces", {"project_id": pid, "thread_id": f"qa-perf-hot-thread-{stamp}"}),
        ("filter_range_24h", "/traces", {"project_id": pid, "from": iso(utcnow() - timedelta(hours=24)), "to": iso(utcnow() + timedelta(minutes=5))}),
        ("threads_list", "/threads", {"project_id": pid, "page": 1, "page_size": 25}),
        ("dashboard_24h", "/dashboard", {"project_id": pid, "range": "24h"}),
        ("dashboard_7d", "/dashboard", {"project_id": pid, "range": "7d"}),
        ("dashboard_all", "/dashboard", {"project_id": pid, "range": "all"}),
    ]
    # pick a real trace id for the trace-id search query
    sample_tid = pg_scalar(f"SELECT id FROM traces WHERE project_id='{pid}' ORDER BY start_time DESC LIMIT 1")
    for idx, (name, path, params) in enumerate(qdefs):
        if name == "search_trace_id":
            params["search"] = sample_tid
    api = ctx.api
    query_results: dict[str, dict] = {}
    for name, path, params in qdefs:
        times: list[float] = []
        last = None
        ok = True
        err = None
        for _ in range(6):
            try:
                r = api.raw("GET", path, params=params, timeout=120)
                if r.status != 200:
                    ok = False
                    err = f"HTTP {r.status} {r.text[:120]}"
                    break
                last = r.body
                times.append(r.elapsed_ms)
            except Exception as e:  # noqa: BLE001
                ok = False
                err = repr(e)
                break
        times = times[1:] if len(times) > 1 else times  # first call warm-up
        query_results[name] = {
            "ok": ok, "error": err, "http": path, "params": {k: v for k, v in params.items() if k != "project_id"},
            "latency_ms": latency_stats(times),
            "result": {
                "total": last.get("total") if isinstance(last, dict) else None,
                "items": len(last.get("items", [])) if isinstance(last, dict) and "items" in last else None,
                "metric_runs": (last.get("metrics") or {}).get("run_count") if isinstance(last, dict) and "metrics" in last else None,
                "metric_traces": (last.get("metrics") or {}).get("trace_count") if isinstance(last, dict) and "metrics" in last else None,
            } if last is not None else None,
        }
    rec.extra["queries"] = query_results
    with rec.case("PERF04", "All 10k-run query/filter/dashboard endpoints return 200 with correct counts and measured P50/P95") as ev:
        bad = [k for k, v in query_results.items() if not v["ok"]]
        assert not bad, f"failed queries: {bad} {[(k, query_results[k]['error']) for k in bad]}"
        # expected counts on the 10k dataset (200 failed traces = every 10th; 100 hot-thread traces; 2 llm runs per trace)
        assert query_results["traces_page1"]["result"]["total"] == db_traces, f"traces total={query_results['traces_page1']['result']['total']} vs db {db_traces}"
        assert query_results["traces_page1"]["result"]["items"] == 25
        assert query_results["traces_page80"]["result"]["items"] == 0 or db_traces <= 2000
        assert query_results["filter_status_failed"]["result"]["total"] == n_traces // 10, f"failed={query_results['filter_status_failed']['result']['total']}"
        assert query_results["filter_run_type_llm"]["result"]["total"] == db_traces, f"run_type llm={query_results['filter_run_type_llm']['result']['total']}"
        assert query_results["filter_model_gpt4o"]["result"]["total"] == db_traces
        assert query_results["filter_thread_hot"]["result"]["total"] == 100, f"hot thread={query_results['filter_thread_hot']['result']['total']}"
        assert query_results["search_trace_id"]["result"]["total"] == 1
        assert query_results["dashboard_all"]["result"]["metric_runs"] == db_runs, f"dashboard all runs={query_results['dashboard_all']['result']['metric_runs']} vs {db_runs}"
        assert query_results["dashboard_all"]["result"]["metric_traces"] == db_traces
        ev.append(f"traces={db_traces} runs={db_runs} failed={query_results['filter_status_failed']['result']['total']} hot_thread=100")
        ev.append("P50/P95(ms): " + ", ".join(f"{k}={v['latency_ms']['p50']}/{v['latency_ms']['p95']}" for k, v in query_results.items()))
        write_artifact("perf-queries.json", query_results)

    # ------------------------------------------------------------------ C: 100 concurrent SDK clients
    if not args.skip_sdk:
        import opensmith  # noqa: PLC0415

        n_clients = 100
        sdk_errors: list[str] = []
        sdk_ms: list[float] = []
        lock = threading.Lock()

        def _client(ci: int) -> None:
            t0 = time.perf_counter()
            client = None
            try:
                client = opensmith.OpenSmith(
                    base_url=WEB_URL, api_key=key, flush_interval=10.0, batch_size=10,
                    max_retries=3, retry_base_delay=0.15, timeout=20.0,
                    on_error=lambda e: sdk_errors.append(f"client {ci}: {type(e).__name__}: {e}"),
                )
                tid = hexid(16)
                th = f"qa-perf-sdk-thread-{ci}-{stamp.lower()}"
                with client.trace("perf.sdk.turn", trace_id=tid, thread_id=th) as tr:
                    with tr.run("perf.sdk.agent", run_type="agent", inputs={"client": ci, "question": "perf"},
                                tags=["qa-perf", "sdk-concurrent"], metadata={"client": ci}) as root:
                        time.sleep(0.01)
                        with client.run("perf.sdk.llm", run_type="llm", inputs={"prompt": "hello"},
                                        model="gpt-4o-mini", provider="openai") as llm:
                            time.sleep(0.02)
                            llm.set_outputs({"text": "ok"})
                            llm.set_token_usage(input_tokens=25, output_tokens=5)
                            llm.add_event("sdk.llm.done", {"client": ci})
                        root.set_outputs({"answer": "ok"})
                client.flush()
                err = client.last_error
                if err is not None:
                    sdk_errors.append(f"client {ci}: last_error={err!r}")
            except Exception as e:  # noqa: BLE001
                sdk_errors.append(f"client {ci}: {type(e).__name__}: {e}")
            finally:
                if client is not None:
                    try:
                        client.shutdown()
                    except Exception as e:  # noqa: BLE001
                        sdk_errors.append(f"client {ci} shutdown: {e}")
                with lock:
                    sdk_ms.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=n_clients) as ex:
            futs = [ex.submit(_client, ci) for ci in range(n_clients)]
            for f in as_completed(futs):
                f.result()
        sdk_wall = time.perf_counter() - t0
        target_traces = db_traces + n_clients
        target_runs = db_runs + n_clients * 2

        def _sdk_counts():
            try:
                t = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'"))
                r = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
                return (t, r) if t >= target_traces and r >= target_runs else None
            except Exception:
                return None

        try:
            sdk_counts = wait_for(_sdk_counts, timeout=180, interval=0.5, desc="concurrent SDK data persisted")
            sdk_persisted = True
        except TimeoutError:
            sdk_counts = (int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'")), int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'")))
            sdk_persisted = False
        sdk_data = {
            "clients": n_clients, "traces_expected": n_clients, "runs_expected": n_clients * 2,
            "errors": sdk_errors[:20], "error_count": len(sdk_errors),
            "wall_s": round(sdk_wall, 3), "throughput_traces_s": round(n_clients / sdk_wall, 1),
            "client_latency_ms": latency_stats(sdk_ms),
            "persisted": sdk_persisted, "final_traces": sdk_counts[0], "final_runs": sdk_counts[1],
            "expected_final_traces": target_traces, "expected_final_runs": target_runs,
        }
        rec.extra["concurrent_sdk"] = sdk_data
        with rec.case("PERF05", "100 concurrent real Python SDK clients each ingest a nested 2-run trace; 0 errors; all 200 runs persisted") as ev:
            ev.append(f"errors={len(sdk_errors)} wall={sdk_wall:.2f}s latency_p50={sdk_data['client_latency_ms']['p50']}ms p95={sdk_data['client_latency_ms']['p95']}ms")
            ev.append(f"persisted traces={sdk_counts[0]}/{target_traces} runs={sdk_counts[1]}/{target_runs}")
            assert not sdk_errors, f"SDK client errors: {sdk_errors[:5]}"
            assert sdk_persisted and sdk_counts[0] >= target_traces and sdk_counts[1] >= target_runs, f"persisted {sdk_counts} expected ({target_traces},{target_runs})"

    # ------------------------------------------------------------------ D: idempotency / ordering edge cases
    edge = ctx.ensure_project(f"QA Perf Edge {stamp}", "QA idempotency and out-of-order ingestion checks")
    epid = edge["id"]
    _, ekey = ctx.create_key(epid, f"qa-perf-edge-{stamp}")
    eh = Http(bearer=ekey, timeout=60)
    edge_results: dict = {}

    with rec.case("EDGE01", "Duplicate batch_id replay returns replayed=true and does not duplicate rows/jobs") as ev:
        etid = hexid(16)
        brid = str(uuid.uuid4())
        e1 = {"op": "create", "event_id": f"edge-{etid}-a", "run": {"id": run_id(), "trace_id": etid, "name": "edge.a", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso()}}
        body = {"data_format_version": "1", "batch_id": brid, "events": [e1]}
        r1 = eh.raw("POST", "/runs/batch", json_body=body)
        r2 = eh.raw("POST", "/runs/batch", json_body=body)
        ev.append(f"first={r1.status} replayed={r1.body.get('replayed')}; second={r2.status} replayed={r2.body.get('replayed')}")
        assert r1.status == 202 and r2.status == 202
        assert r1.body.get("replayed") is False and r2.body.get("replayed") is True, f"replay flags: {r1.body.get('replayed')}/{r2.body.get('replayed')}"
        wait_for(lambda: ctx.traces(epid, search=etid, page_size=5)["total"] == 1, timeout=45, desc="edge01 trace")
        tr = ctx.trace(epid, etid)
        assert len(tr["runs"]) == 1, f"runs={len(tr['runs'])}"
        jobs = pg_query(f"SELECT count(*) n FROM ingestion_jobs WHERE project_id='{epid}' AND run_id='{e1['run']['id']}'")
        assert jobs[0]["n"] == 1, f"jobs={jobs}"
        edge_results["duplicate_batch"] = {"replayed_second": True, "runs": 1, "jobs": 1}

    with rec.case("EDGE02", "Child-before-parent in one batch converges: root=parent, child.parent=parent, trace root_run_id=parent") as ev:
        etid = hexid(16)
        pr, ch = run_id(), run_id()
        t = iso()
        evs = [
            {"op": "create", "event_id": f"edge-{etid}-child", "run": {"id": ch, "trace_id": etid, "parent_run_id": pr, "name": "edge.child", "run_type": "llm", "status": "succeeded", "start_time": t, "end_time": t}},
            {"op": "create", "event_id": f"edge-{etid}-parent", "run": {"id": pr, "trace_id": etid, "name": "edge.parent", "run_type": "agent", "status": "succeeded", "start_time": t, "end_time": t}},
        ]
        r = eh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        assert r.status == 202 and not r.body.get("rejected"), f"batch: {r.status} {r.text[:160]}"
        d = ctx.wait_trace_settled(epid, etid, 2, timeout=60)
        runs = {x["id"]: x for x in d["runs"]}
        ev.append(f"status={d['trace']['status']} root_run_id={d['trace']['root_run_id']} parent={runs[pr]['parent_run_id']} child.parent={runs[ch]['parent_run_id']}")
        assert runs[pr]["parent_run_id"] is None and runs[ch]["parent_run_id"] == pr, "parent links wrong"
        assert d["trace"]["root_run_id"] == pr, f"root_run_id={d['trace']['root_run_id']} expected {pr}"
        edge_results["child_before_parent"] = {"root_run_id": pr, "child_parent": runs[ch]["parent_run_id"]}

    with rec.case("EDGE03", "Update-before-create then end: PATCH accepted before create; final outputs/status converge (per-run ordering)") as ev:
        etid, rid = hexid(16), run_id()
        t = iso()
        r_upd = eh.raw("PATCH", f"/runs/{rid}", json_body={"outputs": {"partial": True}, "metadata": {"phase": "early"}})
        assert r_upd.status == 202, f"early update: {r_upd.status} {r_upd.text[:160]}"
        time.sleep(0.4)  # let the worker see the update before the create exists (retry path)
        r_cr = eh.raw("POST", "/runs", json_body={"id": rid, "trace_id": etid, "name": "edge.latecreate", "run_type": "agent", "status": "running", "start_time": t, "inputs": {"x": 1}})
        assert r_cr.status == 202, f"create: {r_cr.status} {r_cr.text[:160]}"
        r_end = eh.raw("POST", f"/runs/{rid}/end", json_body={"status": "succeeded", "outputs": {"final": True}, "end_time": iso()})
        assert r_end.status == 202, f"end: {r_end.status} {r_end.text[:160]}"
        d = ctx.wait_trace_settled(epid, etid, 1, timeout=90)
        run = d["runs"][0]
        ev.append(f"final status={run['status']} outputs={run['outputs']} metadata={run['metadata']}")
        assert run["status"] == "succeeded", f"status={run['status']}"
        assert run["outputs"] == {"final": True}, f"outputs={run['outputs']} (expected final snapshot to win over early partial update)"
        assert run["metadata"].get("phase") == "early", f"metadata={run['metadata']}"
        edge_results["update_before_create"] = {"status": run["status"], "outputs": run["outputs"], "metadata": run["metadata"]}

        # end-before-create variant
        etid2, rid2 = hexid(16), run_id()
        r_end2 = eh.raw("POST", f"/runs/{rid2}/end", json_body={"status": "succeeded", "end_time": iso(), "outputs": {"late": True}})
        assert r_end2.status == 202, f"early end: {r_end2.status} {r_end2.text[:120]}"
        time.sleep(0.4)
        r_cr2 = eh.raw("POST", "/runs", json_body={"id": rid2, "trace_id": etid2, "name": "edge.endbeforecreate", "run_type": "tool", "status": "running", "start_time": iso()})
        assert r_cr2.status == 202
        d2 = ctx.wait_trace_settled(epid, etid2, 1, timeout=90)
        run2 = d2["runs"][0]
        ev.append(f"end-before-create: status={run2['status']} outputs={run2['outputs']}")
        assert run2["status"] == "succeeded" and run2["outputs"] == {"late": True}, f"end-before-create result: {run2['status']} {run2['outputs']}"
        edge_results["end_before_create"] = {"status": run2["status"], "outputs": run2["outputs"]}

    with rec.case("EDGE04", "Duplicate create is idempotent (first write wins); conflicting trace_id for same run is dead-lettered, not applied") as ev:
        etid, rid = hexid(16), run_id()
        t = iso()
        base = {"id": rid, "trace_id": etid, "name": "edge.first", "run_type": "custom", "status": "succeeded", "start_time": t, "end_time": t, "outputs": {"first": True}}
        r1 = eh.raw("POST", "/runs", json_body=base)
        r2 = eh.raw("POST", "/runs", json_body={**base, "outputs": {"second": True}})
        assert r1.status == 202 and r2.status == 202
        d = ctx.wait_trace_settled(epid, etid, 1, timeout=60)
        run = d["runs"][0]
        assert run["outputs"] == {"first": True}, f"first write did not win: {run['outputs']}"
        etid_c = hexid(16)
        r3 = eh.raw("POST", "/runs", json_body={**base, "trace_id": etid_c, "outputs": {"conflict": True}})
        assert r3.status == 202
        time.sleep(2.0)
        after = ctx.trace(epid, etid)
        assert len(after["runs"]) == 1 and after["runs"][0]["outputs"] == {"first": True}, "conflicting create mutated the run"
        conflict_traces = ctx.traces(epid, search=etid_c, page_size=5)["total"]
        jobs = pg_query(f"SELECT status, left(coalesce(last_error,''),120) err FROM ingestion_jobs WHERE project_id='{epid}' AND run_id='{rid}' ORDER BY created_at")
        ev.append(f"dup outputs={run['outputs']}; conflict traces={conflict_traces}; job states={[(j['status'], j['err']) for j in jobs]}")
        assert conflict_traces == 0, f"conflicting create created a new trace ({conflict_traces})"
        assert any(j["status"] in ("dead_letter", "failed") for j in jobs), f"conflicting job not dead-lettered: {jobs}"
        edge_results["duplicate_create"] = {"first_wins": True, "conflict_job_states": jobs}

    rec.extra["edge"] = edge_results
    rec.extra["edge_project_id"] = epid
    rec.info("PERF06", "Edge-case project id retained for inspection", f"{epid}")
    rec.save()

    # console summary
    w = rec.extra["write"]
    print("\n=== PERFORMANCE SUMMARY ===")
    print(f"write: {w['runs']} runs in {w['batches']} batches; accept wall {w['accept_wall_s']}s ({w['accept_throughput_runs_s']} runs/s); P50 {w['accept_latency_ms']['p50']}ms P95 {w['accept_latency_ms']['p95']}ms; errors {len(w['accept_errors'])}")
    print(f"drain: {rec.extra['drain']}")
    for k, v in query_results.items():
        print(f"  {k}: P50 {v['latency_ms']['p50']}ms P95 {v['latency_ms']['p95']}ms result={v['result']}")
    if "concurrent_sdk" in rec.extra:
        print("concurrent sdk:", rec.extra["concurrent_sdk"])
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        rc = 2
    sys.exit(rc)
