#!/usr/bin/env python3
"""Controlled local stub HTTP server for **fault injection only**.

THIS IS NOT A MODEL.  It performs no inference and must never be used for the
real-inference paths.  It exists to exercise the local provider's failure
handling deterministically on localhost:

* ``invalid_json``      — HTTP 200 with a non-JSON body (malformed response)
* ``interrupted_stream``— SSE content chunks, then the connection is cut before
                          finish_reason / [DONE] (interrupted stream; partial text)
* ``slow``              — sleeps longer than the configured client timeout
* ``http_500``          — HTTP 500 JSON error
* ``malformed_usage``   — complete stream whose usage object has invalid types
* ``no_usage_stream``   — complete stream without usage; provider must fall back
                          to a clearly-labelled heuristic estimate

Scenario selection: the provider sends the ``X-Stub-Scenario`` request header.
The stub model is always ``fault-injection-stub`` and the E2E script labels
these runs with ``fault_injection=true``, ``real_model_inference=false``,
``provider="fault-injection-stub"``, ``evidence_class="fault-injection-stub"``.

Used by ``examples/local_model/e2e_local_model.py`` and the v0.1.1 tests.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

STUB_MODEL = "fault-injection-stub"
STUB_PROVIDER = "fault-injection-stub"
STUB_SCENARIOS = (
    "invalid_json",
    "interrupted_stream",
    "slow",
    "http_500",
    "malformed_usage",
    "no_usage_stream",
)
STUB_STATUS_TEXT = "FAULT-INJECTION STUB - not real model inference"  # ASCII: safe as an HTTP header


def _sse(obj: dict[str, Any]) -> bytes:
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def _content_chunk(text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-opensmith-fault-stub",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": STUB_MODEL,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


def _finish_chunk(reason: str = "stop") -> dict[str, Any]:
    return {
        "id": "chatcmpl-opensmith-fault-stub",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": STUB_MODEL,
        "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
    }


def _usage_chunk(usage: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "chatcmpl-opensmith-fault-stub",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": STUB_MODEL,
        "choices": [],
        "usage": usage,
    }


class _StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OpenSmithFaultInjectionStub/0.1.1"

    # Keep stderr quiet during tests; the server records a compact log instead.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        try:
            self.server.stub._append_log(f"{self.address_string()} {fmt % args}")
        except Exception:
            pass

    # -- helpers -----------------------------------------------------------
    def _json(self, status: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-OpenSmith-Stub", STUB_STATUS_TEXT)
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    def _raw(self, status: int, body: bytes, content_type: str, *, declared_extra: int = 0) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body) + declared_extra))
        self.send_header("X-OpenSmith-Stub", STUB_STATUS_TEXT)
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass

    # -- routes ------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") == "/__stub/health":
            self._json(200, {"status": "ok", "stub": True, "model": STUB_MODEL, "scenarios": list(STUB_SCENARIOS)})
            return
        if self.path.rstrip("/") == "/__stub/requests":
            self._json(200, {"requests": list(self.server.stub.requests)})
            return
        self._json(404, {"error": "not found", "stub": True})

    def do_POST(self) -> None:  # noqa: N802
        stub = self.server.stub
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._json(404, {"error": "not found", "stub": True})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        scenario = str(self.headers.get("X-Stub-Scenario") or "invalid_json").strip().lower()
        messages = body.get("messages") if isinstance(body.get("messages"), list) else []
        record = {
            "scenario": scenario,
            "path": self.path,
            "model": body.get("model"),
            "stream": bool(body.get("stream")),
            "stream_options": body.get("stream_options"),
            "message_count": len(messages),
            "message_roles": [m.get("role") if isinstance(m, dict) else None for m in messages],
            "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "stub": True,
            "real_model_inference": False,
            "status_text": STUB_STATUS_TEXT,
        }
        stub._append_request(record)

        if scenario == "invalid_json":
            self._raw(200, b"this is definitely not json {{{ <html>stub</html>", "application/json")
            return
        if scenario == "http_500":
            self._json(500, {"error": "stub upstream failure (fault injection, not real inference)"})
            return
        if scenario == "slow":
            time.sleep(float(stub.slow_delay))
            self._json(200, {"stub": True, "error": "slow stub completed after client timeout"})
            return

        if scenario == "interrupted_stream":
            blob = _sse(_content_chunk("Partial ")) + _sse(_content_chunk("answer "))
            # Declare more bytes than we send, then cut the connection: the
            # client must report an interrupted stream, not a successful reply.
            self._raw(200, blob, "text/event-stream", declared_extra=4096)
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return

        if scenario == "malformed_usage":
            blob = (
                _sse(_content_chunk("Estimated "))
                + _sse(_content_chunk("only."))
                + _sse(_finish_chunk())
                + _sse(_usage_chunk({"prompt_tokens": "thirty", "completion_tokens": 3, "total_tokens": 33}))
                + b"data: [DONE]\n\n"
            )
            self._raw(200, blob, "text/event-stream")
            return

        if scenario == "no_usage_stream":
            blob = (
                _sse({"id": "chatcmpl-opensmith-fault-stub", "object": "chat.completion.chunk", "created": 0, "model": STUB_MODEL, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]})
                + _sse(_content_chunk("Estimated "))
                + _sse(_content_chunk("text."))
                + _sse(_finish_chunk())
                + b"data: [DONE]\n\n"
            )
            self._raw(200, blob, "text/event-stream")
            return

        # Unknown scenario: a clearly-labelled stub success (still not inference).
        blob = (
            _sse(_content_chunk("stub-ok"))
            + _sse(_finish_chunk())
            + _sse(_usage_chunk({"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}))
            + b"data: [DONE]\n\n"
        )
        self._raw(200, blob, "text/event-stream")


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that does not print tracebacks for intentional client aborts.

    The ``slow`` scenario deliberately has the client time out and drop the
    connection; the handler thread then sees a reset socket.  That is expected
    fault-injection behaviour, not a test failure, so record it quietly.
    """

    def handle_error(self, request: Any, client_address: Any) -> None:  # noqa: D401
        stub = getattr(self, "stub", None)
        if stub is not None:
            try:
                stub._append_log(f"client disconnected during fault-injection scenario: {client_address}")
            except Exception:
                pass


class FaultStubServer:
    """Threaded localhost HTTP stub for fault injection; use as a context manager."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, slow_delay: float = 2.2) -> None:
        self.host = host
        self.slow_delay = float(slow_delay)
        self.requests: list[dict[str, Any]] = []
        self.log: list[str] = []
        self._lock = threading.Lock()
        self._httpd = _QuietThreadingHTTPServer((host, port), _StubHandler)
        self._httpd.daemon_threads = True
        self._httpd.stub = self  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None
        self._started = False

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def _append_request(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.requests.append(record)

    def _append_log(self, line: str) -> None:
        with self._lock:
            if len(self.log) < 200:
                self.log.append(line)

    def start(self) -> "FaultStubServer":
        if not self._started:
            self._thread = threading.Thread(
                target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, name="fault-stub", daemon=True
            )
            self._thread.start()
            self._started = True
        return self

    def stop(self) -> None:
        if self._started:
            self._httpd.shutdown()
            self._httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=5.0)
            self._started = False

    def __enter__(self) -> "FaultStubServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        self.stop()
        return False


__all__ = [
    "FaultStubServer",
    "STUB_MODEL",
    "STUB_PROVIDER",
    "STUB_SCENARIOS",
    "STUB_STATUS_TEXT",
]


if __name__ == "__main__":  # manual smoke: python examples/local_model/fault_stub.py
    with FaultStubServer(port=0) as stub:
        print(f"fault-injection stub listening at {stub.base_url} (NOT a model; no inference)")
        print("scenarios:", ", ".join(STUB_SCENARIOS))
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
