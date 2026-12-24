"""OpenSmith v0.1.1 — deployment/ops verification on the real Compose stack.

Steps (coordinate windows with the lead; no volume reset, no data wipe of
acceptance evidence):
  OPS1  Restart persistence: restart api/worker/web (PostgreSQL untouched),
        wait ready, verify historical rows + specific traces/threads survive.
  OPS2  Backup -> mutate -> restore: create dedicated "QA Restore" project with
        real ingestion, backup with scripts/backup.ps1, delete its data + rename
        admin (mutation), restore with scripts/restore.ps1 -Force, verify data,
        admin name and totals are back; verify restored API key still ingests.
  OPS3  Retention: dedicated project retention_days=1 with one 3-day-old trace +
        one fresh trace; run worker maintenance once (`python -m app.worker --once`)
        and verify old trace/thread removed, fresh trace kept.
  OPS4  Export/deletion were covered by Playwright T08 (UI) + security EXP01.

Outputs: artifacts/qa/ops.json, artifacts/qa/ops-*.json, artifacts/qa/backups/*
Usage: tests/qa/.venv/Scripts/python.exe tests/qa/ops.py [--phase restart|backup|retention|all]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import (
    ARTIFACTS, ROOT, WEB_URL, Ctx, Http, admin_creds, admin_login, compose, hexid, iso, pg_query, pg_scalar,
    run_id, utcnow, wait_for, write_artifact,
)
from results import Recorder

BACKUPS = ARTIFACTS / "backups"


def run_script(script: str, *args: str, timeout: float = 300.0) -> tuple[int, str, str]:
    p = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts" / script), *args],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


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


def wait_web(timeout: float = 90.0) -> int:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = Http(base=WEB_URL, timeout=5).raw("GET", "/")
            last = r.status
            if r.status == 200 and "text/html" in (r.header("content-type") or ""):
                return r.status
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(1.5)
    raise TimeoutError(f"web not healthy within {timeout}s; last={last}")


def table_counts() -> dict:
    tables = ["projects", "api_keys", "traces", "runs", "threads", "feedback", "ingestion_jobs", "ingestion_batches", "users", "memberships", "organizations"]
    return {t: int(pg_scalar(f"SELECT count(*) FROM {t}")) for t in tables}


def known_checks(ctx: Ctx) -> list[dict]:
    """Traces that must survive a restart/restore (real IDs recorded by earlier suites)."""
    out: list[dict] = []
    files = ["e2e-python-sdk-state.json", "e2e-typescript-sdk-state.json", "e2e-otlp-state.json", "example-state.json", "ui-fixture.json"]
    for fn in files:
        p = ARTIFACTS / fn
        if not p.exists():
            continue
        st = json.loads(p.read_text(encoding="utf-8"))
        if fn == "ui-fixture.json":
            out.append({"suite": "ui", "project_id": st["project_id"], "traces": {k: v["trace_id"] for k, v in st["traces"].items()}, "min_expected": 31})
        elif fn == "example-state.json":
            out.append({"suite": "example", "project_id": st["project_id"], "traces": {f"turn{i}": t for i, t in enumerate(st.get("trace_ids", []))}, "min_expected": 2})
        else:
            # State files differ slightly: Python/TS SDK store trace-id strings,
            # OTLP stores {"trace_id": ...} objects.  Accept both shapes.
            traces = {}
            for k, v in (st.get("traces") or {}).items():
                traces[k] = v.get("trace_id") if isinstance(v, dict) else v
            out.append({"suite": st.get("suite") or fn, "project_id": st["project_id"], "traces": traces, "min_expected": 2})
    return out


def verify_known(ctx: Ctx, checks: list[dict]) -> dict:
    res = {}
    for c in checks:
        pid = c["project_id"]
        got = {}
        for label, tid in c["traces"].items():
            try:
                d = ctx.trace(pid, tid)
                got[label] = {"found": True, "runs": len(d["runs"]), "status": d["trace"]["status"]}
            except Exception as e:  # noqa: BLE001
                got[label] = {"found": False, "error": str(e)[:120]}
        try:
            total = ctx.traces(pid, page_size=1).get("total")
        except Exception as e:  # noqa: BLE001
            total = f"error: {str(e)[:80]}"
        res[c["suite"]] = {"project_id": pid, "traces": got, "total_traces": total}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="all", choices=["all", "restart", "backup", "retention"])
    args = ap.parse_args()
    rec = Recorder("ops")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ctx = Ctx()
    admin_email, admin_pw = admin_creds()
    checks = known_checks(ctx)
    rec.extra["stamp"] = stamp
    rec.extra["windows"] = {"started_at": iso()}

    # ------------------------------------------------------------------ OPS1 restart persistence
    if args.phase in ("all", "restart"):
        pre = {"counts": table_counts(), "known": verify_known(ctx, checks)}
        write_artifact("ops-prestart.json", pre)
        with rec.case("OPS01", "Restart api/worker/web (PostgreSQL untouched): /ready and Web return; row counts and specific historical traces survive") as ev:
            t0 = time.perf_counter()
            rc, out, err = compose("restart", "api", "worker", "web", timeout=120)
            assert rc == 0, f"restart failed: {out[-300:]} {err[-300:]}"
            ready = wait_ready(timeout=180)
            web_status = wait_web(timeout=90)
            restart_s = time.perf_counter() - t0
            post_counts = table_counts()
            post_known = verify_known(ctx, checks)
            ev.append(f"restart+ready+web={restart_s:.2f}s ready={ready.get('status')} web={web_status}")
            ev.append(f"counts before={pre['counts']} after={post_counts}")
            assert post_counts == pre["counts"], f"row counts changed across restart: { {k: (pre['counts'][k], post_counts[k]) for k in pre['counts'] if pre['counts'][k] != post_counts[k]} }"
            for suite, v in post_known.items():
                for label, t in v["traces"].items():
                    assert t.get("found"), f"{suite}/{label} trace missing after restart: {t}"
                if suite == "ui":
                    # 31 seeded traces + traces created by later browser tests (e.g. T06 key checks)
                    assert isinstance(v["total_traces"], int) and v["total_traces"] >= 31, f"acceptance project traces after restart={v['total_traces']}"
            # login + fetch a trace after restart
            fresh = admin_login()
            assert fresh.get("/auth/me")["user"]["email"] == admin_email
            ev.append(f"known trace suites verified: { {k: v['total_traces'] for k, v in post_known.items()} }; re-login OK")
            rec.extra["restart"] = {"duration_s": round(restart_s, 2), "ready": ready.get("status"), "web": web_status, "counts": post_counts, "known": post_known}
            write_artifact("ops-restart.json", {"pre": pre, "post": {"counts": post_counts, "known": post_known}, "duration_s": round(restart_s, 2), "ready": ready})

        # persistence check for the 10k perf dataset (if perf ran)
        pj = ARTIFACTS / "perf.json"
        if pj.exists():
            with rec.case("OPS02", "10,000-run performance dataset survives restart (PostgreSQL volume persisted)") as ev:
                perf = json.loads(pj.read_text(encoding="utf-8"))
                ppid = perf.get("project_id")
                if not ppid:
                    ev.append("perf.json has no project_id — skipped")
                else:
                    n = int(pg_scalar(f"SELECT count(*) FROM runs WHERE project_id='{ppid}'"))
                    tr = int(pg_scalar(f"SELECT count(*) FROM traces WHERE project_id='{ppid}'"))
                    ev.append(f"perf project={ppid} runs={n} traces={tr}")
                    expected_runs = perf.get("requested_runs", 10000) + (200 if "concurrent_sdk" in perf else 0)
                    if perf.get("concurrent_sdk", {}).get("persisted"):
                        expected_runs = perf["concurrent_sdk"]["expected_final_runs"]
                    assert n >= 10000, f"perf runs after restart={n}"
                    rec.extra.setdefault("restart", {})["perf_runs"] = n

    # ------------------------------------------------------------------ OPS2 backup -> mutate -> restore
    if args.phase in ("all", "backup"):
        BACKUPS.mkdir(parents=True, exist_ok=True)
        rp = ctx.ensure_project(f"QA Restore {stamp}", "Dedicated project for backup -> mutate -> restore drill")
        rpid, rslug = rp["id"], rp["slug"]
        _, rkey = ctx.create_key(rpid, f"qa-restore-{stamp}")
        rkh = Http(bearer=rkey)
        rt1, rt2 = hexid(16), hexid(16)
        rr1, rr2, rr3 = run_id(), run_id(), run_id()
        th = f"qa-restore-thread-{stamp.lower()}"
        now = utcnow()
        evs = [
            {"op": "create", "event_id": f"restore-{stamp}-root", "run": {"id": rr1, "trace_id": rt1, "thread_id": th, "name": "restore.root", "run_type": "agent", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "inputs": {"drill": "backup-restore"}, "outputs": {"ok": True}, "metadata": {"marker": f"qa-restore-{stamp}"}, "tags": ["qa-restore", stamp]}},
            {"op": "create", "event_id": f"restore-{stamp}-child", "run": {"id": rr2, "trace_id": rt1, "parent_run_id": rr1, "thread_id": th, "name": "restore.llm", "run_type": "llm", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "model": "gpt-4o-mini", "provider": "openai", "token_usage": {"input_tokens": 50, "output_tokens": 10}}},
            {"op": "create", "event_id": f"restore-{stamp}-second", "run": {"id": rr3, "trace_id": rt2, "name": "restore.second", "run_type": "custom", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "outputs": {"second": True}}},
        ]
        rb = rkh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        assert rb.status == 202 and not rb.body.get("rejected"), f"restore seed batch: {rb.status} {rb.text[:160]}"
        wait_for(lambda: ctx.traces(rpid, search=rt1)["total"] == 1 and len(ctx.trace(rpid, rt1)["runs"]) == 2 and all(r["status"] == "succeeded" for r in ctx.trace(rpid, rt1)["runs"]), timeout=60, desc="restore seed trace1")
        wait_for(lambda: ctx.traces(rpid, search=rt2)["total"] == 1, timeout=60, desc="restore seed trace2")
        rfb = rkh.raw("POST", "/feedback", json_body={"project_id": rpid, "run_id": rr2, "key": "quality", "score": 1, "comment": "restore drill feedback", "idempotency_key": f"restore-{stamp}-fb"})
        assert rfb.status in (200, 201)
        fb_id = rfb.body["feedback"]["id"]
        rec.info("OPS10", "Created dedicated QA Restore project with real ingestion (2 traces/3 runs/1 feedback)", f"project={rpid} traces={rt1},{rt2} feedback={fb_id}")

        pre_backup = {"counts": table_counts(), "known": verify_known(ctx, checks), "restore": {"project_id": rpid, "traces": [rt1, rt2], "runs": [rr1, rr2, rr3], "feedback": fb_id}, "admin_name": ctx.api.get("/auth/me")["user"]["name"]}
        write_artifact("ops-prebackup.json", pre_backup)

        with rec.case("OPS11", "scripts/backup.ps1 creates a verified custom-format dump; dump contains no plaintext full API keys or admin password") as ev:
            rc, out, err = run_script("backup.ps1", "-OutDir", str(BACKUPS), timeout=300)
            (ARTIFACTS / "ops-backup.log").write_text("STDOUT:\n" + out + "\nSTDERR:\n" + err + f"\nexit={rc}\n", encoding="utf-8")
            ev.append("backup output: " + " | ".join(l.strip() for l in out.splitlines() if l.strip())[:400])
            assert rc == 0, f"backup.ps1 exit={rc}: {(out + err)[-400:]}"
            m = re.search(r"Backup created and verified:\s*(.+?)\s+\(([\d.]+) KiB\)", out)
            assert m, f"could not parse backup path from output: {out[-400:]}"
            bpath = Path(m.group(1).strip())
            if not bpath.is_absolute():
                bpath = ROOT / bpath
            assert bpath.exists() and bpath.stat().st_size > 0, f"backup file missing: {bpath}"
            raw = bpath.read_bytes()
            acc = json.loads((ARTIFACTS / "acceptance-project.json").read_text())
            assert acc["key_full"].encode() not in raw, "full acceptance API key found in backup dump"
            assert rkey.encode() not in raw, "full restore-project API key found in backup dump"
            assert admin_pw.encode() not in raw, "admin password found in backup dump"
            # Custom-format dumps are compressed, so raw scans are supplemental;
            # backup.ps1 verifies the archive with pg_restore --list and the
            # restore itself is the authoritative content check.  The dump
            # contains password hashes and trace payloads by design and must be
            # protected/encrypted like any database backup.
            ev.append(f"file={bpath} size={len(raw)} bytes ({len(raw)/1024:.1f} KiB); archive verified via pg_restore --list; raw scan found no full keys/admin password; contains password hashes + trace data by design (sensitive)")
            rec.extra["backup"] = {"path": str(bpath), "bytes": len(raw), "sha256": __import__("hashlib").sha256(raw).hexdigest()}

        with rec.case("OPS12", "Mutation after backup: delete QA Restore data via API + rename admin; both changes confirmed gone") as ev:
            dr = ctx.api.raw("DELETE", f"/projects/{rpid}/data", params={"confirm": rslug})
            assert dr.status == 200, f"mutation delete: {dr.status} {dr.text[:160]}"
            after_del = ctx.traces(rpid, page_size=10)["total"]
            mut_name = f"QA Restore Mutation {stamp}"
            pr = ctx.api.raw("PATCH", "/auth/me", json_body={"name": mut_name})
            assert pr.status == 200 and pr.body["user"]["name"] == mut_name
            assert ctx.api.get("/auth/me")["user"]["name"] == mut_name
            assert after_del == 0, f"delete did not remove traces: {after_del}"
            ev.append(f"deleted QA Restore traces -> {after_del}; admin name -> '{mut_name}'")
            rec.extra["mutation"] = {"traces_after_delete": after_del, "admin_name": mut_name}

        with rec.case("OPS13", "scripts/restore.ps1 -Force restores backup: QA Restore data + admin name + totals return; /ready ok; login works") as ev:
            t0 = time.perf_counter()
            rc, out, err = run_script("restore.ps1", "-File", str(rec.extra["backup"]["path"]), "-Force", timeout=420)
            (ARTIFACTS / "ops-restore.log").write_text("STDOUT:\n" + out + "\nSTDERR:\n" + err + f"\nexit={rc}\n", encoding="utf-8")
            ev.append("restore output: " + " | ".join(l.strip() for l in out.splitlines() if l.strip())[:500])
            assert rc == 0, f"restore.ps1 exit={rc}: {(out + err)[-500:]}"
            ready = wait_ready(timeout=180)
            web_status = wait_web(timeout=90)
            restore_s = time.perf_counter() - t0
            post_counts = table_counts()
            post_known = verify_known(ctx, checks)
            ctx2 = Ctx()
            me = ctx2.api.get("/auth/me")
            restored_fb = ctx2.trace(rpid, rt1).get("feedback") or []
            restored_t2 = ctx2.traces(rpid, search=rt2)["total"]
            ev.append(f"restore+ready+web={restore_s:.2f}s ready={ready.get('status')} web={web_status} admin_name='{me['user']['name']}' traces_restore={ctx2.traces(rpid, page_size=10)['total']}")
            assert me["user"]["name"] == pre_backup["admin_name"], f"admin name not restored: {me['user']['name']!r} != {pre_backup['admin_name']!r}"
            assert ctx2.traces(rpid, page_size=10)["total"] == 2, f"restore project traces={ctx2.traces(rpid, page_size=10)['total']}"
            assert len(ctx2.trace(rpid, rt1)["runs"]) == 2 and len(ctx2.trace(rpid, rt2)["runs"]) == 1, "restore project run counts wrong"
            assert any(f["id"] == fb_id for f in restored_fb), f"restore feedback missing: {[f.get('id') for f in restored_fb]}"
            assert post_counts == pre_backup["counts"], f"row counts after restore differ: { {k: (pre_backup['counts'][k], post_counts[k]) for k in post_counts if pre_backup['counts'][k] != post_counts[k]} }"
            for suite, v in post_known.items():
                for label, t in v["traces"].items():
                    assert t.get("found"), f"{suite}/{label} missing after restore: {t}"
            ev.append(f"counts match pre-backup snapshot exactly; restore project 2 traces/3 runs/1 feedback; all known e2e traces present; login OK")
            rec.extra["restore"] = {"duration_s": round(restore_s, 2), "ready": ready.get("status"), "web": web_status, "counts": post_counts, "admin_name": me["user"]["name"]}
            write_artifact("ops-restore-verify.json", {"pre": pre_backup, "post": {"counts": post_counts, "known": post_known, "restore_traces": 2, "restore_feedback": fb_id, "admin_name": me["user"]["name"]}, "duration_s": round(restore_s, 2)})

        with rec.case("OPS14", "Restored API key (hash restored) still authenticates a new ingestion; worker persists it") as ev:
            r = Http(bearer=rkey).raw("POST", "/runs", json_body={"id": run_id(), "trace_id": hexid(16), "name": "restore.after.restore", "run_type": "custom", "status": "succeeded", "start_time": iso(), "end_time": iso(), "outputs": {"post_restore": True}})
            ev.append(f"POST /runs with restored key -> {r.status}")
            assert r.status == 202, f"restored key failed: {r.status} {r.text[:160]}"
            wait_for(lambda: ctx2.traces(rpid, search="restore.after.restore")["total"] == 1, timeout=60, desc="post-restore ingested trace")
            ev.append("new run persisted; key hashes and worker queue restored")

    # ------------------------------------------------------------------ OPS3 retention
    if args.phase in ("all", "retention"):
        rp = ctx.ensure_project(f"QA Retention {stamp}", "Dedicated project for retention maintenance check")
        rpid = rp["id"]
        _, rkey = ctx.create_key(rpid, f"qa-retention-{stamp}")
        rkh = Http(bearer=rkey)
        assert ctx.api.raw("PATCH", f"/projects/{rpid}", json_body={"retention_days": 1}).status == 200
        now = utcnow()
        old_tid, new_tid = hexid(16), hexid(16)
        old_th = f"qa-retention-old-thread-{stamp.lower()}"
        evs = [
            {"op": "create", "event_id": f"ret-{stamp}-old", "run": {"id": run_id(), "trace_id": old_tid, "thread_id": old_th, "name": "retention.old", "run_type": "custom", "status": "succeeded", "start_time": iso(now - timedelta(days=3)), "end_time": iso(now - timedelta(days=3) + timedelta(milliseconds=100)), "tags": ["qa-retention"]}},
            {"op": "create", "event_id": f"ret-{stamp}-new", "run": {"id": run_id(), "trace_id": new_tid, "thread_id": f"qa-retention-new-thread-{stamp.lower()}", "name": "retention.fresh", "run_type": "custom", "status": "succeeded", "start_time": iso(now), "end_time": iso(now), "tags": ["qa-retention"]}},
        ]
        rb = rkh.raw("POST", "/runs/batch", json_body={"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": evs})
        assert rb.status == 202, f"retention seed: {rb.status} {rb.text[:160]}"
        wait_for(lambda: ctx.traces(rpid, page_size=10)["total"] == 2 and all(ctx.trace(rpid, t)["runs"][0]["status"] == "succeeded" for t in (old_tid, new_tid) if ctx.traces(rpid, search=t)["total"]), timeout=60, desc="retention seed traces")
        with rec.case("OPS21", "Retention (retention_days=1): worker maintenance removes 3-day-old trace + its now-empty thread, keeps fresh trace; other projects untouched") as ev:
            before_acc = ctx.traces(checks[-1]["project_id"], page_size=1)["total"] if checks else None
            rc, out, err = compose("exec", "-T", "worker", "python", "-m", "app.worker", "--once", timeout=120)
            (ARTIFACTS / "ops-retention-worker.log").write_text((out + "\n" + err)[-3000:], encoding="utf-8")
            ev.append(f"worker --once exit={rc}: {(out.strip().splitlines()[-1] if out.strip() else err.strip()[:160])}")
            assert rc == 0, f"worker --once failed: {(out + err)[-300:]}"
            try:
                wait_for(lambda: ctx.traces(rpid, search=new_tid)["total"] == 1 and ctx.traces(rpid, search=old_tid)["total"] == 0, timeout=30, interval=0.5, desc="retention applied")
            except TimeoutError:
                pass
            remaining = ctx.traces(rpid, page_size=10)
            old_left = ctx.traces(rpid, search=old_tid)["total"]
            fresh_left = ctx.traces(rpid, search=new_tid)["total"]
            old_thread = ctx.api.raw("GET", f"/threads/{old_th}", params={"project_id": rpid})
            runs_left = len(ctx.trace(rpid, new_tid)["runs"]) if fresh_left else 0
            ev.append(f"remaining traces={remaining['total']} old={old_left} fresh={fresh_left} runs_left={runs_left} old_thread_status={old_thread.status}")
            assert old_left == 0, "old trace not removed by retention"
            assert fresh_left == 1 and runs_left == 1, "fresh trace removed or runs wrong"
            assert remaining["total"] == 1, f"remaining traces={remaining['total']}"
            assert old_thread.status == 404, f"empty thread not removed: {old_thread.status}"
            proj = ctx.api.get(f"/projects/{rpid}")["project"]
            assert proj["retention_days"] == 1, "retention setting lost"
            if before_acc is not None:
                after_acc = ctx.traces(checks[-1]["project_id"], page_size=1)["total"]
                assert after_acc == before_acc, f"retention touched other project: {before_acc} -> {after_acc}"
                ev.append(f"acceptance project unchanged ({after_acc} traces)")
            rec.extra["retention"] = {"project_id": rpid, "old_removed": True, "fresh_kept": True, "old_thread_status": old_thread.status, "other_projects_untouched": True}

    rec.extra["finished_at"] = iso()
    rec.save()
    return 0 if not any(i["status"] in ("FAIL", "ERROR") for i in rec.items) else 1


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        rc = 3
    sys.exit(rc)
