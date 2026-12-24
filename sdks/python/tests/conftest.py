"""Shared test helpers: an in-memory httpx.MockTransport "server" with scripting.

No real backend or external network is required for the unit tests.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Callable

import httpx
import pytest

from opensmith import OpenSmith

API_KEY = "osm_live_test_secret_do_not_log_0123456789"
BASE_URL = "http://opensmith.test"


class MockServer:
    """Records requests and serves scripted or default responses."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.script: deque[Any] = deque()
        self.feedback_script: deque[Any] = deque()
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)

    # -- scripting ----------------------------------------------------------
    def queue(self, *items: Any) -> None:
        """Queue responses for the next requests (typically batch ingestion).

        Each item is one of:

        - ``(status, payload[, headers])`` -- response (payload dict -> JSON)
        - an Exception instance                -- raised from the transport
        - ``callable(request, body) -> item``  -- computed response/exception
        """
        self.script.extend(items)

    def queue_feedback(self, *items: Any) -> None:
        """Queue responses consumed only by ``POST /feedback`` requests."""
        self.feedback_script.extend(items)

    def wait_for(self, predicate: Callable[[], bool], timeout: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout
        with self.cond:
            while not predicate():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.cond.wait(remaining)
            return True

    # -- default behaviour --------------------------------------------------
    def _default_response(self, request: httpx.Request, body: Any) -> tuple[int, Any]:
        path = request.url.path
        if path.endswith("/runs/batch"):
            events = body.get("events", []) if isinstance(body, dict) else []
            accepted = []
            for index, event in enumerate(events):
                run_id = event["run"]["id"] if event.get("op") == "create" else event.get("run_id")
                accepted.append(
                    {
                        "index": index,
                        "event_id": event.get("event_id"),
                        "op": event.get("op"),
                        "run_id": run_id,
                        "job_id": f"job-{index}",
                    }
                )
            return 202, {
                "data_format_version": "1",
                "batch_id": body.get("batch_id") if isinstance(body, dict) else None,
                "replayed": False,
                "accepted": accepted,
                "rejected": [],
            }
        if path.endswith("/feedback"):
            feedback = {"id": "fb-0001", **(body if isinstance(body, dict) else {})}
            feedback["trace_id"] = "a" * 32
            return 201, {"feedback": feedback, "deduplicated": False}
        return 200, {"ok": True}

    # -- transport handler --------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        raw = request.content
        body: Any = None
        if raw:
            try:
                body = json.loads(raw)
            except Exception:
                body = None
        with self.cond:
            self.requests.append(
                {
                    "method": request.method,
                    "path": request.url.path,
                    "url": str(request.url),
                    "headers": {k.lower(): v for k, v in request.headers.items()},
                    "body": body,
                    "raw": raw,
                }
            )
            item = None
            if request.url.path.endswith("/feedback"):
                if self.feedback_script:
                    item = self.feedback_script.popleft()
            elif self.script:
                item = self.script.popleft()
            self.cond.notify_all()
        if item is not None:
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                item = item(request, body)
            if isinstance(item, BaseException):
                raise item
            status, payload = item[0], item[1]
            headers = item[2] if len(item) > 2 else None
            if isinstance(payload, (dict, list)):
                return httpx.Response(status, json=payload, headers=headers)
            return httpx.Response(status, text=str(payload), headers=headers)
        status, payload = self._default_response(request, body)
        return httpx.Response(status, json=payload)


# -- response builders ------------------------------------------------------


def accepted_all(request: httpx.Request, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Compute a default accept-all batch response for a scripted callable."""
    return 202, MockServer()._default_response(request, body)[1]


def batch_accepted(events: list[dict[str, Any]], status: int = 202) -> tuple[int, dict[str, Any]]:
    accepted = []
    for index, event in enumerate(events):
        accepted.append(
            {
                "index": index,
                "event_id": event.get("event_id"),
                "op": event.get("op"),
                "run_id": event["run"]["id"] if event.get("op") == "create" else event.get("run_id"),
                "job_id": f"job-{index}",
            }
        )
    return status, {"data_format_version": "1", "accepted": accepted, "rejected": []}


def error_response(status: int, code: str, message: str | None = None, **extra: Any) -> tuple[int, dict[str, Any]]:
    return status, {"error": {"code": code, "message": message or f"{code} error", **extra}}


# -- accessors --------------------------------------------------------------


def batch_requests(server: MockServer) -> list[dict[str, Any]]:
    return [r for r in server.requests if r["path"].endswith("/runs/batch")]


def feedback_requests(server: MockServer) -> list[dict[str, Any]]:
    return [r for r in server.requests if r["path"].endswith("/feedback")]


def emitted_events(server: MockServer) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for request in batch_requests(server):
        out.extend(request["body"]["events"])
    return out


def all_event_ids(server: MockServer) -> list[str]:
    return [event["event_id"] for event in emitted_events(server)]


# -- fixtures ---------------------------------------------------------------


@pytest.fixture
def server() -> MockServer:
    return MockServer()


@pytest.fixture
def make_client(server: MockServer):
    clients: list[OpenSmith] = []

    def _make(**overrides: Any) -> OpenSmith:
        options: dict[str, Any] = {
            "base_url": BASE_URL,
            "api_key": API_KEY,
            "batch_size": 100,
            "flush_interval": 60.0,
            "max_retries": 2,
            "retry_base_delay": 0.001,
        }
        options.update(overrides)
        transport = options.pop("transport", None)
        client = OpenSmith(transport=transport or httpx.MockTransport(server.handler), **options)
        clients.append(client)
        return client

    yield _make
    for client in clients:
        try:
            client.shutdown()
        except Exception:
            pass
