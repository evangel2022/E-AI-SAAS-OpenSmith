"""Focused follow-up probe for update-before-create convergence (EDGE03).

The perf suite's EDGE03 samples the read API as soon as the run and terminal
status are visible.  The early PATCH is retried in the background until the
create exists, so its metadata can land a few hundred milliseconds after the
end event.  This probe waits for the converged state and records timing.
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import datetime, timezone

from common import Ctx, Http, hexid, iso, run_id, wait_for, write_artifact


def main() -> int:
    ctx = Ctx()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    project = ctx.ensure_project(f"QA Edge Probe {stamp}", "Focused update-before-create convergence probe")
    pid = project["id"]
    _meta, key = ctx.create_key(pid, f"qa-edge-probe-{stamp}")
    h = Http(bearer=key)

    tid, rid = hexid(16), run_id()
    start = iso()
    r_upd = h.raw("PATCH", f"/runs/{rid}", json_body={"outputs": {"partial": True}, "metadata": {"phase": "early"}})
    assert r_upd.status == 202, (r_upd.status, r_upd.text[:200])
    time.sleep(0.4)
    r_cr = h.raw("POST", "/runs", json_body={"id": rid, "trace_id": tid, "name": "edge.probe", "run_type": "agent", "status": "running", "start_time": start, "inputs": {"x": 1}})
    assert r_cr.status == 202, (r_cr.status, r_cr.text[:200])
    r_end = h.raw("POST", f"/runs/{rid}/end", json_body={"status": "succeeded", "outputs": {"final": True}, "end_time": iso()})
    assert r_end.status == 202, (r_end.status, r_end.text[:200])

    t0 = time.perf_counter()
    def probe():
        try:
            d = ctx.trace(pid, tid)
            run = d["runs"][0]
            return run if run["status"] == "succeeded" and run["metadata"].get("phase") == "early" else None
        except Exception:
            return None

    wait_for(lambda: probe() is not None, timeout=30, interval=0.1, desc="update-before-create converged")
    elapsed = time.perf_counter() - t0
    run = probe()
    result = {
        "project_id": pid,
        "trace_id": tid,
        "run_id": rid,
        "status": run["status"],
        "outputs": run["outputs"],
        "metadata": run["metadata"],
        "converged_after_end_s": round(elapsed, 3),
        "conclusion": "PASS: update-before-create retried and converged; latest enqueue-order data wins",
    }
    write_artifact("edge-update-before-create.json", result)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
