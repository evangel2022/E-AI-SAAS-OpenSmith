"""Worker reliability: leases, reclaim, dead-letter, heartbeat, --check/--once, maintenance."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, update

from app.config import get_settings
from app.db import SessionLocal
from app.models import (
    ApiKey,
    Feedback,
    IngestionBatch,
    IngestionJob,
    Run,
    Thread,
    Trace,
    WorkerHeartbeat,
)
from app.timeutil import iso, utcnow
from app.worker import (
    _write_heartbeat,
    check_worker_health,
    claim_jobs,
    process_job,
    run_due_jobs,
    run_maintenance,
    run_worker,
)
from conftest import BACKEND_DIR, new_run_ids, run_payload

TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")


def create_run(admin, api_key, *, run_id=None, trace_id=None, **overrides):
    run_id = run_id or uuid.uuid4().hex
    trace_id = trace_id or uuid.uuid4().hex
    body = run_payload(run_id, trace_id, **overrides)
    resp = admin.client.post("/api/v1/runs", headers=api_key["headers"], json=body)
    assert resp.status_code == 202, resp.text
    return run_id, trace_id


def job_rows():
    with SessionLocal() as s:
        return s.execute(select(IngestionJob).order_by(IngestionJob.seq.asc())).scalars().all()


def run_exists(admin, project, run_id):
    return admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").status_code == 200


# ---------------------------------------------------------------------------
# Claiming / leases
# ---------------------------------------------------------------------------


def test_claim_skip_locked_and_processing_state(admin, project, api_key):
    create_run(admin, api_key, status="succeeded")
    create_run(admin, api_key, status="succeeded")
    settings = get_settings()
    t0 = utcnow()
    with SessionLocal() as s1:
        first = claim_jobs(s1, settings, "worker-A", limit=1, now=t0)
    assert len(first) == 1
    job1 = first[0]
    assert job1.status == "processing" and job1.attempts == 1 and job1.locked_by == "worker-A"
    assert job1.locked_at is not None
    with SessionLocal() as s2:
        second = claim_jobs(s2, settings, "worker-B", limit=1, now=t0)
    assert len(second) == 1 and second[0].id != job1.id
    assert second[0].locked_by == "worker-B" and second[0].attempts == 1
    # Both jobs are leased: a third claim finds nothing while leases are valid.
    with SessionLocal() as s3:
        assert claim_jobs(s3, settings, "worker-C", limit=5, now=t0) == []
    # A non-owner cannot process a job claimed by another worker.
    assert process_job(settings, job1.id, "worker-B", now=t0) == "skipped"
    assert process_job(settings, job1.id, "worker-A", now=t0) == "succeeded"
    assert process_job(settings, second[0].id, "worker-B", now=t0) == "succeeded"
    assert all(j.status == "succeeded" and j.payload == {} for j in job_rows())


def test_expired_lease_is_reclaimed_and_attempts_increment(admin, project, api_key, db, drain):
    run_id, trace_id = create_run(admin, api_key)
    settings = get_settings()
    t0 = utcnow()
    with SessionLocal() as s:
        claimed = claim_jobs(s, settings, "worker-A", limit=1, now=t0)
    assert len(claimed) == 1
    job_id = claimed[0].id
    lease = settings.job_lease_seconds

    # Just before lease expiry: nobody else can claim it.
    with SessionLocal() as s:
        assert claim_jobs(s, settings, "worker-B", limit=1, now=t0 + timedelta(seconds=lease - 1)) == []
    # After lease expiry: another worker reclaims it; attempts increments.
    t1 = t0 + timedelta(seconds=lease + 1)
    with SessionLocal() as s:
        reclaimed = claim_jobs(s, settings, "worker-B", limit=1, now=t1)
    assert len(reclaimed) == 1 and reclaimed[0].id == job_id
    assert reclaimed[0].attempts == 2 and reclaimed[0].locked_by == "worker-B"
    # The original worker can no longer apply it (ownership check).
    assert process_job(settings, job_id, "worker-A", now=t1) == "skipped"
    assert not run_exists(admin, project, run_id)
    # The new owner applies it; payload cleared; no dead-letter.
    assert process_job(settings, job_id, "worker-B", now=t1) == "succeeded"
    assert run_exists(admin, project, run_id)
    db.expire_all()
    row = db.execute(select(IngestionJob).where(IngestionJob.id == job_id)).scalar_one()
    assert row.status == "succeeded" and row.attempts == 2 and row.payload == {}
    assert row.locked_by is None and row.locked_at is None


def test_expired_lease_after_max_attempts_dead_letters(admin, project, api_key, db):
    run_id, trace_id = create_run(admin, api_key)
    settings = get_settings()
    t0 = utcnow()
    with SessionLocal() as s:
        job = s.execute(select(IngestionJob)).scalar_one()
        job.status = "processing"
        job.attempts = job.max_attempts  # exhausted, then the worker crashed
        job.locked_at = t0
        job.locked_by = "dead-worker"
        job.last_error = "transient_error: boom"
        s.commit()
        job_id = job.id
    # A second read: still leased; claim returns nothing but dead-letters it.
    with SessionLocal() as s:
        claimed = claim_jobs(s, settings, "worker-B", limit=5, now=t0 + timedelta(seconds=settings.job_lease_seconds + 1))
    assert claimed == []
    db.expire_all()
    row = db.execute(select(IngestionJob).where(IngestionJob.id == job_id)).scalar_one()
    assert row.status == "dead_letter"
    assert row.payload == {}
    assert row.completed_at is not None
    assert "lease expired" in row.last_error and "max attempts" in row.last_error
    assert not run_exists(admin, project, run_id)


def test_two_claimers_get_disjoint_jobs(admin, project, api_key):
    for _ in range(4):
        create_run(admin, api_key, status="succeeded")
    settings = get_settings()
    now = utcnow()
    with SessionLocal() as s:
        a = claim_jobs(s, settings, "w-a", limit=2, now=now)
    with SessionLocal() as s:
        b = claim_jobs(s, settings, "w-b", limit=2, now=now)
    assert len(a) == 2 and len(b) == 2
    assert {j.id for j in a}.isdisjoint({j.id for j in b})


# ---------------------------------------------------------------------------
# Heartbeat / CLI
# ---------------------------------------------------------------------------


def _heartbeat(age_seconds: float = 0.0, worker_id: str = "hb-worker") -> None:
    now = utcnow()
    old = now - timedelta(seconds=age_seconds)
    with SessionLocal() as s:
        s.add(
            WorkerHeartbeat(
                worker_id=worker_id,
                hostname="test",
                pid=1,
                started_at=old,
                last_heartbeat_at=old,
                info={},
            )
        )
        s.commit()


def _cli(args, env=None, timeout=60):
    base_env = os.environ.copy()
    base_env.update(env or {})
    return subprocess.run(
        [sys.executable, "-m", "app.worker", *args],
        cwd=str(BACKEND_DIR),
        env=base_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_check_worker_health_function(admin, db):
    settings = get_settings()
    assert check_worker_health(settings) == 1  # no heartbeat
    _heartbeat(0)
    assert check_worker_health(settings) == 0
    with SessionLocal() as s:
        s.execute(delete(WorkerHeartbeat))
        s.commit()
    _heartbeat(120)
    assert check_worker_health(settings) == 1  # stale only


def test_worker_check_cli_exit_codes(admin):
    # No heartbeat -> non-zero.
    r = _cli(["--check"])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "worker heartbeat" in r.stdout or "failed" in r.stderr

    _heartbeat(0)
    r = _cli(["--check"])
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert "status=ok" in r.stdout

    with SessionLocal() as s:
        s.execute(delete(WorkerHeartbeat))
        s.commit()
    _heartbeat(120)
    r = _cli(["--check"])
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "status=stale" in r.stdout


def test_worker_check_cli_fails_cleanly_when_db_unreachable(admin):
    r = _cli(
        ["--check"],
        env={"OPENSMITH_DATABASE_URL": "postgresql+psycopg://opensmith:wrong@127.0.0.1:1/nope"},
        timeout=30,
    )
    assert r.returncode == 1
    assert "worker check failed" in r.stderr or "worker heartbeat" in r.stdout


def test_worker_once_cli_processes_due_jobs(admin, project, api_key):
    run_id, trace_id = create_run(admin, api_key, status="succeeded", name="once.run")
    r = _cli(["--once"])
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    assert run_exists(admin, project, run_id)
    with SessionLocal() as s:
        job = s.execute(select(IngestionJob)).scalar_one()
        assert job.status == "succeeded" and job.payload == {}


def test_real_worker_process_heartbeat_jobs_and_graceful_shutdown(admin, project, api_key):
    """Spawn `python -m app.worker`, verify heartbeat + job processing + graceful stop."""

    env = os.environ.copy()
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.worker"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **kwargs,
    )
    try:
        # 1) Heartbeat appears.
        deadline = time.monotonic() + 25
        seen = False
        while time.monotonic() < deadline:
            with SessionLocal() as s:
                count = s.execute(select(func.count()).select_from(WorkerHeartbeat)).scalar_one()
            if count > 0:
                seen = True
                break
            assert proc.poll() is None, f"worker exited early: {proc.stderr.read() if proc.stderr else ''}"
            time.sleep(0.2)
        assert seen, "worker never wrote a heartbeat"
        assert _cli(["--check"]).returncode == 0

        # 2) A run is processed by the real worker thread pool.
        run_id, trace_id = create_run(admin, api_key, status="succeeded", name="live.worker.run")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not run_exists(admin, project, run_id):
            time.sleep(0.2)
        assert run_exists(admin, project, run_id), "worker did not process the run"
        run = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").json()["run"]
        assert run["name"] == "live.worker.run" and run["status"] == "succeeded"

        # 3) Graceful shutdown: SIGTERM on POSIX; CTRL_BREAK_EVENT on Windows.
        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGTERM)
        try:
            rc = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise AssertionError("worker did not shut down gracefully within 20s")
        assert rc == 0, (rc, proc.stderr.read() if proc.stderr else "")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    # Graceful stop removes its heartbeat row and logs shutdown counters.
    with SessionLocal() as s:
        assert s.execute(select(func.count()).select_from(WorkerHeartbeat)).scalar_one() == 0
    assert _cli(["--check"]).returncode == 1


# ---------------------------------------------------------------------------
# Maintenance: stale runs
# ---------------------------------------------------------------------------


def test_stale_running_and_pending_runs_are_interrupted(admin, project, api_key, drain, override_settings):
    override_settings(run_timeout_seconds=10)
    now = utcnow()
    old_start = iso(now - timedelta(seconds=60))
    recent_start = iso(now - timedelta(seconds=2))
    stale_run, stale_trace = create_run(
        admin, api_key, status="running", start_time=old_start, name="stale.run", thread_id="stale-thread"
    )
    stale_pending, pending_trace = create_run(
        admin, api_key, status="pending", start_time=old_start, name="stale.pending"
    )
    fresh_run, fresh_trace = create_run(admin, api_key, status="running", start_time=recent_start, name="fresh.run")
    fresh_failed, failed_trace = create_run(
        admin, api_key, status="failed", start_time=old_start, end_time=old_start, name="old.but.terminal"
    )
    drain()

    stats = run_maintenance(get_settings(), now=now)
    assert stats["runs_interrupted"] == 2

    stale = admin.client.get(f"/api/v1/runs/{stale_run}?project_id={project['id']}").json()["run"]
    assert stale["status"] == "interrupted"
    assert stale["end_time"] is not None
    assert stale["error"]["code"] == "run_timeout" and stale["error"]["type"] == "timeout"
    assert "timed out" in stale["error"]["message"]
    t = admin.client.get(f"/api/v1/traces/{stale_trace}?project_id={project['id']}").json()["trace"]
    assert t["status"] == "interrupted" and t["end_time"] is not None

    pending = admin.client.get(f"/api/v1/runs/{stale_pending}?project_id={project['id']}").json()["run"]
    assert pending["status"] == "interrupted"
    assert admin.client.get(f"/api/v1/traces/{pending_trace}?project_id={project['id']}").json()["trace"]["status"] == "interrupted"

    # Fresh non-terminal runs are untouched; terminal runs are never modified.
    fresh = admin.client.get(f"/api/v1/runs/{fresh_run}?project_id={project['id']}").json()["run"]
    assert fresh["status"] == "running" and fresh["end_time"] is None and fresh["error"] is None
    assert admin.client.get(f"/api/v1/traces/{fresh_trace}?project_id={project['id']}").json()["trace"]["status"] == "running"
    terminal = admin.client.get(f"/api/v1/runs/{fresh_failed}?project_id={project['id']}").json()["run"]
    assert terminal["status"] == "failed" and terminal["error"] is None

    # Idempotent: a second pass changes nothing.
    assert run_maintenance(get_settings(), now=now)["runs_interrupted"] == 0


# ---------------------------------------------------------------------------
# Maintenance: retention
# ---------------------------------------------------------------------------


def test_retention_purges_old_traces_threads_and_cascades(admin, project, api_key, make_project, make_key, db, drain):
    now = utcnow()
    old_start = iso(now - timedelta(days=2))
    recent_start = iso(now - timedelta(hours=1))
    old_end = iso(now - timedelta(days=2) + timedelta(seconds=1))
    recent_end = iso(now - timedelta(hours=1) + timedelta(seconds=1))

    # Retention on project A: 1 day.
    assert admin.client.patch(f"/api/v1/projects/{project['id']}", json={"retention_days": 1}).status_code == 200

    # Old trace O1 in shared thread; old trace O2 in old-only thread.
    o1_run, o1_trace = create_run(admin, api_key, status="succeeded", start_time=old_start, end_time=old_end, thread_id="ret-shared", name="old.one")
    o2_run, o2_trace = create_run(admin, api_key, status="succeeded", start_time=old_start, end_time=old_end, thread_id="ret-old-thread", name="old.two")
    # Recent trace R1 in shared thread.
    r1_run, r1_trace = create_run(admin, api_key, status="succeeded", start_time=recent_start, end_time=recent_end, thread_id="ret-shared", name="recent.one")
    drain()

    fb_ids = {}
    for label, rid in (("o1", o1_run), ("o2", o2_run), ("r1", r1_run)):
        resp = admin.client.post("/api/v1/feedback", headers=api_key["headers"], json={"run_id": rid, "score": 1})
        assert resp.status_code == 201
        fb_ids[label] = resp.json()["feedback"]["id"]

    # Project B has no retention: its old data must survive.
    p2 = make_project("No Retention Project")
    k2 = make_key(p2["id"])
    b_run, b_trace = create_run(admin, k2, status="succeeded", start_time=old_start, end_time=old_end, thread_id="p2-thread", name="p2.old")
    drain()

    stats = run_maintenance(get_settings(), now=now)
    assert stats["traces_deleted"] == 2
    assert stats["threads_deleted"] == 1

    # Old traces/runs/feedback gone; recent trace kept.
    assert admin.client.get(f"/api/v1/traces/{o1_trace}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/traces/{o2_trace}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/runs/{o1_run}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/runs/{o2_run}?project_id={project['id']}").status_code == 404
    remaining_feedback = admin.client.get(f"/api/v1/feedback?project_id={project['id']}").json()["items"]
    assert [f["id"] for f in remaining_feedback] == [fb_ids["r1"]]
    assert admin.client.get(f"/api/v1/traces/{r1_trace}?project_id={project['id']}").status_code == 200
    assert admin.client.get(f"/api/v1/runs/{r1_run}?project_id={project['id']}").status_code == 200

    with SessionLocal() as s:
        pid = uuid.UUID(project["id"])
        fb_left = s.execute(select(Feedback).where(Feedback.project_id == pid)).scalars().all()
        assert [str(f.id) for f in fb_left] == [fb_ids["r1"]]
        threads_left = s.execute(select(Thread.id).where(Thread.project_id == pid)).scalars().all()
        assert threads_left == ["ret-shared"]
        # Project B untouched (no retention configured).
        p2u = uuid.UUID(p2["id"])
        assert s.execute(select(func.count()).select_from(Trace).where(Trace.project_id == p2u)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(Run).where(Run.project_id == p2u)).scalar_one() == 1
        assert s.execute(select(func.count()).select_from(Thread).where(Thread.project_id == p2u)).scalar_one() == 1

    # Shared thread summary now reflects only the surviving trace/run.
    th = admin.client.get(f"/api/v1/threads/ret-shared?project_id={project['id']}").json()["thread"]
    assert th["trace_count"] == 1 and th["run_count"] == 1

    # Idempotent second pass.
    stats2 = run_maintenance(get_settings(), now=now)
    assert stats2["traces_deleted"] == 0 and stats2["threads_deleted"] == 0


def test_retention_boundary_keeps_traces_newer_than_cutoff(admin, project, api_key, drain):
    now = utcnow()
    assert admin.client.patch(f"/api/v1/projects/{project['id']}", json={"retention_days": 1}).status_code == 200
    # Trace start = exactly now-1day is NOT older than the cutoff -> kept.
    boundary_start = iso(now - timedelta(days=1))
    boundary_run, boundary_trace = create_run(
        admin, api_key, status="succeeded", start_time=boundary_start, end_time=boundary_start, name="boundary.run"
    )
    drain()
    stats = run_maintenance(get_settings(), now=now)
    assert stats["traces_deleted"] == 0
    assert admin.client.get(f"/api/v1/traces/{boundary_trace}?project_id={project['id']}").status_code == 200


def test_retention_cleans_old_jobs_batches_and_clears_leftover_payloads(admin, project, api_key, drain):
    now = utcnow()
    old = now - timedelta(hours=30)
    very_old = now - timedelta(hours=800)

    # Four succeeded jobs: one old (deleted), one fresh with a leftover payload
    # (kept, payload cleared defensively); then turn two more into dead letters.
    ids = []
    for i in range(4):
        rid, tid = new_run_ids()
        resp = admin.client.post(
            "/api/v1/runs", headers=api_key["headers"], json=run_payload(rid, tid, status="succeeded")
        )
        assert resp.status_code == 202
        ids.append((rid, tid))
    drain()

    # Two stored batches: empty events (no jobs) -> one old, one fresh.
    old_batch_id, fresh_batch_id = str(uuid.uuid4()), str(uuid.uuid4())
    for bid in (old_batch_id, fresh_batch_id):
        r = admin.client.post(
            "/api/v1/runs/batch",
            headers=api_key["headers"],
            json={"data_format_version": "1", "batch_id": bid, "events": []},
        )
        assert r.status_code == 202

    with SessionLocal() as s:
        rows = s.execute(select(IngestionJob).order_by(IngestionJob.seq.asc())).scalars().all()
        assert len(rows) == 4
        j_old, j_fresh, j_dead_recent, j_dead_old = rows
        # j_old: succeeded 30h ago -> purged.
        j_old.completed_at = old
        j_old.updated_at = old
        j_old.created_at = old
        # j_fresh: succeeded now, with a leftover payload -> kept, payload cleared.
        j_fresh.payload = {"leftover": True}
        # j_dead_recent: dead-lettered 30h ago -> kept (dead-letter retention 720h).
        j_dead_recent.status = "dead_letter"
        j_dead_recent.completed_at = old
        j_dead_recent.updated_at = old
        j_dead_recent.last_error = "run_conflict: test"
        # j_dead_old: dead-lettered 800h ago -> purged.
        j_dead_old.status = "dead_letter"
        j_dead_old.completed_at = very_old
        j_dead_old.updated_at = very_old
        j_dead_old.created_at = very_old
        j_dead_old.last_error = "run_not_found: test"
        s.execute(
            update(IngestionBatch)
            .where(IngestionBatch.batch_id == uuid.UUID(old_batch_id))
            .values(created_at=old)
        )
        s.commit()
        kept_ids = {j_fresh.id, j_dead_recent.id}
        old_id, dead_old_id = j_old.id, j_dead_old.id

    stats = run_maintenance(get_settings(), now=now)
    assert stats["jobs_deleted"] == 2
    assert stats["batches_deleted"] == 1

    with SessionLocal() as s:
        remaining = s.execute(select(IngestionJob)).scalars().all()
        assert {j.id for j in remaining} == kept_ids
        assert old_id not in {j.id for j in remaining} and dead_old_id not in {j.id for j in remaining}
        fresh = next(j for j in remaining if j.id == j_fresh.id)
        assert fresh.payload == {}  # leftover payload cleared on terminal jobs
        recent_dead = next(j for j in remaining if j.id == j_dead_recent.id)
        assert recent_dead.payload == {}
        batches = s.execute(select(IngestionBatch)).scalars().all()
        assert [str(b.batch_id) for b in batches] == [fresh_batch_id]


def test_maintenance_on_empty_database_is_a_noop(admin):
    stats = run_maintenance(get_settings())
    assert stats == {
        "runs_interrupted": 0,
        "traces_deleted": 0,
        "threads_deleted": 0,
        "jobs_deleted": 0,
        "batches_deleted": 0,
    }


def test_run_due_jobs_respects_limit_and_future_available_at(admin, project, api_key):
    for _ in range(3):
        create_run(admin, api_key, status="succeeded")
    with SessionLocal() as s:
        first_job = s.execute(select(IngestionJob).order_by(IngestionJob.seq.asc()).limit(1)).scalar_one()
        first_job.available_at = utcnow() + timedelta(hours=1)
        s.commit()
        blocked_id = first_job.id
    stats = run_due_jobs(get_settings(), limit=1)
    assert stats["claimed"] == 1 and stats["succeeded"] == 1
    # The future job stays queued; the other due job gets processed next.
    stats2 = run_due_jobs(get_settings())
    assert stats2["claimed"] == 1 and stats2["succeeded"] == 1
    with SessionLocal() as s:
        still = s.execute(select(IngestionJob).where(IngestionJob.id == blocked_id)).scalar_one()
        assert still.status == "queued" and still.attempts == 0
