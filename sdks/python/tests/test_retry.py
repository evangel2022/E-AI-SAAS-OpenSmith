"""Retry policy, terminal errors and partial-success handling for batch ingestion."""

from __future__ import annotations

import httpx
import pytest

from conftest import API_KEY, all_event_ids, batch_requests, emitted_events, error_response
from opensmith import (
    OpenSmithAPIError,
    OpenSmithNetworkError,
    OpenSmithRetryExhaustedError,
    OpenSmithSerializationError,
    OpenSmithTimeoutError,
)


def _run_with_three_events(client):
    """Explicit lifecycle: create, update, end -> 3 events in one batch."""
    ref = client.create_run("retry-run", "chain")
    client.update_run(ref["id"], outputs={"partial": True})
    end = client.end_run(ref["id"], outputs={"final": True})
    return ref, end


def _first_batch_events(server):
    requests = batch_requests(server)
    assert requests
    return requests[0]["body"]["events"]


def test_network_error_retry_then_success(make_client, server):
    server.queue(httpx.ConnectError("connection refused"))
    client = make_client()
    with client.trace("net") as trace:
        with trace.run("net-run", run_type="custom") as run:
            pass
    client.flush()

    requests = batch_requests(server)
    assert len(requests) == 2
    assert requests[0]["body"]["batch_id"] == requests[1]["body"]["batch_id"]
    assert [e["event_id"] for e in requests[0]["body"]["events"]] == [
        e["event_id"] for e in requests[1]["body"]["events"]
    ]
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 0
    assert client.metrics["retries"] == 1
    assert client.metrics["batches_sent"] == 2
    assert client.last_error is None
    assert emitted_events(server)[1]["end"]["status"] == "succeeded"


def test_timeout_retry_then_success(make_client, server):
    server.queue(httpx.ReadTimeout("read timed out"))
    client = make_client()
    with client.trace("timeout") as trace:
        with trace.run("timeout-run", run_type="custom") as run:
            pass
    client.flush()
    assert len(batch_requests(server)) == 2
    assert client.metrics["accepted"] == 2
    assert client.metrics["retries"] == 1


def test_retry_after_and_5xx_retry_then_success(make_client, server):
    sleeps: list[float] = []
    server.queue(
        (429, {"error": {"code": "rate_limited", "message": "slow down"}}, {"Retry-After": "0"}),
        (503, {"error": {"code": "not_ready", "message": "database unavailable"}}),
    )
    client = make_client()
    client._sleep = sleeps.append  # type: ignore[method-assign]
    with client.trace("backoff") as trace:
        with trace.run("backoff-run", run_type="custom") as run:
            pass
    client.flush()

    requests = batch_requests(server)
    assert len(requests) == 3
    assert len({r["body"]["batch_id"] for r in requests}) == 1
    assert sleeps[0] == 0.0  # Retry-After: 0 honored exactly
    assert sleeps[1] > 0.0  # exponential backoff + jitter for the 503
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 0
    assert client.metrics["retries"] == 2
    assert client.metrics["batches_sent"] == 3
    assert client.last_error is None


def test_retry_after_http_date_and_seconds_capped(make_client, server):
    from opensmith.client import _parse_retry_after

    assert _parse_retry_after("0") == 0.0
    assert _parse_retry_after("2") == 2.0
    assert _parse_retry_after("9999") == 60.0  # capped
    assert _parse_retry_after(None) is None
    assert _parse_retry_after("not-a-date") is None
    past = "Wed, 21 Oct 2015 07:28:00 GMT"
    assert _parse_retry_after(past) == 0.0


def test_retry_exhaustion_503(make_client, server):
    errors: list[object] = []
    server.queue(*[error_response(503, "not_ready", "database unavailable")] * 3)
    client = make_client(max_retries=2, retry_base_delay=0.001, on_error=errors.append)
    ref, _ = _run_with_three_events(client)
    client.flush()

    assert len(batch_requests(server)) == 3  # initial attempt + 2 retries; never a 4th
    assert client.metrics["accepted"] == 0
    assert client.metrics["rejected"] == 3
    assert client.metrics["retries"] == 2
    assert client.metrics["dropped_events"] == 0
    assert client.pending_events == 0
    assert len(errors) == 1
    err = errors[0]
    assert isinstance(err, OpenSmithRetryExhaustedError)
    assert err.attempts == 3
    assert err.code == "retries_exhausted"
    assert isinstance(err.cause, OpenSmithAPIError)
    assert err.cause.status_code == 503
    assert err.cause.code == "not_ready"
    assert len(err.event_ids) == 3
    assert client.last_error is err


def test_network_retry_exhaustion(make_client, server):
    errors: list[object] = []
    server.queue(*[httpx.ConnectError("refused")] * 3)
    client = make_client(max_retries=2, retry_base_delay=0.001, on_error=errors.append)
    with client.trace("net-exhaust") as trace:
        with trace.run("x", run_type="custom") as run:
            pass
    client.flush()

    assert len(batch_requests(server)) == 3
    assert client.metrics["rejected"] == 2
    assert client.metrics["accepted"] == 0
    assert len(errors) == 1
    err = errors[0]
    assert isinstance(err, OpenSmithRetryExhaustedError)
    assert isinstance(err.cause, OpenSmithNetworkError)
    assert err.attempts == 3
    assert client.pending_events == 0


def test_timeout_retry_exhaustion(make_client, server):
    errors: list[object] = []
    server.queue(*[httpx.ReadTimeout("slow")] * 2)
    client = make_client(max_retries=1, retry_base_delay=0.001, on_error=errors.append)
    client.create_run("x", "custom")
    client.flush()
    assert len(batch_requests(server)) == 2
    assert isinstance(errors[0], OpenSmithRetryExhaustedError)
    assert isinstance(errors[0].cause, OpenSmithTimeoutError)
    assert client.metrics["rejected"] == 1


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "invalid_api_key"),
        (403, "api_key_scope"),
        (400, "unsupported_data_format_version"),
        (413, "payload_too_large"),
        (422, "validation_error"),
        (409, "project_archived"),
    ],
)
def test_terminal_http_errors_are_not_retried(make_client, server, status, code):
    errors: list[object] = []
    server.queue(error_response(status, code, f"server says {code}"))
    client = make_client(max_retries=3, on_error=errors.append)
    with client.trace("terminal") as trace:
        with trace.run("terminal-run", run_type="custom") as run:
            run.set_outputs({"x": 1})
    client.flush()

    assert len(batch_requests(server)) == 1  # terminal: no retries
    assert client.metrics["accepted"] == 0
    assert client.metrics["rejected"] == 2
    assert client.metrics["retries"] == 0
    assert client.pending_events == 0
    assert len(errors) == 1
    err = errors[0]
    assert isinstance(err, OpenSmithAPIError)
    assert err.status_code == status
    assert err.code == code
    assert err.event_ids == [e["event_id"] for e in _first_batch_events(server)]
    assert client.last_error is err
    # The API key must never appear in errors or reprs.
    assert API_KEY not in str(err) and API_KEY not in repr(err)
    assert API_KEY not in repr(client)


def test_500_then_401_is_terminal_after_one_retry(make_client, server):
    errors: list[object] = []
    server.queue(error_response(500, "internal_error"), error_response(401, "invalid_api_key"))
    client = make_client(max_retries=3, on_error=errors.append)
    client.create_run("x", "custom")
    client.flush()
    assert len(batch_requests(server)) == 2
    assert client.metrics["retries"] == 1
    assert client.metrics["rejected"] == 1
    err = errors[0]
    assert isinstance(err, OpenSmithAPIError)
    assert err.status_code == 401


def test_partial_success_terminal_rejection(make_client, server):
    errors: list[object] = []

    def responder(request, body):
        events = body["events"]
        assert [e["op"] for e in events] == ["create", "update", "end"]
        update_event = events[1]
        return 202, {
            "data_format_version": "1",
            "batch_id": body["batch_id"],
            "replayed": False,
            "accepted": [
                {"index": 0, "event_id": events[0]["event_id"], "op": "create", "run_id": events[0]["run"]["id"], "job_id": "job-0"},
                {"index": 2, "event_id": events[2]["event_id"], "op": "end", "run_id": events[2]["run_id"], "job_id": "job-2"},
            ],
            "rejected": [
                {
                    "index": 1,
                    "event_id": update_event["event_id"],
                    "op": "update",
                    "run_id": update_event["run_id"],
                    "error": {"code": "validation_error", "message": "outputs exceeds payload limit", "field": "outputs"},
                }
            ],
        }

    server.queue(responder)
    client = make_client(max_retries=3, on_error=errors.append)
    ref, _ = _run_with_three_events(client)
    client.flush()

    assert len(batch_requests(server)) == 1  # accepted removed, rejected terminal -> no retry
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 1
    assert client.metrics["retries"] == 0
    assert client.pending_events == 0
    assert len(errors) == 1
    err = errors[0]
    assert isinstance(err, OpenSmithAPIError)
    assert err.status_code == 202
    assert err.code == "validation_error"
    assert err.event_id == _first_batch_events(server)[1]["event_id"]
    assert err.op == "update"
    assert err.run_id == ref["id"]
    assert err.index == 1
    assert err.details and err.details.get("field") == "outputs"
    assert err.event_ids == [err.event_id]
    assert client.last_error is err


def test_partial_success_retryable_rejection_is_requeued_once(make_client, server):
    errors: list[object] = []

    def first_response(request, body):
        events = body["events"]
        assert [e["op"] for e in events] == ["create", "update", "end"]
        rejected = events[1]
        return 202, {
            "data_format_version": "1",
            "batch_id": body["batch_id"],
            "accepted": [
                {"index": 0, "event_id": events[0]["event_id"], "op": "create", "run_id": events[0]["run"]["id"]},
                {"index": 2, "event_id": events[2]["event_id"], "op": "end", "run_id": events[2]["run_id"]},
            ],
            "rejected": [
                {
                    "index": 1,
                    "event_id": rejected["event_id"],
                    "op": "update",
                    "run_id": rejected["run_id"],
                    "error": {"code": "service_unavailable", "message": "try again"},
                }
            ],
        }

    server.queue(first_response)
    client = make_client(max_retries=3, on_error=errors.append)
    ref, _ = _run_with_three_events(client)
    client.flush()

    requests = batch_requests(server)
    assert len(requests) == 2
    first_events = requests[0]["body"]["events"]
    second_events = requests[1]["body"]["events"]
    # Only the rejected event is replayed, with the same event_id; accepted events are not resent.
    assert len(first_events) == 3
    assert [e["event_id"] for e in second_events] == [first_events[1]["event_id"]]
    assert second_events[0]["patch"] == {"outputs": {"partial": True}}
    assert requests[0]["body"]["batch_id"] != requests[1]["body"]["batch_id"]
    assert client.metrics["accepted"] == 3
    assert client.metrics["rejected"] == 0
    assert client.metrics["retries"] == 1
    assert errors == []
    assert client.pending_events == 0


def test_partial_retryable_rejection_exhausts_bounded(make_client, server):
    errors: list[object] = []

    def always_reject_update(request, body):
        events = body["events"]
        accepted = []
        rejected = []
        for index, event in enumerate(events):
            run_id = event["run"]["id"] if event["op"] == "create" else event["run_id"]
            if event["op"] == "update":
                rejected.append(
                    {
                        "index": index,
                        "event_id": event["event_id"],
                        "op": "update",
                        "run_id": run_id,
                        "error": {"code": "service_unavailable", "message": "still down"},
                    }
                )
            else:
                accepted.append({"index": index, "event_id": event["event_id"], "op": event["op"], "run_id": run_id})
        return 202, {"data_format_version": "1", "accepted": accepted, "rejected": rejected}

    server.queue(always_reject_update, always_reject_update, always_reject_update)
    client = make_client(max_retries=2, retry_base_delay=0.001, on_error=errors.append)
    ref, _ = _run_with_three_events(client)
    client.flush()

    # Initial batch + 2 requeues (max_retries=2); the 3rd retryable rejection is terminal.
    assert len(batch_requests(server)) == 3
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 1
    assert client.metrics["retries"] == 2
    assert len(errors) == 1
    err = errors[0]
    assert isinstance(err, OpenSmithAPIError)
    assert err.status_code == 202
    assert err.code == "service_unavailable"
    assert err.op == "update"
    assert err.run_id == ref["id"]
    assert client.pending_events == 0


def test_partial_rejection_can_be_matched_by_index_only(make_client, server):
    errors: list[object] = []

    def index_only(request, body):
        events = body["events"]
        return 202, {
            "data_format_version": "1",
            "accepted": [{"index": 0, "event_id": events[0]["event_id"], "op": "create"}],
            "rejected": [{"index": 1, "error": {"code": "payload_too_large", "message": "too big"}}],
        }

    server.queue(index_only)
    client = make_client(on_error=errors.append)
    ref = client.create_run("idx", "custom")
    client.update_run(ref["id"], outputs={"x": 1})
    client.flush()

    assert client.metrics["accepted"] == 1
    assert client.metrics["rejected"] == 1
    assert errors and errors[0].event_id == _first_batch_events(server)[1]["event_id"]
    assert errors[0].code == "payload_too_large"


def test_2xx_with_empty_body_accepts_batch(make_client, server):
    server.queue((202, ""))
    client = make_client()
    client.create_run("empty-body", "custom")
    client.flush()
    assert client.metrics["accepted"] == 1
    assert client.metrics["rejected"] == 0
    assert client.last_error is None


def test_replayed_batch_response_is_accepted(make_client, server):
    def replay(request, body):
        events = body["events"]
        return 202, {
            "data_format_version": "1",
            "batch_id": body["batch_id"],
            "replayed": True,
            "accepted": [
                {"index": i, "event_id": e["event_id"], "op": e["op"], "run_id": e.get("run_id") or e["run"]["id"]}
                for i, e in enumerate(events)
            ],
            "rejected": [],
        }

    server.queue(replay)
    client = make_client()
    with client.trace("replay") as trace:
        with trace.run("x", run_type="custom") as run:
            pass
    client.flush()
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 0
    assert client.last_error is None
