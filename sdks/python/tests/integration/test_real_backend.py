"""Real-backend integration test for the Python SDK (gated by env; skipped in unit runs).

Requires a running OpenSmith stack and a project-scoped ingest API key:

    OPENSMITH_BASE_URL=http://127.0.0.1:18080
    OPENSMITH_API_KEY=osm_live_...
    # optional read-API verification:
    OPENSMITH_PROJECT_ID=<project uuid>
    OPENSMITH_SESSION_COOKIE=opensmith_session=...

The test delegates to ``scripts/e2e_python.py`` (same scenario as the standalone
CLI): two turns on one thread, nested agent/retriever/llm runs with a handled
tool error, explicit create/update/end lifecycle, feedback + idempotent replay,
flush and shutdown. It asserts on the real HTTP responses captured by a
pass-through recording transport and prints the trace/run/thread/feedback IDs.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

SDK_ROOT = Path(__file__).resolve().parents[2]


def _load_e2e() -> ModuleType:
    path = SDK_ROOT / "scripts" / "e2e_python.py"
    spec = importlib.util.spec_from_file_location("opensmith_e2e_python", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


requires_backend = pytest.mark.skipif(
    not (os.environ.get("OPENSMITH_BASE_URL") and os.environ.get("OPENSMITH_API_KEY")),
    reason="real backend not configured (set OPENSMITH_BASE_URL and OPENSMITH_API_KEY)",
)


@requires_backend
def test_python_sdk_real_backend_e2e(capsys):
    e2e = _load_e2e()
    summary = e2e.run_e2e()

    print(json.dumps(summary, indent=2, default=str))
    assert summary["ok"] is True

    # Every batch was accepted at the envelope level and no event was rejected.
    assert summary["batches"], "expected at least one batch request"
    for batch in summary["batches"]:
        assert batch["http_status"] == 202, f"batch failed: {batch}"
        assert not batch.get("rejected"), f"unexpected rejected events: {batch}"
    assert summary["metrics"]["accepted"] > 0
    assert summary["metrics"]["rejected"] == 0
    assert summary["metrics"]["dropped_events"] == 0
    assert summary["metrics"]["retries"] >= 0

    # Feedback: the worker may answer 404 run_not_found until the run is persisted
    # (the SDK retries with the same idempotency key). Successful responses must be
    # first 201, replay 200 deduplicated, second submit 201.
    feedbacks = summary["feedbacks"]
    assert len(feedbacks) >= 3
    assert all(f["http_status"] in (200, 201, 404) for f in feedbacks)
    ok_feedbacks = [f for f in feedbacks if f["http_status"] in (200, 201)]
    assert [f["http_status"] for f in ok_feedbacks] == [201, 200, 201]
    assert ok_feedbacks[0]["deduplicated"] is False
    assert ok_feedbacks[1]["deduplicated"] is True
    assert ok_feedbacks[0]["feedback_id"] == ok_feedbacks[1]["feedback_id"]
    assert ok_feedbacks[0]["idempotency_key"] == ok_feedbacks[1]["idempotency_key"]
    assert ok_feedbacks[2]["deduplicated"] is False
    # Any 404s before success must be run_not_found retries (checked implicitly by the
    # final 201; recording does not capture the error code, so just bound the count).
    assert len(feedbacks) - len(ok_feedbacks) <= 6

    # Explicit lifecycle trace and both turns produced accepted jobs with job IDs.
    job_ids = [a["job_id"] for b in summary["batches"] for a in b.get("accepted", []) if a.get("job_id")]
    assert job_ids, "expected job IDs in batch responses"
    assert summary["runs"]["agent"] and summary["runs"]["agent2"] and summary["runs"]["explicit"]
    assert summary["thread_id"]

    if summary["verification"].get("enabled"):
        assert summary["verification"]["trace1"]["status"] == "failed"
        assert summary["verification"]["trace2"]["status"] == "succeeded"
        assert summary["verification"]["trace1"]["failed_runs"] == ["lookup_ticket_history"]
