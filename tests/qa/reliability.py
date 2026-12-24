"""OpenSmith v0.1.1 — worker recovery / durability checks (real Compose stack).

Coordinate with the lead before running: this script stops, kills and starts the
`worker` container (it does NOT reset anything; PostgreSQL volume is preserved).

  Phase Q: stop worker -> accept 1,000 runs (200 traces x 5) while it is down ->
           verify durable queued jobs + 0 runs -> start worker -> all 1,000 persisted.
  Phase K: accept 3,000 runs (600 traces x 5) as 6 batches; SIGKILL (`docker compose
           kill worker`) ~1s in -> inspect queued/processing jobs -> start worker ->
           lease recovery + drain -> all 3,000 runs persisted, no dead letters.

Outputs: artifacts/qa/reliability.json, artifacts/qa/reliability-run.log
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/reliability.py
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

from common import (
    ARTIFACTS, Ctx, Http, compose, hexid, iso, pg_query, pg_scalar, run_id, utcnow, wait_for, write_artifact,
)
from results import Recorder


def make_dataset(n_traces: int, stamp: str) -> tuple[list[dict], list[str]]:
    now = utcnow()
    events: list[dict] = []
    tids: list[str] = []
    for i in range(n_traces):
        tid = hexid(16)
        tids.append(tid)
        root = run_id()
        base = now - timedelta(seconds=30) - timedelta(milliseconds=i * 5)
        th = f"qa-reliability-thread-{stamp}-{i // 10}"
        specs = [
            (root, "rel.agent", "agent", 0, 100, None, None, None),
            (run_id(), "rel.llm.plan", "llm", 5, 55, "gpt-4o-mini", "openai", {"input_tokens": 20, "output_tokens": 5}),
            (run_id(), "rel.tool", "tool", 60, 80, None, None, None),
            (run_id(), "rel.llm.synth", "llm", 85, 145, "gpt-4o", "openai", {"input_tokens": 15, "output_tokens": 4}),
            (run_id(), "rel.retriever", "retriever", 150, 160, None, None, None),
        ]
        for rid, name, rtype, off, dur, model, provider, tokens in specs:
            run = {
                "id": rid, "trace_id": tid, "thread_id": th, "parent_run_id": None if rid == root else root,
                "name": name, "run_type": rtype, "status": "succeeded",
                "start_time": iso(base + timedelta(milliseconds=off)), "end_time": iso(base + timedelta(milliseconds=off + dur)),
                "inputs": {"i": i}, "outputs": {"ok": True}, "metadata": {"qa": "reliability", "i": i},
                "tags": ["qa-reliability", stamp], "events": [{"name": f"{name}.done", "attributes": {"i": i}}],
                "model": model, "provider": provider,
            }
            if tokens:
                run["token_usage"] = tokens
            events.append({"op": "create", "event_id": f"rel-{tid}-{rid}", "run": run})
    return events, tids


def worker_state() -> str:
    rc, out, err = compose("ps", "-q", "worker")
    cid = out.strip().splitlines()[0] if out.strip() else ""
    if not cid:
        return "missing"
    rc2, out2, _ = compose("inspect", "-f", "{{.State.Status}} {{.State.Health.Status}}", cid, timeout=30)
    return out2.strip() or "unknown"


def wait_ready(timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = Http(timeout=5).raw("GET", "/ready")
            last = r.body
            if r.status == 200 and isinstance(r.body, dict) and r.body.get("status") == "ok":
                return r.body
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(2)
    raise TimeoutError(f"stack not ready within {timeout}s; last={last}")


def main() -> int:
    rec = Recorder("reliability")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    project = ctx.ensure_project(f"QA Reliability {stamp}", "Worker durability / lease recovery project")
    pid = project["id"]
    _, key = ctx.create_key(pid, f"qa-reliability-{stamp}")
    kh = Http(bearer=key, timeout=120)
    rec.extra.update({"project_id": pid, "stamp": stamp})
    results: dict = {}

    def counts() -> dict:
        return {
            "runs": int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'")),
            "traces": int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'")),
            "jobs": pg_query(f"SELECT status, count(*) n FROM ingestion_jobs WHERE project_id='{pid}' GROUP BY status ORDER BY status"),
        }

    def job_stats() -> dict[str, int]:
        return {r["status"]: int(r["n"]) for r in pg_query(f"SELECT status, count(*) n FROM ingestion_jobs WHERE project_id='{pid}' GROUP BY status")}

    # ------------------------------------------------------------------ Phase Q: queued while worker down
    evs_q, tids_q = make_dataset(200, stamp)
    rec.info("REL00", "Stopping worker (graceful `docker compose stop worker`) to test queued durability", f"worker={worker_state()}")
    rc, out, err = compose("stop", "worker", timeout=90)
    assert rc == 0, f"stop worker failed: {out} {err}"
    time.sleep(1.0)
    ws = worker_state()
    results["queue_phase"] = {"worker_state_after_stop": ws}
    assert "exited" in ws or "created" in ws or ws == "missing", f"worker still running after stop: {ws}"

    with rec.case("REL01", "While worker is stopped: API accepts 1,000 runs (202), durable jobs queued, 0 runs persisted, API/readiness still responds") as ev:
        accepted = 0
        for i in range(0, len(evs_q), 500):
            r = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs_q[i:i + 500]})
            assert r.status == 202, f"batch while worker down: {r.status} {r.text[:160]}"
            accepted += len(r.body.get("accepted") or [])
        stats = job_stats()
        c = counts()
        ev.append(f"accepted={accepted} jobs={stats} runs={c['runs']} worker={worker_state()}")
        assert accepted == 1000
        assert stats.get("queued", 0) == 1000, f"jobs not durably queued: {stats}"
        assert c["runs"] == 0, f"runs persisted while worker down: {c['runs']}"
        # API reads still work; /ready is 200 degraded (DB+migrations OK, worker not ok)
        tr = ctx.api.raw("GET", "/traces", params={"project_id": pid})
        assert tr.status == 200, f"reads while worker down: {tr.status}"
        ready = Http(timeout=10).raw("GET", "/ready")
        ev.append(f"GET /traces -> 200 total={tr.body.get('total')}; /ready -> {ready.status} status={(ready.body or {}).get('status')} worker={(ready.body or {}).get('checks', {}).get('worker', {}).get('status')}")
        assert ready.status in (200, 503)
        results["queue_phase"].update({"accepted": accepted, "jobs_while_down": stats, "runs_while_down": c["runs"], "traces_read_status": tr.status, "ready_while_down": {"status": ready.status, "body_status": (ready.body or {}).get("status"), "worker": (ready.body or {}).get("checks", {}).get("worker", {})}})

    with rec.case("REL02", "Start worker -> all 1,000 queued runs drain; 200 traces; 0 dead letters; /ready returns ok") as ev:
        t0 = time.perf_counter()
        rc, out, err = compose("start", "worker", timeout=90)
        assert rc == 0, f"start worker failed: {out} {err}"
        try:
            wait_for(lambda: counts()["runs"] >= 1000, timeout=180, interval=1.0, desc="queued runs drained")
        except TimeoutError:
            pass
        drain_s = time.perf_counter() - t0
        c = counts()
        stats = job_stats()
        ready = wait_ready(timeout=90)
        ev.append(f"drain={drain_s:.2f}s runs={c['runs']} traces={c['traces']} jobs={stats} ready={ready.get('status')}")
        assert c["runs"] == 1000 and c["traces"] == 200, f"after start: {c}"
        assert stats.get("succeeded", 0) == 1000 and not stats.get("dead_letter") and not stats.get("queued") and not stats.get("processing"), f"jobs after drain: {stats}"
        results["queue_phase"].update({"drain_s": round(drain_s, 2), "runs": c["runs"], "traces": c["traces"], "jobs": stats, "ready": ready.get("status"), "throughput_runs_s": round(1000 / drain_s, 1)})

    # ------------------------------------------------------------------ Phase K: SIGKILL while processing
    evs_k, tids_k = make_dataset(600, stamp)
    base_runs = counts()["runs"]
    base_traces = counts()["traces"]
    results["kill_phase"] = {"base_runs": base_runs, "base_traces": base_traces}

    with rec.case("REL03", "Accept 3,000 runs (6 x 500) then SIGKILL worker mid-processing; accepted jobs survive (queued/processing), no lost acknowledgements") as ev:
        t0 = time.perf_counter()
        for i in range(0, len(evs_k), 500):
            r = kh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs_k[i:i + 500]})
            assert r.status == 202, f"kill-phase batch: {r.status} {r.text[:160]}"
        accept_s = time.perf_counter() - t0
        time.sleep(1.2)  # let the worker pick up some jobs so the kill lands in-flight
        rc, out, err = compose("kill", "worker", timeout=60)
        assert rc == 0, f"kill worker failed: {out} {err}"
        time.sleep(1.0)
        ws = worker_state()
        stats = job_stats()
        c = counts()
        ev.append(f"accept={accept_s:.2f}s worker={ws} jobs={stats} runs={c['runs']} (base {base_runs})")
        assert "exited" in ws or ws == "missing" or "dead" in ws or "killed" in ws.lower() or "stopped" in ws.lower(), f"worker not dead after kill: {ws}"
        assert sum(stats.values()) >= 3000, f"jobs missing after kill: {stats}"
        assert c["runs"] >= base_runs, "runs regressed"
        results["kill_phase"].update({"accept_s": round(accept_s, 2), "worker_state_after_kill": ws, "jobs_after_kill": stats, "runs_after_kill": c["runs"], "traces_after_kill": c["traces"]})

    with rec.case("REL04", "Start worker after SIGKILL: lease recovery + retries persist all 3,000 runs/600 traces with 0 dead letters") as ev:
        t0 = time.perf_counter()
        rc, out, err = compose("start", "worker", timeout=90)
        assert rc == 0, f"start worker failed: {out} {err}"
        target = base_runs + 3000
        try:
            wait_for(lambda: counts()["runs"] >= target, timeout=240, interval=2.0, desc="lease recovery + drain")
        except TimeoutError:
            pass
        recovery_s = time.perf_counter() - t0
        c = counts()
        stats = job_stats()
        ready = wait_ready(timeout=120)
        ev.append(f"recovery={recovery_s:.2f}s runs={c['runs']} (target {target}) traces={c['traces']} jobs={stats} ready={ready.get('status')}")
        assert c["runs"] == target, f"runs after recovery {c['runs']} != {target} ({stats})"
        assert c["traces"] == base_traces + 600, f"traces={c['traces']} expected {base_traces + 600}"
        assert stats.get("succeeded", 0) == 3000 + 1000, f"jobs succeeded={stats.get('succeeded')} expected 4000"
        assert not stats.get("dead_letter"), f"dead letters after recovery: {stats}"
        assert not stats.get("queued") and not stats.get("processing"), f"jobs left pending: {stats}"
        # duplicate check: 5 runs per trace exactly, no extra rows
        dup = pg_query(f"SELECT trace_id, count(*) n FROM runs WHERE project_id='{pid}' GROUP BY trace_id HAVING count(*) <> 5")
        assert not dup, f"traces with != 5 runs (duplicates/loss): {dup[:5]}"
        results["kill_phase"].update({"recovery_s": round(recovery_s, 2), "runs": c["runs"], "traces": c["traces"], "jobs": stats, "dead_letters": 0, "ready": ready.get("status"), "duplicate_or_incomplete_traces": 0})

    rec.extra["results"] = results
    rec.save()
    print("\n=== RELIABILITY SUMMARY ===")
    print(json.dumps(results, indent=2, default=str)[:1800])
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        rc = 2
    sys.exit(rc)
