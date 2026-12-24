"""Disabled no-op mode, configuration validation, env fallback and default-client helpers."""

from __future__ import annotations

import os
import re
import time

import httpx
import pytest

import opensmith
from conftest import API_KEY, BASE_URL, batch_requests, feedback_requests
from opensmith import OpenSmith, OpenSmithConfigError, use_client

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _forbidden_transport():
    def handler(request):  # pragma: no cover - must never run
        raise AssertionError(f"unexpected network request in disabled mode: {request.url}")

    return httpx.MockTransport(handler)


def test_disabled_client_is_safe_noop(make_client):
    client = make_client(
        enabled=False,
        transport=_forbidden_transport(),
        on_error=lambda err: (_ for _ in ()).throw(AssertionError("on_error must not fire")),
    )
    assert client.enabled is False
    assert client._http is None
    assert client._thread is None

    with client as entered:
        assert entered is client
        with client.trace("disabled-turn", thread_id="disabled-thread") as trace:
            with trace.run("disabled-agent", run_type="agent", inputs={"q": "hi"}) as run:
                run.set_inputs({"q": "updated"})
                run.set_outputs({"answer": "none"})
                run.set_metadata({"simulated": True})
                run.add_metadata("k", "v")
                run.set_tags(["t"])
                run.add_tags("u")
                run.set_token_usage(input_tokens=1, output_tokens=2)
                run.set_model("mock-llm-v1", "mock")
                eid = run.add_event("step", {"a": 1})
                assert UUID_RE.match(eid)
                assert run.feedback("quality", 1, "no-op") is None
            assert run.status == "succeeded"
            assert run.duration_ms is not None
            assert trace.trace_id and run.trace_id == trace.trace_id
        # flush/shutdown are safe no-ops.
        client.flush()
        assert client.feedback(run.id, "quality", 1, "comment") is None
        assert client.metrics == {
            "accepted": 0,
            "rejected": 0,
            "dropped_events": 0,
            "retries": 0,
            "batches_sent": 0,
        }
        assert client.pending_events == 0
        assert client.last_error is None
    assert client.closed is True
    client.shutdown()  # idempotent
    client.flush()
    client.shutdown()


def test_disabled_client_without_base_url_or_key_works(monkeypatch):
    monkeypatch.delenv("OPENSMITH_BASE_URL", raising=False)
    monkeypatch.delenv("OPENSMITH_API_KEY", raising=False)
    client = OpenSmith(enabled=False)
    assert client.base_url == "http://localhost:18080/api/v1"
    with client.trace("t") as trace:
        pass
    client.shutdown()
    assert client.metrics["accepted"] == 0


def test_disabled_client_still_raises_validation_errors(make_client):
    client = make_client(enabled=False)
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality")  # no score or comment
    with pytest.raises(OpenSmithConfigError):
        client.create_run("x", "bogus-type")


def test_missing_credentials_raise_config_error(monkeypatch, server):
    monkeypatch.delenv("OPENSMITH_BASE_URL", raising=False)
    monkeypatch.delenv("OPENSMITH_API_KEY", raising=False)
    transport = httpx.MockTransport(server.handler)
    with pytest.raises(OpenSmithConfigError):
        OpenSmith(base_url=None, api_key=None, transport=transport)
    with pytest.raises(OpenSmithConfigError):
        OpenSmith(base_url="http://opensmith.test", api_key=None, transport=transport)
    with pytest.raises(OpenSmithConfigError):
        OpenSmith(base_url=None, api_key=API_KEY, transport=transport)


def test_env_fallback_for_base_url_and_api_key(monkeypatch, server):
    monkeypatch.setenv("OPENSMITH_BASE_URL", "http://env-host.test:18080")
    monkeypatch.setenv("OPENSMITH_API_KEY", "osm_live_env_key_secret")
    client = OpenSmith(transport=httpx.MockTransport(server.handler), flush_interval=60.0)
    assert client.base_url == "http://env-host.test:18080/api/v1"
    with client.trace("env") as trace:
        with trace.run("env-run", run_type="custom") as run:
            pass
    client.shutdown()
    assert server.requests[0]["url"] == "http://env-host.test:18080/api/v1/runs/batch"
    assert server.requests[0]["headers"]["authorization"] == "Bearer osm_live_env_key_secret"


@pytest.mark.parametrize(
    "base_url,expected",
    [
        ("http://localhost:18080", "http://localhost:18080/api/v1"),
        ("http://localhost:18080/", "http://localhost:18080/api/v1"),
        ("http://localhost:18080/api/v1", "http://localhost:18080/api/v1"),
        ("http://localhost:18080/api/v1/", "http://localhost:18080/api/v1"),
        ("https://example.test/prefix", "https://example.test/prefix/api/v1"),
        ("https://example.test/prefix/", "https://example.test/prefix/api/v1"),
    ],
)
def test_base_url_normalization(base_url, expected):
    client = OpenSmith(base_url=base_url, api_key=API_KEY, enabled=True, transport=httpx.MockTransport(lambda r: httpx.Response(202, json={})))
    assert client.base_url == expected
    client.shutdown()


def test_base_url_with_suffixed_api_base_does_not_double(make_client, server):
    client = make_client(base_url="http://opensmith.test/api/v1/")
    with client.trace("suffix") as trace:
        with trace.run("x", run_type="custom") as run:
            pass
    client.flush()
    assert server.requests[0]["url"] == "http://opensmith.test/api/v1/runs/batch"


def test_invalid_configuration_raises(make_client):
    with pytest.raises(OpenSmithConfigError):
        make_client(base_url="ftp://opensmith.test")
    with pytest.raises(OpenSmithConfigError):
        make_client(base_url="not-a-url")
    with pytest.raises(OpenSmithConfigError):
        make_client(api_key="")
    with pytest.raises(OpenSmithConfigError):
        make_client(timeout=0)
    with pytest.raises(OpenSmithConfigError):
        make_client(timeout=-1)
    with pytest.raises(OpenSmithConfigError):
        make_client(timeout=True)  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        make_client(batch_size=0)
    with pytest.raises(OpenSmithConfigError):
        make_client(batch_size=True)  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        make_client(flush_interval=0)
    with pytest.raises(OpenSmithConfigError):
        make_client(flush_interval=-0.1)
    with pytest.raises(OpenSmithConfigError):
        make_client(max_buffer_size=0)
    with pytest.raises(OpenSmithConfigError):
        make_client(max_retries=-1)
    with pytest.raises(OpenSmithConfigError):
        make_client(retry_base_delay=-0.1)
    with pytest.raises(OpenSmithConfigError):
        make_client(enabled="yes")  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        make_client(on_error="nope")  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        make_client(feedback_not_found_retries=-1)


def test_batch_size_is_clamped_to_500(make_client):
    client = make_client(batch_size=1000)
    assert client.batch_size == 500
    client2 = make_client(batch_size=7)
    assert client2.batch_size == 7


def test_defaults_match_protocol(make_client):
    client = OpenSmith(
        base_url=BASE_URL,
        api_key=API_KEY,
        transport=httpx.MockTransport(lambda r: httpx.Response(202, json={})),
    )
    try:
        assert client.timeout == 10.0
        assert client.batch_size == 100
        assert client.flush_interval == 1.0
        assert client.max_buffer_size == 2000
        assert client.max_retries == 5
        assert client.retry_base_delay == 0.25
        assert client.enabled is True
        assert client.feedback_not_found_retries == 4
    finally:
        client.shutdown()


def test_repr_never_exposes_api_key(make_client):
    client = make_client()
    text = repr(client)
    assert API_KEY not in text
    assert "api_key='***'" in text
    assert "***" in text
    # Public attribute surface should not include the raw key.
    assert not hasattr(client, "api_key")


def test_invalid_trace_run_and_thread_ids(make_client):
    client = make_client()
    with pytest.raises(OpenSmithConfigError):
        client.trace("x", trace_id="not-32-hex")
    with pytest.raises(OpenSmithConfigError):
        client.trace("x", trace_id="A" * 32)  # must be lowercase
    with pytest.raises(OpenSmithConfigError):
        client.trace("x", thread_id="has space")
    with pytest.raises(OpenSmithConfigError):
        client.trace("x", thread_id="")
    with pytest.raises(OpenSmithConfigError):
        client.run("x", "bad-type")
    with pytest.raises(OpenSmithConfigError):
        client.run("", "custom")
    with pytest.raises(OpenSmithConfigError):
        client.run("x", trace_id="bad")
    with pytest.raises(OpenSmithConfigError):
        client.run("x", thread_id="bad thread")
    with pytest.raises(OpenSmithConfigError):
        client.run("x", parent_run_id="bad id")


def test_use_client_context_manager_and_module_helpers(make_client, server):
    client = make_client()
    with pytest.raises(OpenSmithConfigError):
        opensmith.get_client()
    with pytest.raises(OpenSmithConfigError):
        opensmith.trace("no-default")

    with use_client(client) as bound:
        assert bound is client
        assert opensmith.get_client() is client
        with opensmith.trace("module-trace", thread_id="module-thread") as trace:
            with opensmith.run("module-agent", run_type="agent") as run:
                with opensmith.run("module-child", run_type="tool") as child:
                    pass
        assert child.parent_run_id == run.id
        assert run.trace_id == trace.trace_id
        result = opensmith.feedback(run.id, "quality", 1, "module feedback")
        assert result is not None
    with pytest.raises(OpenSmithConfigError):
        opensmith.get_client()

    client.flush()
    events = [e for r in batch_requests(server) for e in r["body"]["events"]]
    creates = {e["run"]["name"]: e["run"] for e in events if e["op"] == "create"}
    assert creates["module-agent"]["trace_id"] == trace.trace_id
    assert creates["module-agent"]["thread_id"] == "module-thread"
    assert creates["module-child"]["parent_run_id"] == run.id
    assert feedback_requests(server)[0]["body"]["run_id"] == run.id


def test_use_client_as_decorator(make_client, server):
    client = make_client()

    @use_client(client)
    def workflow(question: str) -> str:
        with opensmith.trace("decorated", thread_id="decorated-thread") as trace:
            with opensmith.run("decorated-agent", run_type="agent", inputs={"q": question}) as run:
                run.set_outputs({"a": "ok"})
                return run.id

    run_id = workflow("hello")
    with pytest.raises(OpenSmithConfigError):
        opensmith.get_client()  # default client is scoped to the call
    client.flush()
    end = next(e["end"] for r in batch_requests(server) for e in r["body"]["events"] if e["op"] == "end")
    assert end["outputs"] == {"a": "ok"}
    assert end["status"] == "succeeded"
    # Feedback via the default client inside a decorated function.
    @use_client(client)
    def rate() -> dict | None:
        return opensmith.feedback(run_id, "quality", 1, "decorated feedback")

    assert rate() is not None
    assert feedback_requests(server)[0]["body"]["run_id"] == run_id


def test_use_client_rejects_non_client():
    with pytest.raises(OpenSmithConfigError):
        with use_client("not-a-client"):  # type: ignore[arg-type]
            pass


def test_atexit_flushes_in_a_real_subprocess_without_shutdown():
    """A script that exits without shutdown()/flush() must still deliver events via atexit."""
    import json
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    received: list[dict] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            with lock:
                received.append(body)
            events = body.get("events", [])
            accepted = [
                {
                    "index": i,
                    "event_id": e.get("event_id"),
                    "op": e.get("op"),
                    "run_id": e["run"]["id"] if e.get("op") == "create" else e.get("run_id"),
                    "job_id": f"job-{i}",
                }
                for i, e in enumerate(events)
            ]
            payload = json.dumps({"data_format_version": "1", "accepted": accepted, "rejected": []}).encode()
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # silence test server
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    script = (
        "from opensmith import OpenSmith\n"
        "c = OpenSmith(base_url='http://127.0.0.1:%d', api_key='osm_live_atexit_test', flush_interval=60)\n"
        "with c.trace('atexit-subprocess', thread_id='atexit-thread') as t:\n"
        "    with t.run('atexit-run', run_type='custom') as r:\n"
        "        r.set_outputs({'bye': True})\n"
        "# no flush(), no shutdown(): interpreter exit must flush via atexit\n" % port
    )
    sdk_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(sdk_root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    try:
        assert proc.returncode == 0, f"subprocess failed: {proc.stderr}"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with lock:
                if received:
                    break
            time.sleep(0.02)
        with lock:
            assert len(received) == 1, f"expected one batch flushed at exit, got {received}"
            events = received[0]["events"]
            assert [e["op"] for e in events] == ["create", "end"]
            assert events[1]["end"]["outputs"] == {"bye": True}
            assert events[1]["end"]["status"] == "succeeded"
    finally:
        httpd.shutdown()
        httpd.server_close()
