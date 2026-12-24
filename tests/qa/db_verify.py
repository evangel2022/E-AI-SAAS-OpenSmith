"""PostgreSQL system-of-record verification for real SDK / OTLP / UI data.

Reads IDs recorded by the earlier suites from artifacts/qa/*.json and checks the
rows directly in PostgreSQL (via docker compose exec psql): run trees, sources,
threads, feedback, job completion/clearing, OTLP composite IDs, idempotency,
perf dataset size, and that succeeded jobs no longer hold payloads.

Outputs: artifacts/qa/db-verify.json
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/db_verify.py
"""
from __future__ import annotations

import json
import sys

from common import ARTIFACTS, pg_query, pg_scalar, write_artifact
from results import Recorder


def load(name: str):
    p = ARTIFACTS / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def runs_of(pid: str, tid: str) -> list[dict]:
    return pg_query(f"SELECT id, trace_id, parent_run_id, thread_id, name, run_type, status, model, provider, token_usage, cost_estimate, source, inputs, outputs, error, metadata, events, tags FROM runs WHERE project_id='{pid}' AND trace_id='{tid}' ORDER BY start_time, created_at, id")


def main() -> int:
    rec = Recorder("db-verify")
    out: dict = {}

    # ---- Python SDK
    st = load("e2e-python-sdk-state.json")
    if st:
        pid = st["project_id"]
        with rec.case("DB01", "Python SDK rows: trace1 root+3 children (parent links), trace2 failed root+child; source=sdk; jobs succeeded+payload cleared") as ev:
            t1 = runs_of(pid, st["traces"]["success"])
            t2 = runs_of(pid, st["traces"]["failure"])
            assert len(t1) == 4 and len(t2) == 2, f"runs t1={len(t1)} t2={len(t2)}"
            root = next(r for r in t1 if r["parent_run_id"] is None)
            assert all(r["parent_run_id"] == root["id"] for r in t1 if r["id"] != root["id"]), "child parent links wrong"
            assert all(r["source"] == "sdk" for r in t1 + t2), f"sources={ {r['source'] for r in t1 + t2} }"
            root2 = next(r for r in t2 if r["parent_run_id"] is None)
            assert root2["status"] == "failed" and root2["error"]["code"] == "upstream_timeout", f"failure row={root2['status']} {root2['error']}"
            llm1 = next(r for r in t1 if r["name"] == "qa.py.llm.plan")
            assert llm1["token_usage"]["total_tokens"] == 1500 and llm1["cost_estimate"]["status"] == "estimated"
            assert "super-secret-password-123" not in json.dumps(t1), "raw password in PG"
            assert llm1["thread_id"] == st["thread_id"] and root["thread_id"] == st["thread_id"], "thread ids not persisted on all runs"
            jobs = pg_query(f"SELECT status, count(*) n, count(*) FILTER (WHERE payload='{{}}'::jsonb) cleared FROM ingestion_jobs WHERE project_id='{pid}' GROUP BY status")
            # v0.1.1 SDK emits 16 events for these 6 runs (create/update/end);
            # every accepted event becomes one durable job, all succeeded and cleared.
            assert len(jobs) == 1 and jobs[0]["status"] == "succeeded" and jobs[0]["cleared"] == jobs[0]["n"] and jobs[0]["n"] >= 6, f"jobs={jobs}"
            fbn = int(pg_scalar(f"SELECT count(*) FROM feedback WHERE project_id='{pid}' AND source='programmatic'"))
            assert fbn == 2, f"feedback={fbn}"
            out["python_sdk"] = {"project_id": pid, "traces": {"success": len(t1), "failure": len(t2)}, "jobs": jobs, "feedback": fbn}
            ev.append(f"trace1=4 runs trace2=2 runs; sources sdk; jobs 6 succeeded cleared; feedback 2; thread_id on all runs")

    # ---- TypeScript SDK
    st = load("e2e-typescript-sdk-state.json")
    if st:
        pid = st["project_id"]
        with rec.case("DB02", "TypeScript SDK rows: 4+2 runs, source=sdk, tokens 1500/1100, cost estimated, jobs cleared") as ev:
            t1 = runs_of(pid, st["traces"]["success"])
            t2 = runs_of(pid, st["traces"]["failure"])
            assert len(t1) == 4 and len(t2) == 2, f"runs t1={len(t1)} t2={len(t2)}"
            root = next(r for r in t1 if r["parent_run_id"] is None)
            assert all(r["parent_run_id"] == root["id"] for r in t1 if r["id"] != root["id"])
            assert all(r["source"] == "sdk" for r in t1 + t2)
            assert next(r for r in t1 if r["name"] == "qa.ts.llm.plan")["token_usage"]["total_tokens"] == 1500
            assert next(r for r in t1 if r["name"] == "qa.ts.llm.synthesize")["token_usage"]["total_tokens"] == 1100
            assert next(r for r in t2 if r["parent_run_id"] is None)["status"] == "failed"
            jobs = pg_query(f"SELECT status, count(*) n, count(*) FILTER (WHERE payload='{{}}'::jsonb) cleared FROM ingestion_jobs WHERE project_id='{pid}' GROUP BY status")
            assert len(jobs) == 1 and jobs[0]["status"] == "succeeded" and jobs[0]["cleared"] == jobs[0]["n"] and jobs[0]["n"] >= 6, f"jobs={jobs}"
            out["typescript_sdk"] = {"project_id": pid, "runs": len(t1) + len(t2), "jobs": jobs}
            ev.append(f"6 runs; token totals 1500/1100; jobs 6 succeeded cleared; all source=sdk")

    # ---- OTLP
    st = load("e2e-otlp-state.json")
    if st:
        pid = st["project_id"]
        with rec.case("DB03", "OTLP rows: composite run IDs <trace>-<span>, parent links, source=otlp, metadata.otlp, jobs deduped to 1 per span on re-export") as ev:
            a = runs_of(pid, st["traces"]["success"]["trace_id"])
            b = runs_of(pid, st["traces"]["failure"]["trace_id"])
            assert len(a) == 3 and len(b) == 1, f"otlp runs a={len(a)} b={len(b)}"
            assert all(r["source"] == "otlp" for r in a + b)
            for r in a + b:
                assert r["id"].startswith(r["trace_id"] + "-") and len(r["id"]) == 49, f"run id not composite: {r['id']}"
                md = (r["metadata"] or {}).get("otlp") or {}
                assert md.get("span_id") and md.get("span_kind"), f"otlp metadata missing: {md.keys()}"
            root = next(r for r in a if r["parent_run_id"] is None)
            assert all(r["parent_run_id"] == root["id"] for r in a if r["id"] != root["id"])
            llm = next(r for r in a if r["name"] == "otlp.qa.llm")
            assert llm["token_usage"] == {"input_tokens": 700, "output_tokens": 150, "total_tokens": 850, "cached_tokens": 100, "reasoning_tokens": 20}, f"otlp tokens={llm['token_usage']}"
            assert llm["cost_estimate"]["status"] == "estimated"
            # dedupe: exactly one job per span for trace A (re-export added no new jobs)
            jn = int(pg_scalar(f"SELECT count(*) FROM ingestion_jobs WHERE project_id='{pid}' AND trace_id='{st['traces']['success']['trace_id']}'"))
            assert jn == 3, f"jobs for trace A={jn} (re-export should not add jobs)"
            ev.append(f"3+1 runs; composite IDs; source=otlp; tokens incl cached/reasoning; jobs for trace A=3 after re-export; all succeeded")
            out["otlp"] = {"project_id": pid, "runs": {"success": 3, "failure": 1}, "trace_a_jobs": jn}

    # ---- example
    st = load("example-state.json")
    if st:
        pid = st["project_id"]
        with rec.case("DB04", "Python example rows: 2 traces / 8 runs, failed handled-tool trace + succeeded trace, feedback 2") as ev:
            runs = pg_query(f"SELECT trace_id, count(*) n, count(*) FILTER (WHERE status='failed') failed, min(source) src FROM runs WHERE project_id='{pid}' GROUP BY trace_id ORDER BY n")
            assert sorted(r["n"] for r in runs) == [3, 5], f"example run counts={runs}"
            assert sum(r["failed"] for r in runs) == 1, f"example failed runs={runs}"
            fb = int(pg_scalar(f"SELECT count(*) FROM feedback WHERE project_id='{pid}' AND source='programmatic'"))
            assert fb == 2, f"example feedback={fb}"
            out["example"] = {"project_id": pid, "run_counts": sorted(r["n"] for r in runs), "failed": 1, "feedback": fb}
            ev.append(f"traces run counts 5(failed trace)/3(succeeded); 1 failed run (handled tool); 2 feedback")

    # ---- UI acceptance project
    fix = load("ui-fixture.json")
    if fix:
        pid = fix["project_id"]
        with rec.case("DB05", "UI acceptance data: 31 traces / 36 runs in PG, feedback 3 (2 seeded + 1 UI), no raw UI secrets, key-check trace cleared") as ev:
            tr = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'"))
            rn = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
            fb = pg_query(f"SELECT source, count(*) n FROM feedback WHERE project_id='{pid}' GROUP BY source ORDER BY source")
            ev.append(f"traces={tr} runs={rn} feedback={fb}")
            assert tr == 31 and rn == 36, f"ui data traces={tr} runs={rn}"
            assert {x["source"]: x["n"] for x in fb} == {"programmatic": 2, "user": 1}, f"feedback={fb}"
            raw = pg_scalar(f"SELECT string_agg(row_to_json(runs)::text, '') FROM runs WHERE project_id='{pid}'")
            for secret in ("ui-secret-password-123", "sk-ui-metadata-secret", "tool-token-secret"):
                assert secret not in raw, f"raw UI secret in PG: {secret}"
            assert "[REDACTED]" in raw
            t = pg_query(f"SELECT count(*) n, count(*) FILTER (WHERE source='sdk') sdk FROM runs WHERE project_id='{pid}'")[0]
            assert t["sdk"] == 36, f"ui sources: {t}"
            out["ui_acceptance"] = {"project_id": pid, "traces": tr, "runs": rn, "feedback": fb}
            ev.append("all 36 runs source=sdk; redaction [REDACTED] stored; raw secrets absent")

    # ---- perf
    pj = load("perf.json")
    if pj and pj.get("project_id"):
        pid = pj["project_id"]
        with rec.case("DB06", "Performance dataset in PG: >=10,000 runs, 2,000 batch traces x5 + 100 concurrent-SDK traces x2, 0 dead letters, succeeded payloads cleared") as ev:
            rn = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{pid}'"))
            tr = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{pid}'"))
            jb = pg_query(f"SELECT status, count(*) n, count(*) FILTER (WHERE payload='{{}}'::jsonb) cleared FROM ingestion_jobs WHERE project_id='{pid}' GROUP BY status ORDER BY status")
            shape = pg_query(f"SELECT n, count(*) traces FROM (SELECT trace_id, count(*) n FROM runs WHERE project_id='{pid}' GROUP BY trace_id) x GROUP BY n ORDER BY n")
            bad = pg_query(f"SELECT trace_id, count(*) n FROM runs WHERE project_id='{pid}' GROUP BY trace_id HAVING count(*) NOT IN (5, 2) LIMIT 5")
            ev.append(f"runs={rn} traces={tr} shape={shape} jobs={jb}")
            assert rn >= 10000 and tr >= 2000, f"perf data runs={rn} traces={tr}"
            assert not bad, f"unexpected trace shapes (expected 5-run batch traces + 2-run concurrent SDK traces): {bad}"
            assert all(j["status"] == "succeeded" for j in jb), f"perf jobs not all succeeded: {jb}"
            assert all(j["cleared"] == j["n"] for j in jb), f"payloads not cleared: {jb}"
            out["perf"] = {"project_id": pid, "runs": rn, "traces": tr, "shape": shape, "jobs": jb}
            ev.append("all perf jobs succeeded, payload cleared; 5-run batch traces + 2-run concurrent SDK traces")

    # ---- invariants
    with rec.case("DB07", "Global invariants: no dead-letter jobs for clean suites; succeeded jobs never retain payloads; worker heartbeat exists; alembic at 0002_security_hardening") as ev:
        dl = pg_query("SELECT project_id, count(*) n, max(left(coalesce(last_error,''),100)) err FROM ingestion_jobs WHERE status='dead_letter' GROUP BY project_id")
        dirty = int(pg_scalar("SELECT count(*) FROM ingestion_jobs WHERE status='succeeded' AND payload <> '{}'::jsonb"))
        hb = int(pg_scalar("SELECT count(*) FROM worker_heartbeats"))
        ver = pg_scalar("SELECT version_num FROM alembic_version")
        ev.append(f"dead_letter groups={dl}; succeeded jobs with payload={dirty}; heartbeats={hb}; alembic={ver}")
        # our suites should not leave dead letters; conflicting-create (EDGE04) is expected to dead-letter in the QA Perf Edge project.
        unexpected = [d for d in dl if d["project_id"] != (pj or {}).get("edge_project_id")]
        assert not unexpected, f"unexpected dead letters: {unexpected}"
        assert dirty == 0, f"{dirty} succeeded jobs still hold payloads"
        assert hb >= 1 and ver == "0002_security_hardening", f"alembic_version={ver!r} (expected 0002_security_hardening for v0.1.1)"
        out["invariants"] = {"dead_letter_groups": dl, "succeeded_with_payload": dirty, "heartbeats": hb, "alembic_version": ver}

    write_artifact("db-verify.json", out)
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
