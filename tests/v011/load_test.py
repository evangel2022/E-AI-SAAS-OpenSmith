"""OpenSmith v0.1.1 — sustained load (>10k runs), queue catch-up, worker-kill recovery, 100 SDK clients and query latency.

This is independent load verification against the real Compose stack (API ->
durable queue -> Worker -> PostgreSQL), not a unit benchmark. It creates a
dedicated project, so existing acceptance data is untouched.

Run (from repo root, with backend/.venv):
  backend/.venv/Scripts/python.exe tests/v011/load_test.py

Outputs: artifacts/v0.1.1/load/load-test.json, load-test.log, timeline.json
"""
from __future__ import annotations

import json
import statistics
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "qa"))
sys.path.insert(0, str(ROOT / "sdks" / "python"))

from common import (  # noqa: E402
    API_URL,
    Ctx,
    Http,
    compose,
    hexid,
    iso,
    latency_stats,
    pg_query,
    pg_scalar,
    run_id,
    utcnow,
    wait_for,
)
import opensmith  # noqa: E402

OUT = ROOT / "artifacts" / "v0.1.1" / "load"
OUT.mkdir(parents=True, exist_ok=True)
LOG_LINES: list[str] = []
SAMPLES: list[dict] = []


def log(msg: str) -> None:
    line = f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}Z] {msg}"
    print(line, flush=True)
    LOG_LINES.append(line)


def pct(values: list[float], p: float) -> float:
    return latency_stats(values)[f"p{int(p)}"]


def docker_stats() -> dict:
    try:
        p = subprocess.run(
            [
                "docker", "stats", "--no-stream", "--format",
                "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}",
                "opensmith-api-1", "opensmith-worker-1", "opensmith-postgres-1", "opensmith-web-1",
            ],
            capture_output=True, text=True, timeout=20,
        )
        out = {}
        for line in p.stdout.splitlines():
            parts = line.split("|")
            if len(parts) == 4:
                out[parts[0]] = {"cpu": parts[1], "mem": parts[2], "mem_pct": parts[3]}
        return out
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}


def make_dataset(n_traces: int, stamp: str, hot_thread: str) -> list[list[dict]]:
    now = utcnow()
    batches: list[list[dict]] = []
    events: list[dict] = []
    for i in range(n_traces):
        tid = hexid(16)
        base = now - timedelta(seconds=i * 0.1)
        thread = hot_thread if i < 100 else f"v011-load-thread-{stamp}-{i}"
        root, llm1, tool, llm2, retr = run_id(), run_id(), run_id(), run_id(), run_id()
        fail = (i % 10 == 0)
        specs = [
            (root, "v011.load.agent", "agent", "succeeded", 0, 100, None, None, None, None),
            (llm1, "v011.load.llm.plan", "llm", "succeeded", 5, 55, "gpt-4o-mini", "openai", {"input_tokens": 100, "output_tokens": 20}, None),
            (tool, "v011.load.tool.lookup", "tool", "succeeded", 60, 80, None, None, None, None),
            (llm2, "v011.load.llm.synth", "llm", "failed" if fail else "succeeded", 85, 145, "gpt-4o", "openai", {"input_tokens": 80, "output_tokens": 10}, {"message": "simulated upstream error", "type": "UpstreamError", "code": "load_503"} if fail else None),
            (retr, "v011.load.retriever.docs", "retriever", "succeeded", 150, 160, None, None, None, None),
        ]
        for rid, name, rtype, status, off, dur, model, provider, tokens, error in specs:
            run = {
                "id": rid, "trace_id": tid, "parent_run_id": None if rid == root else root,
                "thread_id": thread, "name": name, "run_type": rtype, "status": status,
                "start_time": iso(base + timedelta(milliseconds=off)),
                "end_time": iso(base + timedelta(milliseconds=off + dur)),
                "inputs": {"index": i, "step": name}, "outputs": {"ok": status == "succeeded", "index": i},
                "error": error, "metadata": {"qa": "v011-load", "i": i}, "tags": ["v0.1.1", "load"],
                "events": [{"name": f"{name}.done", "attributes": {"i": i}}],
                "model": model, "provider": provider,
            }
            if tokens:
                run["token_usage"] = tokens
            events.append({"op": "create", "event_id": f"{stamp}-{tid}-{rid}", "run": run})
            if len(events) == 500:
                batches.append(events)
                events = []
    if events:
        batches.append(events)
    return batches


def db_snapshot(pid: str) -> dict:
    out = {}
    try:
        out["runs"] = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
        out["traces"] = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'"))
        out["jobs_queued"] = int(pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND status='queued'"))
        out["jobs_processing"] = int(pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND status='processing'"))
        out["jobs_succeeded"] = int(pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND status='succeeded'"))
        out["jobs_dead"] = int(pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND status='dead_letter'"))
        out["connections"] = int(pg_scalar("SELECT count(*) FROM pg_stat_activity WHERE datname='opensmith'"))
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)[:160]
    return out


def sampler(stop: threading.Event, pid: str, t0: float, interval: float = 1.5) -> None:
    while not stop.is_set():
        sample = {"t": round(time.perf_counter() - t0, 2), **db_snapshot(pid)}
        if len(SAMPLES) % 2 == 0:
            sample["docker"] = docker_stats()
        SAMPLES.append(sample)
        stop.wait(interval)


def main() -> int:
    started = utcnow()
    ctx = Ctx()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    project = ctx.ensure_project(f"v0.1.1 Load {stamp}", "v0.1.1 sustained load / queue catch-up / worker-kill recovery")
    pid = project["id"]
    _km, key = ctx.create_key(pid, f"v011-load-{stamp}")
    h = Http(bearer=key, timeout=180)
    result: dict = {
        "suite": "v0.1.1-load",
        "started_at": iso(started),
        "project_id": pid,
        "project_name": project["name"],
        "host": {"engine": "Docker Compose", "workers": 1, "worker_concurrency": 8},
    }
    log(f"project={pid} key_prefix={_km.get('prefix')} api={API_URL}")

    # ---------------- Phase 1: sustained 15,000 runs (3,000 traces x 5) over ~30s ----------------
    n_traces = 3000
    hot_thread = f"v011-load-hot-{stamp}"
    batches = make_dataset(n_traces, stamp, hot_thread)
    total_events = sum(len(b) for b in batches)
    result["phase1"] = {"traces": n_traces, "runs": total_events, "batches": len(batches), "batch_size": 500, "planned_input_seconds": 30}
    log(f"PHASE1 built {n_traces} traces x5 = {total_events} events in {len(batches)} batches")

    t0 = time.perf_counter()
    stop = threading.Event()
    th = threading.Thread(target=sampler, args=(stop, pid, t0), daemon=True)
    th.start()
    accept_ms: list[float] = []
    accepted = rejected = 0
    errors: list[str] = []
    send_start = time.perf_counter()
    target_interval = 1.0  # 30 batches over ~30s -> sustained input, Worker lags behind
    for bi, evs in enumerate(batches):
        target = send_start + bi * target_interval
        wait = target - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        r = h.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        accept_ms.append(r.elapsed_ms)
        if r.status == 202 and isinstance(r.body, dict):
            accepted += len(r.body.get("accepted") or [])
            rejected += len(r.body.get("rejected") or [])
            if bi == 0:
                log(f"first batch accepted={len(r.body.get('accepted') or [])} status={r.status} ms={r.elapsed_ms:.1f}")
        else:
            errors.append(f"batch {bi}: HTTP {r.status} {r.text[:140]}")
            log(f"ERROR batch {bi}: HTTP {r.status} {r.text[:140]}")
    send_wall = time.perf_counter() - send_start
    accept_wall = time.perf_counter() - t0
    recv_stats = latency_stats(accept_ms)
    log(f"PHASE1 send complete: accepted={accepted} rejected={rejected} errors={len(errors)} send_wall={send_wall:.2f}s accept_throughput={accepted/send_wall:.1f}/s")

    def phase1_done() -> bool:
        return int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'")) >= total_events

    drain_start = time.perf_counter()
    wait_for(phase1_done, timeout=600, interval=1.0, desc="15k runs persisted")
    drain_wall = time.perf_counter() - send_start
    catchup_after_send = drain_wall - send_wall
    snap1 = db_snapshot(pid)
    log(f"PHASE1 drained: runs={snap1['runs']} traces={snap1['traces']} jobs={ {k:v for k,v in snap1.items() if k.startswith('jobs_')} } drain_from_send_start={drain_wall:.2f}s catchup_after_send={catchup_after_send:.2f}s")

    stop.set()
    th.join(timeout=5)
    samples1 = list(SAMPLES)
    peak_backlog = max((s.get("jobs_queued", 0) + s.get("jobs_processing", 0)) for s in samples1) if samples1 else 0
    peak_queued = max((s.get("jobs_queued", 0)) for s in samples1) if samples1 else 0
    result["phase1"].update({
        "accepted": accepted, "rejected": rejected, "errors": errors[:10],
        "send_wall_s": round(send_wall, 3), "accept_throughput_runs_s": round(accepted / send_wall, 1),
        "accept_latency_ms": recv_stats,
        "drain_from_send_start_s": round(drain_wall, 3),
        "catchup_after_send_s": round(catchup_after_send, 3),
        "worker_effective_runs_s": round(total_events / drain_wall, 1),
        "peak_backlog_jobs": peak_backlog, "peak_queued_jobs": peak_queued,
        "persisted_runs": snap1["runs"], "persisted_traces": snap1["traces"],
        "jobs_final": {k: v for k, v in snap1.items() if k.startswith("jobs_")},
        "db_connections": snap1["connections"],
        "samples": len(samples1),
    })
    (OUT / "timeline-phase1.json").write_text(json.dumps(samples1, indent=2), encoding="utf-8")

    # ---------------- Phase 2: worker SIGKILL during a 5,000-run burst, then recovery ----------------
    p2_stamp = f"{stamp}-kill"
    p2_traces = 1000
    batches2 = make_dataset(p2_traces, p2_stamp, f"v011-kill-hot-{stamp}")
    total2 = sum(len(b) for b in batches2)
    base_runs = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
    log(f"PHASE2 accepted burst of {total2} runs; killing worker mid-processing")
    t2 = time.perf_counter()
    for bi, evs in enumerate(batches2):
        r = h.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        if not (r.status == 202 and isinstance(r.body, dict)):
            errors.append(f"kill batch {bi}: {r.status} {r.text[:140]}")
    time.sleep(1.3)
    rc, out, err = compose("kill", "worker", timeout=60)
    time.sleep(2.0)
    after_kill = db_snapshot(pid)
    log(f"PHASE2 SIGKILL rc={rc} after_kill={ {k:v for k,v in after_kill.items() if k != 'connections'} }")
    rc, out, err = compose("start", "worker", timeout=90)
    if rc != 0:
        errors.append(f"worker restart failed: {out[-200:]} {err[-200:]}")
    kill_recovery_start = time.perf_counter()
    target = base_runs + total2
    wait_for(lambda: int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'")) >= target, timeout=420, interval=2.0, desc="kill-phase recovery")
    recovery_s = time.perf_counter() - kill_recovery_start
    after_recovery = db_snapshot(pid)
    dup = pg_query(f"SELECT trace_id, count(*) n FROM runs WHERE project_id='{pid}' GROUP BY trace_id HAVING count(*) <> 5 LIMIT 5")
    log(f"PHASE2 recovered: runs={after_recovery['runs']} target={target} recovery={recovery_s:.2f}s dead={after_recovery['jobs_dead']} dup_traces={len(dup)}")
    result["phase2"] = {
        "runs": total2, "traces": p2_traces, "base_runs": base_runs, "target_runs": target,
        "kill_rc": rc, "jobs_after_kill": {k: v for k, v in after_kill.items() if k.startswith("jobs_")},
        "runs_after_kill": after_kill["runs"], "traces_after_kill": after_kill["traces"],
        "recovery_s": round(recovery_s, 2), "final": {k: v for k, v in after_recovery.items() if k.startswith("jobs_") or k in ("runs", "traces", "connections")},
        "duplicate_or_incomplete_traces": len(dup), "errors": errors[:10],
    }

    # ---------------- Phase 3: 100 concurrent real Python SDK clients ----------------
    log("PHASE3 100 concurrent real Python SDK clients (2-run nested traces)")
    sdk_state = {"clients": 100, "traces_expected": 100, "runs_expected": 200}
    client_latency: list[float] = []
    sdk_errors: list[str] = []
    before_sdk = db_snapshot(pid)

    def one_client(ci: int) -> tuple[bool, float, str]:
        t = time.perf_counter()
        th = f"v011-sdk-concurrent-{stamp}-{ci}"
        try:
            client = opensmith.OpenSmith(base_url=API_ROOT, api_key=key, flush_interval=10.0, batch_size=10, max_retries=5, timeout=20.0)
            with client.trace(name="v011.sdk.concurrent", thread_id=th) as tr:
                with tr.run("v011.sdk.agent", run_type="agent", inputs={"client": ci}, metadata={"client": ci}) as root:
                    # SDK contract: child runs are created through the trace
                    # and auto-link to the currently active parent (`root`).
                    with tr.run("v011.sdk.llm", run_type="llm", inputs={"prompt": f"client {ci}"}, model="gpt-4o-mini", provider="openai") as llm:
                        llm.set_outputs({"answer": f"ok-{ci}"})
                        llm.set_token_usage(input_tokens=10, output_tokens=5)
            client.shutdown()
            return True, time.perf_counter() - t, ""
        except Exception as exc:  # noqa: BLE001
            return False, time.perf_counter() - t, f"{type(exc).__name__}: {exc}"[:200]

    def sdk_phase():
        nonlocal sdk_errors, client_latency
        with ThreadPoolExecutor(max_workers=100) as ex:
            futs = [ex.submit(one_client, i) for i in range(100)]
            for fut in as_completed(futs):
                ok, elapsed, err = fut.result()
                client_latency.append(elapsed * 1000)
                if not ok:
                    sdk_errors.append(err)
        target_sdk_runs = before_sdk["runs"] + 200
        try:
            wait_for(lambda: int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'")) >= target_sdk_runs, timeout=180, interval=1.0, desc="100 SDK runs persisted")
        except Exception as exc:  # noqa: BLE001 - keep phase result diagnostics
            sdk_errors.append(f"wait_for: {type(exc).__name__}: {exc}"[:220])
        after_sdk = db_snapshot(pid)
        sdk_state.update({
            "errors": sdk_errors[:10], "error_count": len(sdk_errors),
            "client_latency_ms": latency_stats(client_latency),
            "final_runs": after_sdk["runs"], "final_traces": after_sdk["traces"],
            "persisted": after_sdk["runs"] >= target_sdk_runs and after_sdk["traces"] >= before_sdk["traces"] + 100,
            "target_runs": target_sdk_runs,
        })

    sdk_t0 = time.perf_counter()
    sdk_thread = threading.Thread(target=sdk_phase)
    sdk_thread.start()
    sdk_thread.join(timeout=240)
    sdk_state["wall_s"] = round(time.perf_counter() - sdk_t0, 2)
    result["phase3"] = sdk_state
    log(f"PHASE3 sdk clients={sdk_state.get('clients')} errors={sdk_state.get('error_count')} wall={sdk_state.get('wall_s')}s persisted={sdk_state.get('persisted')}")

    # ---------------- Phase 4: query latency P50/P95/P99 (20 reps each; export 3 reps) ----------------
    log("PHASE4 query latency (P50/P95/P99)")
    trace_id_hot = pg_scalar(f"SELECT id FROM traces WHERE project_id='{pid}' ORDER BY start_time DESC LIMIT 1")
    qdefs = [
        ("traces_page1", "/traces", {"project_id": pid, "page": 1, "page_size": 25}),
        ("traces_page50", "/traces", {"project_id": pid, "page": 50, "page_size": 25}),
        ("search_name", "/traces", {"project_id": pid, "search": "v011.load.llm.synth"}),
        ("filter_model", "/traces", {"project_id": pid, "model": "gpt-4o"}),
        ("filter_status_failed", "/traces", {"project_id": pid, "status": "failed"}),
        ("filter_thread_hot", "/traces", {"project_id": pid, "thread_id": hot_thread}),
        ("trace_detail", f"/traces/{trace_id_hot}", {"project_id": pid}),
        ("threads_list", "/threads", {"project_id": pid}),
        ("dashboard_24h", "/dashboard", {"project_id": pid, "range": "24h"}),
        ("dashboard_all", "/dashboard", {"project_id": pid, "range": "all"}),
    ]
    qres: dict[str, dict] = {}
    for name, path, params in qdefs:
        lat: list[float] = []
        statuses: list[int] = []
        last_total = None
        for _ in range(20):
            r = ctx.api.raw("GET", path, params=params, timeout=120)
            lat.append(r.elapsed_ms)
            statuses.append(r.status)
            if isinstance(r.body, dict):
                last_total = r.body.get("total") if "total" in r.body else (r.body.get("metrics") or {}).get("run_count")
        qres[name] = {"n": len(lat), "ok": all(s == 200 for s in statuses), "statuses": sorted(set(statuses)), "latency_ms": latency_stats(lat), "last_total": last_total}
        log(f"  {name}: P50={qres[name]['latency_ms']['p50']:.1f} P95={qres[name]['latency_ms']['p95']:.1f} P99={qres[name]['latency_ms']['p99']:.1f} ms total={last_total}")
    # export: 3 reps, session auth; can be large
    exp_lat: list[float] = []
    exp_bytes = 0
    for _ in range(3):
        r = ctx.api.raw("GET", f"/projects/{pid}/export", timeout=180)
        exp_lat.append(r.elapsed_ms)
        exp_bytes = len(r.text.encode("utf-8"))
    qres["export_ndjson"] = {"n": len(exp_lat), "latency_ms": latency_stats(exp_lat), "bytes": exp_bytes}
    log(f"  export_ndjson: P50={qres['export_ndjson']['latency_ms']['p50']:.1f} ms bytes={exp_bytes}")
    result["phase4"] = qres
    result["finished_at"] = iso()
    result["duration_s"] = round(time.perf_counter() - t0, 2)
    result["all_assertions"] = {
        "phase1_accepted": accepted == total_events and rejected == 0 and not errors,
        "phase1_persisted": snap1["runs"] == total_events and snap1["traces"] == n_traces,
        "phase1_no_dead": snap1["jobs_dead"] == 0 and snap1["jobs_queued"] == 0 and snap1["jobs_processing"] == 0,
        "phase2_recovered": after_recovery["runs"] == target and after_recovery["traces"] == n_traces + p2_traces and after_recovery["jobs_dead"] == 0 and len(dup) == 0,
        "phase3_sdk": sdk_state.get("persisted") and not sdk_errors,
        "phase4_all_200": all(v.get("ok", True) for v in qres.values()),
    }
    ok = all(result["all_assertions"].values())
    result["status"] = "PASS" if ok else "FAIL"
    (OUT / "load-test.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    (OUT / "load-test.log").write_text("\n".join(LOG_LINES) + "\n", encoding="utf-8")
    log(f"RESULT {result['status']} assertions={result['all_assertions']} duration={result['duration_s']}s")
    print(json.dumps({"status": result["status"], "assertions": result["all_assertions"], "phase1": result["phase1"], "phase2": result["phase2"], "phase3": {k: v for k, v in result["phase3"].items() if k not in ("client_latency_ms",)}, "duration_s": result["duration_s"]}, indent=2, default=str))
    return 0 if ok else 1


API_ROOT = API_URL.rsplit("/api/v1", 1)[0]

if __name__ == "__main__":
    sys.exit(main())
