"""OpenSmith v0.1.1 — independent TypeScript SDK real upload E2E.

Builds nothing here: expects `npm run build --prefix sdks/typescript` to have
produced dist/index.js. Runs tests/qa/ts_e2e/upload.mjs with the real API key
and a fresh project, then independently verifies via HTTP (no SQL inserts).

Outputs: artifacts/qa/e2e-typescript-sdk.json, artifacts/qa/e2e-typescript-sdk-state.json
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/e2e_typescript_sdk.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

from common import ROOT, WEB_URL, Ctx, hexid, iso, utcnow, write_artifact
from results import Recorder


def main() -> int:
    rec = Recorder("e2e-typescript-sdk")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    project = ctx.ensure_project(f"QA TS {stamp}", "Independent QA real TypeScript SDK upload project")
    pid = project["id"]
    key_meta, full_key = ctx.create_key(pid, f"qa-e2e-ts-{stamp}")

    trace1, trace2 = hexid(16), hexid(16)
    th = f"qa-ts-thread-{stamp.lower()}-{hexid(4)}"
    state: dict = {
        "created_at": iso(), "project_id": pid, "project_name": project["name"],
        "key_id": key_meta["id"], "key_prefix": key_meta["prefix"],
        "traces": {"success": trace1, "failure": trace2}, "thread_id": th,
    }
    write_artifact("e2e-typescript-sdk-state.json", state)

    env = os.environ.copy()
    env.update({
        "OPENSMITH_BASE_URL": WEB_URL,
        "OPENSMITH_API_KEY": full_key,
        "QA_TS_TRACE1": trace1,
        "QA_TS_TRACE2": trace2,
        "QA_TS_THREAD": th,
        "QA_TS_TAG": stamp,
        "QA_TS_SDK_ENTRY": str(ROOT / "sdks" / "typescript" / "dist" / "index.js"),
    })
    log_path = ROOT / "artifacts" / "qa" / "ts-sdk-upload.log"
    proc = subprocess.run(
        ["node", str(ROOT / "tests" / "qa" / "ts_e2e" / "upload.mjs")],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    log_path.write_text("STDOUT:\n" + proc.stdout + "\nSTDERR:\n" + proc.stderr + f"\nexit={proc.returncode}\n", encoding="utf-8")
    rec.info("TS01", "TypeScript SDK upload subprocess ran", f"exit={proc.returncode} log=artifacts/qa/ts-sdk-upload.log")

    result = None
    with rec.case("TS02", "TypeScript SDK nested trace/run contexts + feedback uploaded successfully (exit 0, no SDK errors)") as ev:
        assert proc.returncode == 0, f"node exit={proc.returncode}; stderr={proc.stderr[-600:]}"
        lines = [l for l in proc.stdout.strip().splitlines() if l.strip()]
        assert lines, f"no stdout from upload.mjs; stderr={proc.stderr[-400:]}"
        result = json.loads(lines[-1])
        ev.append(f"ids={json.dumps(result['ids'])} feedbackIds={result['feedbackIds']} errors={result['errors']} dropped={result['droppedEvents']}")
        assert not result.get("errors"), f"SDK reported errors: {result['errors']}"
        assert result.get("droppedEvents", 0) == 0, "events dropped"
        ids = result["ids"]
        assert all(ids["trace1"].get(k) for k in ("root", "llm1", "tool", "llm2")), f"missing run ids: {ids['trace1']}"
        assert ids["trace2"].get("root") and ids["trace2"].get("llm"), f"missing failure run ids: {ids['trace2']}"
        assert result["feedbackIds"].get("positive") and result["feedbackIds"].get("negative"), f"missing feedback ids: {result['feedbackIds']}"
        state["run_ids"] = ids
        state["feedback_ids"] = result["feedbackIds"]
        write_artifact("e2e-typescript-sdk-state.json", state)

    ids = state["run_ids"]
    with rec.case("V01", "TS trace 1 persisted: 4 runs, root->3 children parent links, succeeded; run types llm/tool") as ev:
        d = ctx.wait_trace_settled(pid, trace1, runs_expected=4, timeout=120)
        runs = {r["id"]: r for r in d["runs"]}
        exp = [ids["trace1"]["root"], ids["trace1"]["llm1"], ids["trace1"]["tool"], ids["trace1"]["llm2"]]
        ev.append(f"trace status={d['trace']['status']} runs={sorted(runs)}")
        assert set(runs) == set(exp), f"run ids mismatch: {sorted(runs)} vs {sorted(exp)}"
        root = runs[ids["trace1"]["root"]]
        assert root["parent_run_id"] is None and root["run_type"] == "agent" and root["status"] == "succeeded", f"root={root['run_type']}/{root['status']}/{root['parent_run_id']}"
        for k in ("llm1", "tool", "llm2"):
            assert runs[ids["trace1"][k]]["parent_run_id"] == root["id"], f"{k} parent mismatch"
        assert runs[ids["trace1"]["llm1"]]["run_type"] == "llm" and runs[ids["trace1"]["tool"]]["run_type"] == "tool"
        assert all(r["source"] == "sdk" for r in d["runs"]), f"sources={[r['source'] for r in d['runs']]}"
        assert d["trace"]["status"] == "succeeded" and d["trace"]["run_count"] == 4

    with rec.case("V02", "TS run payloads: inputs/outputs/events/metadata persisted, secrets redacted") as ev:
        d = ctx.trace(pid, trace1)
        runs = {r["id"]: r for r in d["runs"]}
        root = runs[ids["trace1"]["root"]]
        assert "Q3 revenue" in json.dumps(root["inputs"]), f"inputs={root['inputs']}"
        assert root["inputs"]["password"] == "[REDACTED]", f"password not redacted: {root['inputs']}"
        assert root["metadata"].get("api_key") == "[REDACTED]", f"metadata api_key={root['metadata']}"
        assert root["metadata"].get("qa") == "typescript-e2e", f"metadata={root['metadata']}"
        assert any(e["name"] == "plan.created" for e in root["events"]), f"events={[e['name'] for e in root['events']]}"
        tool = runs[ids["trace1"]["tool"]]
        assert tool["metadata"].get("authorization") == "[REDACTED]", f"authorization not redacted: {tool['metadata']}"
        assert tool["outputs"]["hits"] == 3, f"tool outputs={tool['outputs']}"
        llm1 = runs[ids["trace1"]["llm1"]]
        assert any(e["name"] == "llm.response" for e in llm1["events"]), f"llm events={llm1['events']}"
        ev.append(f"root tags={root['tags']} events={[e['name'] for e in root['events']]}; secrets redacted")

    with rec.case("V03", "TS token usage/model/provider/cost estimates match reported values") as ev:
        d = ctx.trace(pid, trace1)
        runs = {r["id"]: r for r in d["runs"]}
        llm1 = runs[ids["trace1"]["llm1"]]
        tu = llm1["token_usage"]
        ev.append(f"llm1 usage={tu} model={llm1['model']} provider={llm1['provider']} cost={llm1['cost_estimate'].get('estimated_cost')}")
        assert tu == {"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500, "cached_tokens": 200, "reasoning_tokens": 0}, f"tokens={tu}"
        assert llm1["model"] == "gpt-4o-mini" and llm1["provider"] == "openai"
        ce = llm1["cost_estimate"]
        assert ce["status"] == "estimated" and ce["estimated_cost"] > 0
        pr, bill = ce["pricing"], ce["billable"]
        expected = (bill["uncached_input_tokens"] * pr["input_price_per_million"] + bill["cached_input_tokens"] * pr["cached_input_price_per_million"] + bill["output_tokens"] * pr["output_price_per_million"]) / 1_000_000
        assert abs(expected - ce["estimated_cost"]) < 1e-9, f"cost {ce['estimated_cost']} != {expected}"
        llm2 = runs[ids["trace1"]["llm2"]]
        assert llm2["model"] == "gpt-4o" and llm2["token_usage"]["total_tokens"] == 1100, f"llm2={llm2['token_usage']}"
        assert llm2["token_usage"]["reasoning_tokens"] == 50
        assert llm2["cost_estimate"]["estimated_cost"] > llm1["cost_estimate"]["estimated_cost"]

    with rec.case("V04", "TS failure trace: failed root/error, child succeeded; feedback on both runs is returned") as ev:
        d = ctx.wait_trace_settled(pid, trace2, runs_expected=2, timeout=120)
        runs = {r["id"]: r for r in d["runs"]}
        root2 = runs[ids["trace2"]["root"]]
        ev.append(f"root status={root2['status']} error={root2['error']} trace status={d['trace']['status']}")
        assert root2["status"] == "failed" and root2["error"]["message"] == "Upstream timeout after 30s (TS)", f"error={root2['error']}"
        assert runs[ids["trace2"]["llm"]]["status"] == "succeeded", "child should be succeeded"
        assert d["trace"]["status"] == "failed"
        fb1 = ctx.trace(pid, trace1).get("feedback") or []
        fb2 = d.get("feedback") or []
        assert any(f["id"] == state["feedback_ids"]["positive"] and f["score"] == 1 for f in fb1), f"positive feedback missing: {fb1}"
        assert any(f["id"] == state["feedback_ids"]["negative"] and f["score"] == -1 for f in fb2), f"negative feedback missing: {fb2}"
        assert all(f["source"] == "programmatic" for f in fb1 + fb2), f"sources={[f['source'] for f in fb1 + fb2]}"
        assert any(e["name"] == "retry.scheduled" for e in root2["events"]), f"root2 events={[e['name'] for e in root2['events']]}"

    with rec.case("V05", "TS thread groups both traces; thread list/detail reflect 2 traces / 6 runs; search sees TS tag") as ev:
        td = ctx.api.get(f"/threads/{th}", params={"project_id": pid})
        thread_obj = td.get("thread", td)
        traces = td.get("traces") or []
        ev.append(f"thread trace_count={thread_obj.get('trace_count')} run_count={thread_obj.get('run_count')} traces={[t['id'] for t in traces]}")
        assert {t["id"] for t in traces} == {trace1, trace2}, f"traces={[t['id'] for t in traces]}"
        assert len(td.get("runs") or []) == 6, f"runs={len(td.get('runs') or [])}"
        by_thread = ctx.traces(pid, thread_id=th)
        assert {x["id"] for x in by_thread["items"]} == {trace1, trace2}, f"thread filter={[x['id'] for x in by_thread['items']]}"
        by_tag = ctx.traces(pid, search=stamp)
        assert {x["id"] for x in by_tag["items"]} >= {trace1, trace2}, f"tag search items={[x['id'] for x in by_tag['items']]}"
        by_failed = ctx.traces(pid, status="failed", search=stamp)
        assert any(x["id"] == trace2 for x in by_failed["items"]), "failed status filter missed trace2"
        by_model = ctx.traces(pid, model="gpt-4o", search=stamp)
        assert any(x["id"] == trace1 for x in by_model["items"]), "model gpt-4o filter missed trace1"
        ev.append(f"thread filter={by_thread['total']} tag search={by_tag['total']} failed={by_failed['total']} gpt-4o={by_model['total']}")

    rec.extra["state"] = state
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
