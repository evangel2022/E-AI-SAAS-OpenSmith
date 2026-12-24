#!/usr/bin/env python3
"""Real-backend end-to-end check for the OpenSmith Python SDK.

Gated by environment variables:
    OPENSMITH_BASE_URL   web origin (e.g. http://127.0.0.1:18080) or .../api/v1 URL
    OPENSMITH_API_KEY    project-scoped ingest API key (osm_live_...)
    OPENSMITH_THREAD_ID  optional fixed thread id
    OPENSMITH_PROJECT_ID + OPENSMITH_SESSION_COOKIE
                         optional: if both are set, the script also verifies the
                         uploaded trace through the read API (session cookie auth;
                         GET is CSRF-exempt). Without them it prints IDs for manual
                         verification and exits 0.

The script uses the real SDK over real HTTP (a thin recording transport captures
batch/job/feedback IDs for the summary; it does not alter the requests). It
never prints the API key or the session cookie.

Run:
    pip install -e sdks/python
    $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'
    $env:OPENSMITH_API_KEY='osm_live_...'
    python sdks/python/scripts/e2e_python.py

Exit codes: 0 = uploaded (and verified if read env provided); 2 = missing env
(printed as SKIPPED, not an upload); 1 = failure.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

# Allow running from a repo checkout without installing the package first.
try:
    import opensmith
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import opensmith

from opensmith import OpenSmith, OpenSmithAPIError

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}


class RecordingTransport(httpx.BaseTransport):
    """Pass-through transport that records batch/job/feedback IDs for the summary."""

    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport()
        self.batches: list[dict[str, Any]] = []
        self.feedbacks: list[dict[str, Any]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._inner.handle_request(request)
        try:
            response.read()
            data: Any = response.json()
        except Exception:
            data = None
        try:
            req_body = json.loads(request.content) if request.content else {}
        except Exception:
            req_body = {}
        path = request.url.path
        if path.endswith("/runs/batch"):
            record: dict[str, Any] = {
                "method": request.method,
                "path": path,
                "http_status": response.status_code,
                "batch_id": req_body.get("batch_id"),
                "event_count": len(req_body.get("events", [])),
                "ops": [e.get("op") for e in req_body.get("events", [])],
                "event_ids": [e.get("event_id") for e in req_body.get("events", [])],
            }
            if response.status_code == 202 and isinstance(data, dict):
                record["replayed"] = data.get("replayed")
                record["accepted"] = [
                    {"event_id": a.get("event_id"), "op": a.get("op"), "run_id": a.get("run_id"), "job_id": a.get("job_id")}
                    for a in data.get("accepted", []) or []
                ]
                record["rejected"] = data.get("rejected", []) or []
            self.batches.append(record)
        elif path.endswith("/feedback"):
            record = {
                "method": request.method,
                "path": path,
                "http_status": response.status_code,
                "run_id": req_body.get("run_id"),
                "idempotency_key": req_body.get("idempotency_key"),
                "idempotency_header": request.headers.get("idempotency-key"),
            }
            if isinstance(data, dict) and isinstance(data.get("feedback"), dict):
                record["feedback_id"] = data["feedback"].get("id")
                record["deduplicated"] = data.get("deduplicated")
            self.feedbacks.append(record)
        return response

    def close(self) -> None:
        self._inner.close()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def submit_feedback(
    client: OpenSmith,
    run_id: str,
    *,
    key: str = "quality",
    score: float = 1,
    comment: str,
    idempotency_key: str | None = None,
    timeout: float = 25.0,
) -> dict[str, Any] | None:
    """POST feedback after flushing; tolerate worker persistence lag (404 run_not_found)."""
    idem = idempotency_key or str(uuid.uuid4())
    deadline = time.monotonic() + timeout
    delay = 0.25
    while True:
        try:
            return client.feedback(
                run_id,
                key,
                score,
                comment,
                created_by_label="sdks/python/scripts/e2e_python.py",
                metadata={"e2e": True, "sdk": "python"},
                idempotency_key=idem,
            )
        except OpenSmithAPIError as exc:
            if exc.status_code == 404 and exc.code == "run_not_found" and time.monotonic() < deadline:
                _sleep(delay)
                delay = min(delay * 1.5, 2.0)
                continue
            raise


def _origin(base_url: str) -> str:
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}"


def _read_trace(
    origin: str,
    trace_id: str,
    project_id: str,
    cookie_header: str,
    *,
    expected_names: set[str],
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Poll the read API until the trace has all runs terminal (worker persistence)."""
    deadline = time.monotonic() + timeout
    last = "no response"
    url = f"{origin}/api/v1/traces/{trace_id}"
    with httpx.Client(timeout=8.0) as http:
        while time.monotonic() < deadline:
            try:
                resp = http.get(
                    url,
                    params={"project_id": project_id},
                    headers={"Cookie": cookie_header, "Accept": "application/json"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    runs = data.get("runs") or []
                    names = {r.get("name") for r in runs}
                    if expected_names.issubset(names) and runs and all(r.get("status") in TERMINAL for r in runs):
                        return data
                    last = f"runs={sorted(n for n in names if n)} statuses={[r.get('status') for r in runs]}"
                else:
                    last = f"HTTP {resp.status_code}"
            except Exception as exc:  # pragma: no cover - polling diagnostics
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(0.35)
    raise RuntimeError(f"trace {trace_id} not fully visible within {timeout}s (last: {last})")


def _cookie_header(value: str) -> str:
    value = value.strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    if "opensmith_session=" not in value:
        value = f"opensmith_session={value}"
    return value


def verify_read_api(
    base_url: str,
    project_id: str,
    cookie: str,
    *,
    trace1_id: str,
    trace2_id: str,
    explicit_trace_id: str,
    root1_id: str,
    root2_id: str,
    thread_id: str,
) -> dict[str, Any]:
    """Optional read-API verification (needs a web session cookie + project_id)."""
    origin = _origin(base_url)
    cookie_header = _cookie_header(cookie)
    result: dict[str, Any] = {"enabled": True}

    t1 = _read_trace(
        origin,
        trace1_id,
        project_id,
        cookie_header,
        expected_names={"support-agent", "retrieve.return_policy", "llm.draft_reply", "lookup_ticket_history"},
    )
    runs1 = {r["name"]: r for r in t1.get("runs", [])}
    assert runs1["support-agent"]["status"] == "succeeded", f"agent1 status: {runs1['support-agent']['status']}"
    assert runs1["lookup_ticket_history"]["status"] == "failed"
    assert runs1["lookup_ticket_history"]["error"]["type"] == "RuntimeError"
    assert runs1["llm.draft_reply"]["token_usage"]["input_tokens"] == 120
    assert runs1["llm.draft_reply"]["model"] == "mock-llm-v1"
    assert runs1["llm.draft_reply"]["provider"] == "mock"
    assert runs1["llm.draft_reply"]["parent_run_id"] == root1_id
    assert all(r["thread_id"] == thread_id for r in t1["runs"])
    fb1_run_ids = {f["run_id"] for f in t1.get("feedback", [])}
    assert root1_id in fb1_run_ids, f"feedback missing for {root1_id}: {fb1_run_ids}"
    trace1_obj = t1.get("trace") or {}
    trace1_status = trace1_obj.get("status")
    assert trace1_status == "failed", f"trace1 status expected failed (contains a failed child): {trace1_status}"

    t2 = _read_trace(
        origin, trace2_id, project_id, cookie_header, expected_names={"support-agent", "llm.draft_reply"}
    )
    runs2 = {r["name"]: r for r in t2.get("runs", [])}
    assert all(r["status"] == "succeeded" for r in runs2.values())
    assert all(r["thread_id"] == thread_id for r in t2["runs"])
    assert root2_id in {f["run_id"] for f in t2.get("feedback", [])}
    trace2_status = (t2.get("trace") or {}).get("status")
    assert trace2_status == "succeeded", f"trace2 status: {trace2_status}"

    te = _read_trace(
        origin, explicit_trace_id, project_id, cookie_header, expected_names={"manual.explicit"}
    )
    run_e = next(r for r in te["runs"] if r["name"] == "manual.explicit")
    assert run_e["status"] == "succeeded"
    assert run_e["outputs"] == {"final": True}
    assert run_e["token_usage"]["input_tokens"] == 7
    assert run_e["token_usage"]["output_tokens"] == 3
    assert run_e["token_usage"]["total_tokens"] == 10

    result.update(
        {
            "trace1": {
                "trace_id": trace1_id,
                "status": trace1_status,
                "run_count": len(t1["runs"]),
                "failed_runs": [r["name"] for r in t1["runs"] if r["status"] == "failed"],
                "feedback_ids": [f.get("id") for f in t1.get("feedback", [])],
            },
            "trace2": {
                "trace_id": trace2_id,
                "status": trace2_status,
                "run_count": len(t2["runs"]),
                "feedback_ids": [f.get("id") for f in t2.get("feedback", [])],
            },
            "explicit": {"trace_id": explicit_trace_id, "run_id": run_e["id"], "status": run_e["status"]},
        }
    )
    return result


def _run_scenario(client: OpenSmith, thread: str, summary: dict[str, Any], transport: RecordingTransport) -> None:
    """Actual E2E scenario with a *handled* child exception."""
    with client.trace("sdk-e2e-python-turn-1", thread_id=thread) as trace1:
        summary["traces"]["turn1"] = trace1.trace_id
        with trace1.run(
            "support-agent",
            run_type="agent",
            inputs={"question": "Where is order A-1001?"},
            metadata={"e2e": True, "sdk": "python", "simulated": True},
            tags=["e2e", "python", "simulated"],
        ) as agent:
            summary["runs"]["agent"] = agent.id
            agent.add_event("agent.started", {"turn": 1})

            with trace1.run(
                "retrieve.return_policy",
                run_type="retriever",
                inputs={"query": "return policy"},
                metadata={"simulated": True},
            ) as retriever:
                retriever.set_outputs({"documents": [{"id": "policy-returns", "text": "30 days unopened."}]})
                retriever.add_event("retriever.hits", {"count": 1})

            with trace1.run(
                "llm.draft_reply",
                run_type="llm",
                model="mock-llm-v1",
                provider="mock",
                inputs={"prompt": "Where is order A-1001?"},
                metadata={"simulated": True, "note": "no external model call"},
                tags=["simulated", "llm"],
            ) as llm:
                summary["runs"]["llm1"] = llm.id
                llm.add_event("llm.request", {"model": "mock-llm-v1", "provider": "mock"})
                llm.set_outputs({"text": "It ships today."})
                llm.set_token_usage(input_tokens=120, output_tokens=48, cached_tokens=32)
                llm.add_event("llm.response", {"finish_reason": "stop", "simulated": True})

            handled: dict[str, Any] = {}
            try:
                with trace1.run(
                    "lookup_ticket_history",
                    run_type="tool",
                    inputs={"customer_id": "cust-42"},
                    metadata={"simulated": True, "fault_injection": True},
                ) as failing_tool:
                    summary["runs"]["failing_tool"] = failing_tool.id
                    raise RuntimeError("simulated ticket-system outage")
            except RuntimeError as exc:
                handled = {"type": type(exc).__name__, "message": str(exc)}
                agent.add_event("tool.fallback", handled)

            agent.set_outputs({"answer": "It ships today.", "degraded": True, "simulated": True})
            agent.add_metadata("handled_error", handled)
            summary["runs"]["agent_status_expected"] = "succeeded"

    # ---- Trace 2: same thread, follow-up turn.
    with client.trace("sdk-e2e-python-turn-2", thread_id=thread) as trace2:
        summary["traces"]["turn2"] = trace2.trace_id
        with trace2.run(
            "support-agent",
            run_type="agent",
            inputs={"question": "How long do I have to return it?"},
            metadata={"e2e": True, "sdk": "python", "simulated": True, "turn": 2},
            tags=["e2e", "python", "simulated"],
        ) as agent2:
            summary["runs"]["agent2"] = agent2.id
            with trace2.run(
                "llm.draft_reply",
                run_type="llm",
                model="mock-llm-v1",
                provider="mock",
                metadata={"simulated": True},
                inputs={"prompt": "How long do I have to return it?"},
            ) as llm2:
                summary["runs"]["llm2"] = llm2.id
                llm2.set_outputs({"text": "30 days for unopened items."})
                llm2.set_token_usage(input_tokens=80, output_tokens=32)
                llm2.add_event("llm.response", {"simulated": True})
            agent2.set_outputs({"answer": "30 days for unopened items.", "simulated": True})

    # ---- Explicit lower-level lifecycle on its own trace (create/update/end in order).
    manual = client.create_run(
        "manual.explicit",
        "chain",
        inputs={"source": "explicit-create"},
        metadata={"e2e": True, "sdk": "python"},
    )
    summary["traces"]["explicit"] = manual["trace_id"]
    summary["runs"]["explicit"] = manual["id"]
    # Per-run ordering probe: update sets a PARTIAL outputs snapshot, then end sends a
    # DIFFERENT final outputs snapshot in the same batch. The backend serializes jobs per
    # run by ingestion seq (last_job_seq), so the stored outputs must deterministically be
    # {"final": True} even though worker jobs may be processed out of order.
    client.update_run(
        manual["id"],
        outputs={"partial": True},
        metadata={"stage": "draft"},
        token_usage={"input_tokens": 7},
    )
    client.end_run(
        manual["id"],
        "succeeded",
        outputs={"final": True},
        token_usage={"output_tokens": 3},
        events=[{"name": "manual.finished"}],
    )

    client.flush()

    # ---- Feedback (flushes first; retries 404 run_not_found via SDK + outer wait).
    idem1 = str(uuid.uuid4())
    fb1 = submit_feedback(
        client,
        summary["runs"]["agent"],
        key="quality",
        score=1,
        comment="E2E python: grounded answer, handled fallback.",
        idempotency_key=idem1,
    )
    fb1_replay = submit_feedback(
        client,
        summary["runs"]["agent"],
        key="quality",
        score=1,
        comment="E2E python: grounded answer, handled fallback.",
        idempotency_key=idem1,
    )
    fb2 = submit_feedback(
        client,
        summary["runs"]["agent2"],
        key="quality",
        score=1,
        comment="E2E python: follow-up answered.",
    )
    summary["feedback"] = {
        "first": {"id": (fb1 or {}).get("feedback", {}).get("id"), "deduplicated": (fb1 or {}).get("deduplicated")},
        "replay": {
            "id": (fb1_replay or {}).get("feedback", {}).get("id"),
            "deduplicated": (fb1_replay or {}).get("deduplicated"),
        },
        "second": {"id": (fb2 or {}).get("feedback", {}).get("id"), "deduplicated": (fb2 or {}).get("deduplicated")},
    }
    if fb1 is None or fb2 is None:
        raise RuntimeError("feedback unexpectedly returned None (client disabled?)")
    if fb1.get("feedback", {}).get("id") != fb1_replay.get("feedback", {}).get("id"):
        raise AssertionError("feedback replay returned a different feedback id")
    if fb1_replay.get("deduplicated") is not True:
        raise AssertionError(f"feedback replay not marked deduplicated: {fb1_replay.get('deduplicated')!r}")
    if fb1.get("deduplicated") is not False:
        raise AssertionError(f"first feedback unexpectedly deduplicated: {fb1.get('deduplicated')!r}")

    client.shutdown()
    summary["metrics"] = client.metrics
    summary["batches"] = transport.batches
    summary["feedbacks"] = transport.feedbacks
    summary["ok"] = True


def _verify_if_configured(base_url: str, summary: dict[str, Any]) -> None:
    project_id = os.environ.get("OPENSMITH_PROJECT_ID")
    cookie = os.environ.get("OPENSMITH_SESSION_COOKIE")
    if not project_id or not cookie:
        raise RuntimeError(
            "Read-API verification requested but OPENSMITH_PROJECT_ID and OPENSMITH_SESSION_COOKIE are not both set"
        )
    summary["verification"] = verify_read_api(
        base_url,
        project_id,
        cookie,
        trace1_id=summary["traces"]["turn1"],
        trace2_id=summary["traces"]["turn2"],
        explicit_trace_id=summary["traces"]["explicit"],
        root1_id=summary["runs"]["agent"],
        root2_id=summary["runs"]["agent2"],
        thread_id=summary["thread_id"],
    )


def run_e2e(
    base_url: str | None = None,
    api_key: str | None = None,
    *,
    thread_id: str | None = None,
    verify: bool | None = None,
) -> dict[str, Any]:
    """Run the real E2E scenario and return a JSON-serializable summary.

    Raises on failure. ``verify=None`` auto-enables read-API verification when
    OPENSMITH_PROJECT_ID + OPENSMITH_SESSION_COOKIE are present.
    """
    base = base_url or os.environ.get("OPENSMITH_BASE_URL")
    key = api_key or os.environ.get("OPENSMITH_API_KEY")
    if not base or not key:
        raise RuntimeError("OPENSMITH_BASE_URL and OPENSMITH_API_KEY are required")
    thread = thread_id or os.environ.get("OPENSMITH_THREAD_ID") or f"sdk-e2e-python-{uuid.uuid4().hex[:12]}"
    if verify is None:
        verify = bool(os.environ.get("OPENSMITH_PROJECT_ID") and os.environ.get("OPENSMITH_SESSION_COOKIE"))

    transport = RecordingTransport()
    client = OpenSmith(base_url=base, api_key=key, flush_interval=1.0, transport=transport)
    summary: dict[str, Any] = {
        "ok": False,
        "sdk": "python",
        "sdk_version": opensmith.__version__,
        "base_url": base,
        "thread_id": thread,
        "runs": {},
        "traces": {},
        "feedback": {},
        "verification": {"enabled": False},
    }
    try:
        _run_scenario(client, thread, summary, transport)
    finally:
        try:
            client.shutdown()
        except Exception:
            pass
    if verify:
        _verify_if_configured(base, summary)
    else:
        summary["verification"] = {
            "enabled": False,
            "note": "No OPENSMITH_PROJECT_ID/OPENSMITH_SESSION_COOKIE (or --no-verify); IDs printed for manual verification.",
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    base = os.environ.get("OPENSMITH_BASE_URL")
    key = os.environ.get("OPENSMITH_API_KEY")
    if not base or not key:
        print("SKIPPED: OPENSMITH_BASE_URL and OPENSMITH_API_KEY are required for the real Python SDK E2E.")
        print("Example: $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'; $env:OPENSMITH_API_KEY='osm_live_...'")
        return 2
    want_verify: bool | None = None
    if "--no-verify" in argv:
        want_verify = False
    elif "--verify" in argv:
        want_verify = True
    try:
        summary = run_e2e(base, key, verify=want_verify)
    except Exception as exc:  # concise failure; never prints the API key
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, indent=2))
        print(f"E2E FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
