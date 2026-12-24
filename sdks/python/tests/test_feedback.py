"""Feedback: separate POST, idempotency, flushing first, 404 run_not_found wait, retries."""

from __future__ import annotations

import re
import uuid

import httpx
import pytest

from conftest import API_KEY, batch_requests, error_response, feedback_requests, MockServer
from opensmith import (
    OpenSmithAPIError,
    OpenSmithConfigError,
    OpenSmithError,
    OpenSmithNetworkError,
    OpenSmithRetryExhaustedError,
    OpenSmithSerializationError,
)

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _ended_run(client, *, flush: bool = True):
    with client.trace("fb-trace", thread_id="fb-thread") as trace:
        with trace.run("fb-run", run_type="agent") as run:
            run.set_outputs({"answer": "42"})
    if flush:
        client.flush()
    return run, trace


def test_feedback_success_payload_headers_and_response(make_client, server):
    client = make_client()
    run, trace = _ended_run(client)
    result = client.feedback(
        run.id,
        "quality",
        score=1,
        comment="helpful",
        created_by_label="demo-script",
        metadata={"channel": "test"},
    )
    assert result is not None
    assert result["deduplicated"] is False
    assert result["feedback"]["id"] == "fb-0001"
    assert result["feedback"]["run_id"] == run.id

    # feedback() flushes pending run events first, then POSTs to /feedback.
    assert len(batch_requests(server)) == 1
    feedbacks = feedback_requests(server)
    assert len(feedbacks) == 1
    request = feedbacks[0]
    assert request["method"] == "POST"
    assert request["path"] == "/api/v1/feedback"
    assert request["url"] == "http://opensmith.test/api/v1/feedback"
    assert request["headers"]["authorization"] == f"Bearer {API_KEY}"
    assert request["headers"]["content-type"] == "application/json"
    assert request["headers"]["user-agent"].startswith("opensmith-python/")

    body = request["body"]
    assert body["run_id"] == run.id
    assert body["key"] == "quality"
    assert body["score"] == 1
    assert body["comment"] == "helpful"
    assert body["source"] == "programmatic"
    assert body["created_by_label"] == "demo-script"
    assert body["metadata"] == {"channel": "test"}
    assert UUID_RE.match(body["idempotency_key"])
    assert request["headers"]["idempotency-key"] == body["idempotency_key"]
    assert "project_id" not in body
    assert client.metrics["accepted"] == 2
    assert client.metrics["retries"] == 0


def test_feedback_defaults_key_and_comment_only(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    client.feedback(run.id, comment="only a comment")
    body = feedback_requests(server)[0]["body"]
    assert body["key"] == "quality"
    assert "score" not in body
    assert body["comment"] == "only a comment"
    assert body["source"] == "programmatic"
    assert "created_by_label" not in body and "metadata" not in body


def test_feedback_score_zero_is_valid(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 0)
    assert result is not None
    body = feedback_requests(server)[0]["body"]
    assert body["score"] == 0
    assert "comment" not in body


def test_feedback_idempotent_replay_and_custom_key(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    first = client.feedback(run.id, "quality", 1, "first", idempotency_key="idem-key-1")
    # Replaying the same idempotency key returns the original row with 200 + deduplicated=true.
    server.queue_feedback(
        (
            200,
            {
                "feedback": {"id": "fb-original", "run_id": "placeholder", "key": "quality"},
                "deduplicated": True,
            },
        )
    )
    second = client.feedback(run.id, "quality", 1, "first", idempotency_key="idem-key-1")
    assert first is not None and first["deduplicated"] is False
    assert second is not None and second["deduplicated"] is True
    assert second["feedback"]["id"] == "fb-original"

    feedbacks = feedback_requests(server)
    assert len(feedbacks) == 2
    assert [r["body"]["idempotency_key"] for r in feedbacks] == ["idem-key-1", "idem-key-1"]
    assert [r["headers"]["idempotency-key"] for r in feedbacks] == ["idem-key-1", "idem-key-1"]
    assert feedbacks[0]["body"] == feedbacks[1]["body"]


def test_feedback_auto_idempotency_keys_are_unique(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    client.feedback(run.id, "quality", 1)
    client.feedback(run.id, "quality", 1)
    keys = [r["body"]["idempotency_key"] for r in feedback_requests(server)]
    assert len(keys) == 2 and keys[0] != keys[1]
    assert all(UUID_RE.match(k) for k in keys)


def test_feedback_flushes_pending_run_events_before_post(make_client, server):
    client = make_client()
    run, _ = _ended_run(client, flush=False)
    assert batch_requests(server) == []  # not flushed yet
    client.feedback(run.id, "quality", 1, "great")
    assert [r["path"] for r in server.requests] == ["/api/v1/runs/batch", "/api/v1/feedback"]


def test_run_feedback_delegates_and_flushes(make_client, server):
    client = make_client()
    run, _ = _ended_run(client, flush=False)
    result = run.feedback("quality", 1, "great")
    assert result is not None and result["feedback"]["run_id"] == run.id
    assert [r["path"] for r in server.requests] == ["/api/v1/runs/batch", "/api/v1/feedback"]
    assert feedback_requests(server)[0]["body"]["run_id"] == run.id


def test_feedback_retries_404_run_not_found_then_succeeds(make_client, server):
    sleeps: list[float] = []
    server.queue_feedback(
        error_response(404, "run_not_found", "run not visible yet"),
        error_response(404, "run_not_found", "run not visible yet"),
    )
    client = make_client(retry_base_delay=0.001, feedback_not_found_retries=4)
    client._sleep = sleeps.append  # type: ignore[method-assign]
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 1, "eventually visible")
    assert result is not None and result["feedback"]["run_id"] == run.id

    feedbacks = feedback_requests(server)
    assert len(feedbacks) == 3
    assert len({r["body"]["idempotency_key"] for r in feedbacks}) == 1  # same idempotency key
    assert {r["body"]["run_id"] for r in feedbacks} == {run.id}
    assert len(sleeps) == 2 and all(s > 0 for s in sleeps)
    assert client.metrics["retries"] == 2
    assert client.last_error is None


def test_feedback_404_run_not_found_bounded_then_raises_api_error(make_client, server):
    server.queue_feedback(*[error_response(404, "run_not_found", "not persisted")] * 5)
    client = make_client(retry_base_delay=0.001, feedback_not_found_retries=4)
    client._sleep = lambda _s: None  # type: ignore[method-assign]
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithAPIError) as excinfo:
        client.feedback(run.id, "quality", 1)
    err = excinfo.value
    assert err.status_code == 404 and err.code == "run_not_found"
    assert not isinstance(err, OpenSmithRetryExhaustedError)
    assert len(feedback_requests(server)) == 5  # 1 + 4 bounded retries
    assert client.metrics["retries"] == 4


def test_feedback_404_not_found_retries_can_be_disabled(make_client, server):
    server.queue_feedback(error_response(404, "run_not_found", "not persisted"))
    client = make_client(feedback_not_found_retries=0)
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithAPIError) as excinfo:
        client.feedback(run.id, "quality", 1)
    assert excinfo.value.status_code == 404
    assert len(feedback_requests(server)) == 1
    assert client.metrics["retries"] == 0


def test_feedback_404_other_code_is_terminal(make_client, server):
    server.queue_feedback(error_response(404, "project_not_found", "nope"))
    client = make_client(feedback_not_found_retries=4)
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithAPIError) as excinfo:
        client.feedback(run.id, "quality", 1)
    assert excinfo.value.code == "project_not_found"
    assert len(feedback_requests(server)) == 1
    assert client.metrics["retries"] == 0


def test_feedback_retry_on_503_and_429_retry_after(make_client, server):
    sleeps: list[float] = []
    server.queue_feedback(
        (429, {"error": {"code": "rate_limited", "message": "slow down"}}, {"Retry-After": "0"}),
        error_response(503, "not_ready", "db unavailable"),
    )
    client = make_client(retry_base_delay=0.001)
    client._sleep = sleeps.append  # type: ignore[method-assign]
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 1, "ok")
    assert result is not None

    feedbacks = feedback_requests(server)
    assert len(feedbacks) == 3
    assert len({r["body"]["idempotency_key"] for r in feedbacks}) == 1
    assert sleeps[0] == 0.0
    assert sleeps[1] > 0.0
    assert client.metrics["retries"] == 2


def test_feedback_retry_on_network_error_then_success(make_client, server):
    server.queue_feedback(httpx.ConnectError("connection refused"))
    client = make_client(retry_base_delay=0.001)
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 1)
    assert result is not None
    assert len(feedback_requests(server)) == 2
    assert client.metrics["retries"] == 1


def test_feedback_timeout_retry_then_success(make_client, server):
    server.queue_feedback(httpx.ReadTimeout("slow"))
    client = make_client(retry_base_delay=0.001)
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 1)
    assert result is not None
    assert len(feedback_requests(server)) == 2


@pytest.mark.parametrize(
    "status,code",
    [(401, "invalid_api_key"), (403, "forbidden"), (422, "validation_error"), (413, "payload_too_large"), (409, "project_archived")],
)
def test_feedback_terminal_4xx_not_retried(make_client, server, status, code):
    server.queue_feedback(error_response(status, code, f"bad {code}"))
    client = make_client(retry_base_delay=0.001)
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithAPIError) as excinfo:
        client.feedback(run.id, "quality", 1)
    err = excinfo.value
    assert err.status_code == status and err.code == code
    assert len(feedback_requests(server)) == 1
    assert client.metrics["retries"] == 0
    assert API_KEY not in str(err) and API_KEY not in repr(err)


def test_feedback_retry_exhaustion_raises(make_client, server):
    server.queue_feedback(*[error_response(503, "not_ready", "db unavailable")] * 2)
    client = make_client(retry_base_delay=0.001, max_retries=1)
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithRetryExhaustedError) as excinfo:
        client.feedback(run.id, "quality", 1)
    err = excinfo.value
    assert err.attempts == 2
    assert isinstance(err.cause, OpenSmithAPIError)
    assert err.cause.status_code == 503
    assert len(feedback_requests(server)) == 2
    assert client.metrics["retries"] == 1


def test_feedback_network_exhaustion_raises(make_client, server):
    server.queue_feedback(*[httpx.ConnectError("refused")] * 2)
    client = make_client(retry_base_delay=0.001, max_retries=1)
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithRetryExhaustedError) as excinfo:
        client.feedback(run.id, "quality", 1)
    assert excinfo.value.attempts == 2
    assert isinstance(excinfo.value.cause, OpenSmithNetworkError)


def test_feedback_serialization_error(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    with pytest.raises(OpenSmithSerializationError):
        client.feedback(run.id, "quality", 1, metadata={"bad": object()})
    assert feedback_requests(server) == []
    # Pending run events were already flushed before serialization was attempted.
    assert client.metrics["accepted"] == 2


def test_feedback_validation(make_client, server):
    client = make_client()
    with pytest.raises(OpenSmithConfigError):
        client.feedback("", "quality", 1)
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality")  # neither score nor comment
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", comment="   ")
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", comment="")
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "", 1)
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", score=True)  # bool is not a numeric score
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", score=float("nan"))
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", score="1")  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", 1, source="bot")
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", 1, created_by_label=123)  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", 1, metadata=["nope"])  # type: ignore[arg-type]
    with pytest.raises(OpenSmithConfigError):
        client.feedback("run-1", "quality", 1, idempotency_key="")
    assert feedback_requests(server) == []


def test_feedback_after_shutdown_raises(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    client.shutdown()
    with pytest.raises(OpenSmithError):
        client.feedback(run.id, "quality", 1)
    assert feedback_requests(server) == []


def test_feedback_response_raw_feedback_is_normalized(make_client, server):
    server.queue_feedback((201, {"id": "fb-raw", "run_id": "r", "key": "quality"}))
    client = make_client()
    run, _ = _ended_run(client)
    result = client.feedback(run.id, "quality", 1)
    assert result == {"feedback": {"id": "fb-raw", "run_id": "r", "key": "quality"}, "deduplicated": False}


def test_feedback_metadata_accepts_nested_values(make_client, server):
    client = make_client()
    run, _ = _ended_run(client)
    client.feedback(run.id, "quality", 1, metadata={"nested": {"a": [1, 2]}, "n": None})
    assert feedback_requests(server)[0]["body"]["metadata"] == {"nested": {"a": [1, 2]}, "n": None}
