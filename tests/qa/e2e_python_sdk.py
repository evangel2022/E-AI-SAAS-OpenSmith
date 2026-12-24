"""OpenSmith v0.1.1 — real Python SDK ingestion E2E (independent QA).

Installs/uses the SDK from sdks/python (editable), talks to the real Compose
stack through the Web proxy origin, then verifies persisted state via the HTTP
API. No mocked transport, no direct SQL inserts.

Outputs: artifacts/qa/e2e-python-sdk.json, artifacts/qa/e2e-python-sdk-state.json

Usage:
  tests/qa/.venv/Scripts/python.exe tests/qa/e2e_python_sdk.py
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import datetime, timezone

from common import (
    ARTIFACTS, ROOT, WEB_URL, Ctx, Http, admin_login, hexid, iso, run_id, thread_id, utcnow, wait_for,
    write_artifact, redact,
)
from results import Recorder


def main() -> int:
    rec = Recorder("e2e-python-sdk")
    sys.path.insert(0, str(ROOT / "sdks" / "python"))
    import opensmith  # noqa: PLC0415

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    project = ctx.ensure_project(f"QA E2E {stamp}", "Independent QA real SDK/OTLP acceptance project")
    pid = project["id"]
    key_meta, full_key = ctx.create_key(pid, f"qa-e2e-python-{stamp}")
    state: dict = {
        "created_at": iso(),
        "project_id": pid,
        "project_name": project["name"],
        "key_id": key_meta["id"],
        "key_prefix": key_meta["prefix"],
        "sdk_version": getattr(opensmith, "__version__", "?"),
        "traces": {},
    }
    write_artifact("e2e-python-sdk-state.json", state)
    rec.info("SDK01", f"Python SDK import ok, version={state['sdk_version']}, project={pid}", f"key prefix={key_meta['prefix']}")

    trace1 = hexid(16)
    trace2 = hexid(16)
    th = f"qa-thread-{stamp.lower()}-{uuid.uuid4().hex[:6]}"
    state["thread_id"] = th
    state["traces"] = {"success": trace1, "failure": trace2}

    client = opensmith.OpenSmith(
        base_url=WEB_URL,
        api_key=full_key,
        flush_interval=0.2,
        batch_size=10,
        max_retries=4,
    )

    ids: dict = {"trace1": {}, "trace2": {}}

    # ------------------------------------------------------------------ trace 1: nested success
    with client.trace("qa.py.support_agent", trace_id=trace1, thread_id=th) as tr:
        with tr.run(
            "qa.py.agent",
            run_type="agent",
            inputs={
                "question": "What was Q3 revenue?",
                "customer": {"email": "buyer@example.test", "password": "super-secret-password-123"},
            },
            tags=["qa-e2e", "python-sdk", "success"],
            metadata={"suite": "qa-python-sdk", "api_key": "sk-live-metadata-secret", "attempt": 1},
        ) as root:
            ids["trace1"]["root"] = root.id
            root.add_event("plan.created", {"step": 1, "note": "decompose question"})
            time.sleep(0.15)
            with client.run(
                "qa.py.llm.plan",
                run_type="llm",
                inputs={"messages": [{"role": "user", "content": "Plan how to answer"}]},
                model="gpt-4o-mini",
                provider="openai",
                tags=["qa-e2e", "llm"],
            ) as llm1:
                ids["trace1"]["llm1"] = llm1.id
                time.sleep(0.2)
                llm1.set_outputs({"text": "Search finance docs, then summarize."})
                llm1.set_token_usage(input_tokens=1200, output_tokens=300, cached_tokens=200)
                llm1.add_event("llm.response", {"finish_reason": "stop", "latency_ms": 200})
            with client.run(
                "qa.py.tool.search",
                run_type="tool",
                inputs={"query": "Q3 revenue", "top_k": 3},
                outputs={"hits": 3, "sources": ["10-Q"]},
                metadata={"tool": "search", "authorization": "Bearer tool-token-secret"},
                tags=["qa-e2e", "tool"],
            ) as tool:
                ids["trace1"]["tool"] = tool.id
                time.sleep(0.1)
                tool.add_event("tool.result", {"hits": 3})
            with client.run(
                "qa.py.llm.synthesize",
                run_type="llm",
                inputs={"prompt": "Summarize the Q3 revenue findings"},
                model="gpt-4o",
                provider="openai",
            ) as llm2:
                ids["trace1"]["llm2"] = llm2.id
                time.sleep(0.15)
                llm2.set_outputs({"text": "Q3 revenue was $12.4M, up 18% YoY."})
                llm2.set_token_usage(input_tokens=900, output_tokens=200, reasoning_tokens=50)
            root.set_outputs({"answer": "Q3 revenue was $12.4M, up 18% YoY."})
            root.set_metadata({"qa": "e2e"})

    # ------------------------------------------------------------------ trace 2: failure in same thread
    with client.trace("qa.py.support_retry", trace_id=trace2, thread_id=th) as tr2:
        with tr2.run(
            "qa.py.agent.retry",
            run_type="agent",
            inputs={"question": "Please retry the revenue lookup"},
            tags=["qa-e2e", "failure"],
        ) as root2:
            ids["trace2"]["root"] = root2.id
            with client.run(
                "qa.py.llm.retry",
                run_type="llm",
                inputs={"prompt": "Retry query"},
                model="gpt-4o-mini",
                provider="openai",
            ) as llm3:
                ids["trace2"]["llm"] = llm3.id
                time.sleep(0.1)
                llm3.set_token_usage(input_tokens=500, output_tokens=40)
                root2.add_event("retry.scheduled", {"attempt": 2}, time=iso())
            root2.end(
                status="failed",
                error={"message": "Upstream timeout after 30s", "type": "TimeoutError", "code": "upstream_timeout"},
            )

    state["run_ids"] = ids
    write_artifact("e2e-python-sdk-state.json", state)

    # feedback through the SDK (programmatic source, real POST /feedback)
    fb1 = None
    fb2 = None

    class _Tmp:
        pass

    # Run objects are out of scope now; use client.feedback with the recorded run IDs.
    with rec.case("SDK02", "Python SDK trace/run contexts flush nested runs + feedback to the real API") as ev:
        fb1 = client.feedback(
            ids["trace1"]["llm1"], key="quality", score=1,
            comment="Grounded and accurate; cites the 10-Q.", source="programmatic",
            created_by_label="qa-python-sdk", idempotency_key=f"qa-e2e-{stamp}-fb1",
        )
        fb2 = client.feedback(
            ids["trace2"]["llm"], key="quality", score=-1,
            comment="Failed with an upstream timeout; no answer returned.", source="programmatic",
            created_by_label="qa-python-sdk", idempotency_key=f"qa-e2e-{stamp}-fb2",
        )
        client.flush()
        metrics = client.metrics
        err = client.last_error
        ev.append(f"metrics={metrics} last_error={err!r}")
        fb1_rec = (fb1 or {}).get("feedback") or {}
        fb2_rec = (fb2 or {}).get("feedback") or {}
        ev.append(f"fb1_id={fb1_rec.get('id')} fb2_id={fb2_rec.get('id')} deduplicated={[(fb1 or {}).get('deduplicated'), (fb2 or {}).get('deduplicated')]}")
        assert fb1_rec.get("id"), f"feedback 1 not created: {fb1}"
        assert fb2_rec.get("id"), f"feedback 2 not created: {fb2}"
        assert err is None, f"SDK last_error={err!r}"
        assert metrics.get("dropped_events", 0) == 0, f"dropped events: {metrics}"
        state["feedback_ids"] = {"positive": fb1_rec["id"], "negative": fb2_rec["id"]}
        write_artifact("e2e-python-sdk-state.json", state)

    client.shutdown()
    rec.info("SDK03", "Python SDK shutdown() completed", f"closed={client.closed}")

    # ------------------------------------------------------------------ verify via API
    with rec.case("V01", "Trace 1 persisted with all 4 runs and nested parent links (root->3 children)") as ev:
        d = ctx.wait_trace_settled(pid, trace1, runs_expected=4, timeout=120)
        runs = {r["id"]: r for r in d["runs"]}
        ev.append(f"trace status={d['trace'].get('status')} runs={len(runs)}")
        assert set(runs) == {ids["trace1"]["root"], ids["trace1"]["llm1"], ids["trace1"]["tool"], ids["trace1"]["llm2"]}, f"run ids mismatch: {list(runs)}"
        root = runs[ids["trace1"]["root"]]
        assert root["parent_run_id"] is None, f"root parent={root['parent_run_id']}"
        for k in ("llm1", "tool", "llm2"):
            child = runs[ids["trace1"][k]]
            assert child["parent_run_id"] == root["id"], f"{k} parent={child['parent_run_id']} != root {root['id']}"
        assert root["run_type"] == "agent" and root["status"] == "succeeded", f"root type/status={root['run_type']}/{root['status']}"
        assert root["source"] == "sdk", f"root source={root['source']}"
        assert d["trace"]["status"] == "succeeded", f"trace1 status={d['trace']['status']}"
        assert d["trace"]["run_count"] == 4, f"run_count={d['trace']['run_count']}"
        assert d["trace"]["root_run_id"] == root["id"], f"root_run_id={d['trace'].get('root_run_id')}"

    with rec.case("V02", "Run inputs/outputs/events/metadata persisted (redaction applied to secrets)") as ev:
        d = ctx.trace(pid, trace1)
        runs = {r["id"]: r for r in d["runs"]}
        root = runs[ids["trace1"]["root"]]
        assert "Q3 revenue" in json.dumps(root["inputs"]), f"inputs missing: {root['inputs']}"
        assert root["inputs"]["customer"]["password"] == "[REDACTED]", f"password not redacted: {root['inputs']}"
        assert root["metadata"].get("api_key") == "[REDACTED]", f"metadata api_key not redacted: {root['metadata']}"
        assert root["metadata"].get("qa") == "e2e", f"metadata qa missing: {root['metadata']}"
        assert "Q3 revenue was $12.4M" in json.dumps(root["outputs"]), f"outputs missing: {root['outputs']}"
        assert any(e.get("name") == "plan.created" for e in root["events"]), f"root events: {root['events']}"
        tool = runs[ids["trace1"]["tool"]]
        assert tool["metadata"].get("authorization") == "[REDACTED]", f"tool authorization not redacted: {tool['metadata']}"
        llm1 = runs[ids["trace1"]["llm1"]]
        assert llm1["events"] and llm1["events"][0]["name"] == "llm.response", f"llm events: {llm1['events']}"
        ev.append(f"root events={[e['name'] for e in root['events']]}; password=&api_key=REDACTED")

    with rec.case("V03", "Token usage, model/provider and cost estimate computed from real reported usage") as ev:
        d = ctx.trace(pid, trace1)
        runs = {r["id"]: r for r in d["runs"]}
        llm1 = runs[ids["trace1"]["llm1"]]
        tu = llm1["token_usage"]
        ev.append(f"llm1 usage={tu} model={llm1['model']} provider={llm1['provider']}")
        assert tu["input_tokens"] == 1200 and tu["output_tokens"] == 300 and tu["total_tokens"] == 1500, f"tokens={tu}"
        assert tu["cached_tokens"] == 200, f"cached={tu}"
        assert llm1["model"] == "gpt-4o-mini" and llm1["provider"] == "openai"
        ce = llm1["cost_estimate"]
        ev.append(f"llm1 cost: status={ce.get('status')} estimated={ce.get('estimated_cost')} version={ce.get('price_version')} pricing={ce.get('pricing')}")
        assert ce.get("status") == "estimated", f"cost status={ce.get('status')} reason={ce.get('reason')}"
        assert ce.get("estimated_cost") and ce["estimated_cost"] > 0
        pr = ce["pricing"]
        bill = ce["billable"]
        expected = (
            bill["uncached_input_tokens"] * pr["input_price_per_million"]
            + bill["cached_input_tokens"] * pr["cached_input_price_per_million"]
            + bill["output_tokens"] * pr["output_price_per_million"]
        ) / 1_000_000
        assert abs(expected - ce["estimated_cost"]) < 1e-9, f"cost {ce['estimated_cost']} != recomputed {expected} from {bill} × {pr}"
        assert ce.get("price_version") and ce.get("currency") == "USD" and ce.get("price_source"), f"cost metadata incomplete: {ce}"
        llm2 = runs[ids["trace1"]["llm2"]]
        assert llm2["model"] == "gpt-4o" and llm2["token_usage"]["total_tokens"] == 1100, f"llm2={llm2['token_usage']}"
        assert llm2["cost_estimate"]["estimated_cost"] > llm1["cost_estimate"]["estimated_cost"]
        # trace aggregate tokens/cost
        tr = d["trace"]
        total_tokens = sum(r["token_usage"]["total_tokens"] for r in d["runs"])
        ev.append(f"trace aggregate tokens={tr.get('token_usage')} cost={tr.get('cost_estimate', {}).get('estimated_cost')} sum_runs_tokens={total_tokens}")
        agg = tr.get("token_usage") or {}
        assert agg.get("total_tokens") == total_tokens, f"trace aggregate {agg.get('total_tokens')} != sum {total_tokens}"
        agg_cost = (tr.get("cost_estimate") or {}).get("estimated_cost")
        sum_cost = sum((r["cost_estimate"] or {}).get("estimated_cost") or 0 for r in d["runs"])
        assert abs((agg_cost or 0) - sum_cost) < 1e-6, f"trace cost {agg_cost} != {sum_cost}"

    with rec.case("V04", "Failure trace: error object, failed trace status, child succeeded; feedback on both runs returned") as ev:
        d = ctx.wait_trace_settled(pid, trace2, runs_expected=2, timeout=120)
        runs = {r["id"]: r for r in d["runs"]}
        root2 = runs[ids["trace2"]["root"]]
        ev.append(f"root status={root2['status']} error={root2['error']} trace status={d['trace']['status']}")
        assert root2["status"] == "failed", f"root status={root2['status']}"
        assert root2["error"] and root2["error"].get("message") == "Upstream timeout after 30s", f"error={root2['error']}"
        assert root2["error"].get("type") == "TimeoutError" and root2["error"].get("code") == "upstream_timeout", f"error={root2['error']}"
        assert d["trace"]["status"] == "failed", f"trace status={d['trace']['status']}"
        runs1 = ctx.trace(pid, trace1)
        fb = runs1.get("feedback") or []
        ev.append(f"trace1 feedback count={len(fb)} keys={[(f.get('run_id'), f.get('score'), f.get('comment')) for f in fb]}")
        assert any(f["run_id"] == ids["trace1"]["llm1"] and f["score"] == 1 and "Grounded" in (f.get("comment") or "") for f in fb), f"positive feedback missing: {fb}"
        fb2 = d.get("feedback") or []
        assert any(f["run_id"] == ids["trace2"]["llm"] and f["score"] == -1 for f in fb2), f"negative feedback missing: {fb2}"
        assert all(f.get("source") == "programmatic" for f in fb + fb2), f"feedback sources: {[f.get('source') for f in fb + fb2]}"
        # run detail endpoint returns feedback too
        rd = ctx.run(pid, ids["trace1"]["llm1"])
        run_obj = rd.get("run", rd)
        assert any(f["id"] == state["feedback_ids"]["positive"] for f in (rd.get("feedback") or [])), f"run detail feedback missing: {rd.get('feedback')}"

    with rec.case("V05", "Thread groups both traces: thread detail has 2 traces, 6 runs, ordered; thread list shows it") as ev:
        td = ctx.api.get(f"/threads/{th}", params={"project_id": pid})
        thread_obj = td.get("thread", td)
        traces = td.get("traces") or []
        runs_t = td.get("runs") or []
        ev.append(f"thread trace_count={thread_obj.get('trace_count')} run_count={thread_obj.get('run_count')} traces={[t['id'] for t in traces]}")
        assert {t["id"] for t in traces} == {trace1, trace2}, f"thread traces={[t['id'] for t in traces]}"
        assert len(runs_t) == 6, f"thread runs={len(runs_t)}"
        tlist = ctx.api.get("/threads", params={"project_id": pid, "search": th})
        items = tlist.get("items", [])
        hit = next((x for x in items if x.get("id") == th), None)
        assert hit is not None, f"thread missing from /threads search: {items}"
        assert hit.get("trace_count") == 2 and hit.get("run_count") == 6, f"thread list counts={hit.get('trace_count')}/{hit.get('run_count')}"
        assert hit.get("last_activity_at"), f"last_activity_at missing: {hit}"
        assert [x["id"] for x in items if x["id"] == th] == [th]

    with rec.case("V06", "Trace listing/search/filters see the real SDK traces (search by id, status, model, run_type, thread)") as ev:
        by_id = ctx.traces(pid, search=trace1)
        assert by_id["total"] == 1 and by_id["items"][0]["id"] == trace1, f"search trace1 total={by_id['total']}"
        failed = ctx.traces(pid, status="failed", search=stamp)
        assert any(x["id"] == trace2 for x in failed["items"]), f"failed filter missing trace2: {[x['id'] for x in failed['items']]}"
        by_model = ctx.traces(pid, model="gpt-4o", search=stamp)
        assert any(x["id"] == trace1 for x in by_model["items"]), f"model filter missing trace1"
        by_type = ctx.traces(pid, run_type="tool", search=stamp)
        assert any(x["id"] == trace1 for x in by_type["items"]), "run_type=tool filter missing trace1"
        by_thread = ctx.traces(pid, thread_id=th)
        assert {x["id"] for x in by_thread["items"]} == {trace1, trace2}, f"thread filter items={[x['id'] for x in by_thread['items']]}"
        ev.append(f"search={by_id['total']} failed={failed['total']} gpt-4o={by_model['total']} tool={by_type['total']} thread={by_thread['total']}")
        rec.extra["filters"] = {"search": by_id["total"], "failed": failed["total"], "gpt-4o": by_model["total"], "tool": by_type["total"], "thread": by_thread["total"]}

    rec.extra["state"] = {k: v for k, v in state.items()}
    rec.save()
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        rc = 2
    sys.exit(rc)
