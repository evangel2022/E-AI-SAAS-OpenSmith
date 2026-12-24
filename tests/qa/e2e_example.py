"""Run the bundled Python SDK example agent against the real API and verify the data.

Runs `examples/python/agent_demo.py` (simulated support agent, 2 turns, shared
thread, handled tool failure, feedback) with a fresh project-scoped key, then
independently verifies traces/runs/thread/feedback via HTTP.

Outputs: artifacts/qa/example-python.log, artifacts/qa/example-state.json, artifacts/qa/e2e-example.json
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/e2e_example.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import datetime, timezone

from common import ROOT, WEB_URL, Ctx, iso, write_artifact, wait_for
from results import Recorder


def main() -> int:
    rec = Recorder("e2e-example")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    project = ctx.ensure_project(f"QA Example {stamp}", "Independent QA run of examples/python/agent_demo.py")
    pid = project["id"]
    _, full_key = ctx.create_key(pid, f"qa-example-{stamp}")
    th = f"qa-example-thread-{stamp.lower()}-{os.urandom(3).hex()}"
    state = {"project_id": pid, "thread_id": th, "key_prefix": full_key[:20]}
    write_artifact("example-state.json", state)

    env = os.environ.copy()
    env.update({
        "OPENSMITH_BASE_URL": WEB_URL,
        "OPENSMITH_API_KEY": full_key,
        "OPENSMITH_THREAD_ID": th,
        "PYTHONIOENCODING": "utf-8",
    })
    script = ROOT / "examples" / "python" / "agent_demo.py"
    proc = subprocess.run(
        [sys.executable, str(script)], cwd=str(ROOT), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    log = "STDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr + f"\nexit={proc.returncode}\n"
    (ROOT / "artifacts" / "qa" / "example-python.log").write_text(log, encoding="utf-8")
    rec.info("EX01", "examples/python/agent_demo.py executed against real API", f"exit={proc.returncode} log=artifacts/qa/example-python.log")

    trace_ids = re.findall(r"trace\s*:\s*([0-9a-f]{32})", proc.stdout)
    state["trace_ids"] = trace_ids
    write_artifact("example-state.json", state)

    with rec.case("EX02", "Example exits 0, shares one thread across two traces, prints real IDs + metrics without leaking the API key") as ev:
        assert proc.returncode == 0, f"example exit={proc.returncode}; stderr tail={proc.stderr[-800:]}"
        assert len(trace_ids) == 2 and len(set(trace_ids)) == 2, f"expected 2 trace ids in output, got {trace_ids}; stdout={proc.stdout[-400:]}"
        assert f"Thread id (both turns): {th}" in proc.stdout, "thread id line missing"
        assert "SDK metrics:" in proc.stdout
        assert full_key not in proc.stdout and full_key not in proc.stderr, "FULL API KEY leaked in example output"
        assert "SIMULATED" in proc.stdout and "no external model call occurred" in proc.stdout, "example should be honestly marked simulated"
        ev.append(f"traces={trace_ids} thread={th}")

    with rec.case("EX03", "Example data persisted: 2 traces in thread, nested agent/retriever/tool runs, handled tool error, feedback, cost/tokens") as ev:
        terminals = {"succeeded", "failed", "cancelled", "interrupted"}

        def _settled():
            d = ctx.api.get(f"/threads/{th}", params={"project_id": pid})
            ts = d.get("traces") or []
            rs = d.get("runs") or []
            if len(ts) < 2 or not rs:
                return None
            if any(r.get("status") not in terminals for r in rs) or any(t.get("status") not in terminals for t in ts):
                return None
            return d

        td = wait_for(_settled, timeout=120, desc="example thread traces settled")
        traces = td.get("traces") or []
        runs = td.get("runs") or []
        feedback = td.get("feedback") or []
        ev.append(f"traces={[(t['name'], t['status'], t['run_count']) for t in traces]} runs={len(runs)} feedback={len(feedback)}")
        assert {t["id"] for t in traces} == set(trace_ids), f"thread trace ids {[t['id'] for t in traces]} != output {trace_ids}"
        # Per contract the trace name is the root run name (the example's
        # client.trace("support-turn-N") label is local only; the root run is "support-agent").
        assert {t["name"] for t in traces} == {"support-agent"}, f"trace names={[t['name'] for t in traces]}"
        run_counts = {t["status"]: t["run_count"] for t in traces}
        assert run_counts == {"failed": 5, "succeeded": 3}, f"per-trace run counts={run_counts}"
        assert len(runs) >= 6, f"expected nested runs across 2 turns, got {len(runs)}"
        types = {r["run_type"] for r in runs}
        assert {"agent", "tool", "retriever"}.issubset(types), f"run types={types}"
        roots = [r for r in runs if r["parent_run_id"] is None]
        assert len(roots) == 2, f"expected 2 root agent runs, got {[r['name'] for r in roots]}"
        # The example reports its (simulated) model on the LLM/agent runs that call it.
        assert any((r["model"] or "") for r in runs), "no run reports a model"
        assert any(r["provider"] == "mock" for r in runs), f"no run reports the simulated mock provider: {[(r['name'], r['provider']) for r in runs]}"
        failed = [r for r in runs if r["status"] == "failed"]
        assert failed, "handled tool failure run not persisted as failed"
        assert any("ticket" in (r["name"] + str(r.get("error"))).lower() or "lookup" in r["name"].lower() for r in failed), f"failed runs={[(r['name'], r.get('error')) for r in failed]}"
        # trace statuses: one with a failed child => failed; other succeeded
        st = {t["status"] for t in traces}
        assert st == {"failed", "succeeded"}, f"trace statuses={st} (turn 1 has a handled tool failure, turn 2 is clean)"
        assert len(feedback) == 2, f"expected 2 feedback rows on thread, got {len(feedback)}"
        assert all(f["source"] == "programmatic" and f["score"] == 1 for f in feedback), f"feedback={[(f['source'], f['score']) for f in feedback]}"
        assert any("helpful" in (f["comment"] or "") for f in feedback), "turn1 feedback comment missing"
        # tokens + cost on at least the LLM/agent runs
        priced = [r for r in runs if (r.get("cost_estimate") or {}).get("status") == "estimated"]
        assert priced, "no priced runs in example data"
        assert sum(r["token_usage"]["total_tokens"] for r in runs) > 0, "no tokens reported"
        ev.append(f"roots={[r['name'] for r in roots]} failed={[r['name'] for r in failed]} feedback={len(feedback)} priced={len(priced)}")
        state["run_ids"] = [r["id"] for r in runs]
        state["feedback_ids"] = [f["id"] for f in feedback]
        write_artifact("example-state.json", state)

    with rec.case("EX04", "Example's two traces are visible in Trace Explorer with the shared thread filter and model/cost data") as ev:
        by_thread = ctx.traces(pid, thread_id=th)
        assert by_thread["total"] == 2, f"thread filter total={by_thread['total']}"
        for t in by_thread["items"]:
            assert t["run_count"] >= 3, f"trace {t['name']} run_count={t['run_count']}"
            assert t["models"], f"trace {t['name']} models missing"
            assert (t.get("cost_estimate") or {}).get("estimated_cost", 0) > 0, f"trace {t['name']} cost missing: {t.get('cost_estimate')}"
        ev.append(f"thread filter total=2; models={[t['models'] for t in by_thread['items']]}")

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
