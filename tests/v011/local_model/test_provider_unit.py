"""Offline unit tests for examples/local_model/local_provider.py.

Uses httpx.MockTransport only — no real inference and no network.  Covers the
provider's request shape (system/user/assistant multi-turn, OpenAI-compatible
non-streaming + streaming with ``stream_options.include_usage``), real
provider-reported token parsing, the explicitly-labelled heuristic fallback,
ordered streaming chunks, malformed responses, timeouts, unavailable service
and interrupted streams (including SDK run error capture).
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from local_provider import (
    ALLOWED_ROLES,
    DEFAULT_CHARS_PER_TOKEN,
    LocalOllamaProvider,
    LocalProviderConfigError,
    LocalProviderHTTPError,
    LocalProviderProtocolError,
    LocalProviderStreamInterruptedError,
    LocalProviderTimeoutError,
    LocalProviderUnavailableError,
    estimate_token_usage,
    estimate_tokens_for_text,
    normalize_messages,
    resolve_usage,
)

OLLAMA_OK = {
    "id": "chatcmpl-test-0001",
    "object": "chat.completion",
    "created": 1700000000,
    "model": "qwen2.5:7b",
    "system_fingerprint": "fp_ollama",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Pong"}, "finish_reason": "stop"}
    ],
    "usage": {
        "prompt_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 29},
        "completion_tokens": 3,
        "total_tokens": 33,
    },
}


def _sse(obj: Any) -> bytes:
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def _chunk(content: str | None = None, finish: str | None = None) -> dict[str, Any]:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    return {
        "id": "chatcmpl-test-stream",
        "object": "chat.completion.chunk",
        "model": "qwen2.5:7b",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


STREAM_OK = (
    _sse(_chunk("P"))
    + _sse(_chunk("ong"))
    + _sse(_chunk(finish="stop"))
    + _sse(
        {
            "id": "chatcmpl-test-stream",
            "object": "chat.completion.chunk",
            "model": "qwen2.5:7b",
            "choices": [],
            "usage": {
                "prompt_tokens": 30,
                "prompt_tokens_details": {"cached_tokens": 7},
                "completion_tokens": 3,
                "total_tokens": 33,
            },
            "timings": {
                "prompt_n": 30,
                "prompt_ms": 32,
                "predicted_n": 3,
                "predicted_ms": 47,
                "predicted_per_second": 63.8,
            },
        }
    )
    + b"data: [DONE]\n\n"
)


def _provider(handler, **kwargs: Any) -> LocalOllamaProvider:
    kwargs.setdefault("base_url", "http://ollama.test")
    kwargs.setdefault("model", "qwen2.5:7b")
    kwargs.setdefault("timeout", 5.0)
    return LocalOllamaProvider(transport=httpx.MockTransport(handler), **kwargs)


class _BrokenByteStream(httpx.SyncByteStream):
    """Yields the given bytes, then raises a transport error mid-stream."""

    def __init__(self, first: bytes, exc: Exception) -> None:
        self._first = first
        self._exc = exc

    def __iter__(self):
        yield self._first
        raise self._exc

    def close(self) -> None:  # pragma: no cover - nothing to close
        pass


# ---------------------------------------------------------------------------
# Messages + estimator
# ---------------------------------------------------------------------------


def test_normalize_messages_supports_system_user_assistant_multiturn():
    msgs = normalize_messages(
        [
            {"role": "user", "content": "What is 2 + 2?"},
            {"role": "assistant", "content": "4"},
            {"role": "user", "content": "Add 3 to the previous result."},
        ],
        system="Reply with a single integer.",
    )
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[0]["content"] == "Reply with a single integer."
    assert msgs[1]["content"] == "What is 2 + 2?"
    assert msgs[2]["content"] == "4"
    assert msgs[3]["content"] == "Add 3 to the previous result."
    assert ALLOWED_ROLES == ("system", "user", "assistant")


@pytest.mark.parametrize(
    "messages,system,exc",
    [
        ([], None, LocalProviderConfigError),
        (None, None, LocalProviderConfigError),
        ("hello", None, LocalProviderConfigError),
        ([{"role": "tool", "content": "x"}], None, LocalProviderConfigError),
        ([{"role": "user", "content": 123}], None, LocalProviderConfigError),
        ([{"role": "user"}], None, LocalProviderConfigError),
        ([{"role": "user", "content": "hi"}], 42, LocalProviderConfigError),
    ],
)
def test_normalize_messages_rejects_invalid_input(messages, system, exc):
    with pytest.raises(exc):
        normalize_messages(messages, system=system)


def test_estimate_tokens_heuristic_is_documented_and_never_provider_reported():
    assert estimate_tokens_for_text("") == 0
    assert estimate_tokens_for_text("a") == 1
    assert estimate_tokens_for_text("abcd") == 1
    assert estimate_tokens_for_text("abcde") == 2
    assert DEFAULT_CHARS_PER_TOKEN == 4.0

    messages = [{"role": "user", "content": "Reply with exactly one word: pong"}]
    out = estimate_token_usage(messages, "Pong")
    detail = out["detail"]
    assert detail["source"] == "heuristic_chars_per_token"
    assert detail["chars_per_token"] == 4.0
    assert "NOT provider-reported" in detail["note"]
    # prompt chars = len("user") + 2 + len(content) + 1 = 4 + 2 + 33 + 1 = 40
    assert detail["prompt_chars"] == 40
    assert out["token_usage"]["input_tokens"] == 10  # ceil(40/4)
    assert out["token_usage"]["output_tokens"] == 1  # ceil(4/4)
    assert out["token_usage"]["total_tokens"] == 11
    assert out["token_usage"]["cached_tokens"] == 0
    assert out["token_usage"]["reasoning_tokens"] == 0
    empty = estimate_token_usage(messages, "")
    assert empty["token_usage"]["output_tokens"] == 0


# ---------------------------------------------------------------------------
# resolve_usage (token source honesty)
# ---------------------------------------------------------------------------


def test_resolve_usage_complete_provider_usage_is_provider_reported():
    msgs = [{"role": "user", "content": "hi"}]
    usage, source, detail = resolve_usage(
        {
            "prompt_tokens": 30,
            "prompt_tokens_details": {"cached_tokens": 29},
            "completion_tokens": 3,
            "total_tokens": 33,
        },
        msgs,
        "Pong",
        streaming=False,
    )
    assert source == "provider_reported"
    assert usage == {
        "input_tokens": 30,
        "output_tokens": 3,
        "total_tokens": 33,
        "cached_tokens": 29,
        "reasoning_tokens": 0,
    }
    assert detail["source"] == "ollama_openai_usage"
    assert detail["prompt_tokens"] == 30 and detail["completion_tokens"] == 3
    assert "Provider-reported" in detail["note"]
    # estimated must never be conflated with provider_reported
    assert "not estimated" in detail["note"].lower()


def test_resolve_usage_absent_falls_back_to_estimated():
    msgs = [{"role": "user", "content": "hello world"}]
    usage, source, detail = resolve_usage(None, msgs, "hi there", streaming=True)
    assert source == "estimated"
    assert detail["source"] == "heuristic_chars_per_token_fallback"
    assert "no usage object" in detail["reason"]
    assert "NOT provider-reported" in detail["note"]
    est = estimate_token_usage(msgs, "hi there")["token_usage"]
    assert usage == est


def test_resolve_usage_partial_is_estimated_never_provider_reported():
    usage, source, detail = resolve_usage(
        {"prompt_tokens": 12}, [{"role": "user", "content": "hello"}], "hi", streaming=False
    )
    assert source == "estimated"
    assert usage["input_tokens"] == 12
    assert detail["source"] == "partial_provider_usage_plus_heuristic"
    assert detail["provider_prompt_tokens"] == 12
    assert detail["provider_completion_tokens"] is None
    assert "NOT fully provider-reported" in detail["note"]


@pytest.mark.parametrize(
    "raw",
    [
        "usage-string",
        [1, 2, 3],
        {"prompt_tokens": "30", "completion_tokens": 3},
        {"prompt_tokens": -1, "completion_tokens": 3},
        {"prompt_tokens": True, "completion_tokens": 3},
        {"prompt_tokens": 30, "completion_tokens": 3.5},
        {"prompt_tokens": 30, "completion_tokens": 3, "total_tokens": "33"},
        {"prompt_tokens": 30, "completion_tokens": 3, "prompt_tokens_details": "bad"},
        {
            "prompt_tokens": 30,
            "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": "29"},
        },
    ],
)
def test_resolve_usage_malformed_raises_protocol_error(raw):
    with pytest.raises(LocalProviderProtocolError):
        resolve_usage(raw, [{"role": "user", "content": "hi"}], "x", streaming=False)


def test_resolve_usage_clamps_cached_tokens_to_input():
    usage, source, detail = resolve_usage(
        {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 99}},
        [{"role": "user", "content": "hi"}],
        "ok",
        streaming=False,
    )
    assert source == "provider_reported"
    assert usage["cached_tokens"] == 10
    assert detail["raw_cached_tokens"] == 99


# ---------------------------------------------------------------------------
# Non-streaming chat
# ---------------------------------------------------------------------------


def test_chat_nonstream_request_and_provider_reported_result():
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=OLLAMA_OK)

    provider = _provider(handler)
    try:
        result = provider.chat(
            [
                {"role": "user", "content": "What is 2 + 2?"},
                {"role": "assistant", "content": "4"},
                {"role": "user", "content": "Add 3."},
            ],
            system="Reply with a single integer.",
            temperature=0,
            max_tokens=8,
        )
    finally:
        provider.close()

    body = captured[0]
    assert body["model"] == "qwen2.5:7b"
    assert body["stream"] is False
    assert body["temperature"] == 0 and body["max_tokens"] == 8
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "user"]
    assert body["messages"][2]["content"] == "4"
    assert "stream_options" not in body

    assert result.text == "Pong"
    assert result.model == "qwen2.5:7b" and result.requested_model == "qwen2.5:7b"
    assert result.provider == "ollama"
    assert result.finish_reason == "stop"
    assert result.streaming is False
    assert result.endpoint == "/v1/chat/completions"
    assert result.request_id == "chatcmpl-test-0001"
    assert result.duration_ms >= 0
    assert result.time_to_first_chunk_ms is None
    assert result.token_usage == {
        "input_tokens": 30,
        "output_tokens": 3,
        "total_tokens": 33,
        "cached_tokens": 29,
        "reasoning_tokens": 0,
    }
    assert result.token_usage_source == "provider_reported"
    assert result.estimated is False
    assert result.message_roles == ["system", "user", "assistant", "user"]
    assert result.message_count == 4
    assert result.local_inference is True

    meta = result.to_run_metadata()
    assert meta["token_usage_source"] == "provider_reported"
    assert meta["cost_type"] == "LOCAL_INFERENCE"
    assert meta["billing"] == "LOCAL_INFERENCE"
    assert meta["real_model_inference"] is True
    assert meta["local_inference"] is True
    assert "no cloud provider bill" in meta["cost_note"]
    assert "estimated_cost=null" in meta["cost_note"]
    assert meta["provider"] == "ollama" and meta["model"] == "qwen2.5:7b"
    assert meta["request_message_roles"] == ["system", "user", "assistant", "user"]
    assert meta["streaming"] is False
    assert meta["provider_usage_raw"]["prompt_tokens"] == 30
    # Metadata must be JSON-serializable for the SDK ingestion payload.
    json.dumps(meta)


def test_chat_nonstream_without_usage_is_explicitly_estimated():
    response = dict(OLLAMA_OK)
    response.pop("usage")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response)

    provider = _provider(handler)
    try:
        result = provider.chat([{"role": "user", "content": "Reply with one word: pong"}], max_tokens=8)
    finally:
        provider.close()
    assert result.token_usage_source == "estimated"
    assert result.estimated is True
    assert result.token_usage == estimate_token_usage(
        [{"role": "user", "content": "Reply with one word: pong"}], "Pong"
    )["token_usage"]
    meta = result.to_run_metadata()
    assert meta["token_usage_source"] == "estimated"
    assert meta["token_usage_detail"]["source"] == "heuristic_chars_per_token_fallback"
    assert "NOT provider-reported" in meta["token_usage_detail"]["note"]


def test_chat_nonstream_invalid_json_is_protocol_error():
    provider = _provider(lambda request: httpx.Response(200, text="<html>not json</html>", headers={"content-type": "text/html"}))
    try:
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"
    assert "non-JSON" in str(excinfo.value)


@pytest.mark.parametrize(
    "body",
    [
        {"choices": []},
        {"choices": "nope"},
        {"choices": [{"message": {"role": "assistant"}}]},
        {"choices": [{"message": {"role": "assistant", "content": None}}]},
        {"choices": [{"message": {"role": "assistant", "content": ["part"]}}]},
        {"choices": [{"message": "not-an-object"}]},
        [],
        "a string",
    ],
)
def test_chat_nonstream_malformed_shape_is_protocol_error(body):
    provider = _provider(lambda request: httpx.Response(200, json=body))
    try:
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"


def test_chat_nonstream_malformed_usage_is_protocol_error():
    body = json.loads(json.dumps(OLLAMA_OK))
    body["usage"] = {"prompt_tokens": "thirty", "completion_tokens": 3}
    provider = _provider(lambda request: httpx.Response(200, json=body))
    try:
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    assert "usage.prompt_tokens" in str(excinfo.value)


def test_chat_nonstream_http_error_carries_status_and_message():
    provider = _provider(
        lambda request: httpx.Response(404, json={"error": "model 'missing:1b' not found"})
    )
    try:
        with pytest.raises(LocalProviderHTTPError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_http_error"
    assert exc.status_code == 404
    assert "HTTP 404" in str(exc) and "not found" in str(exc)


def test_chat_nonstream_connect_error_is_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    provider = _provider(handler)
    try:
        with pytest.raises(LocalProviderUnavailableError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_unavailable"
    assert "Cannot reach local Ollama" in str(exc)
    assert "ollama.test" in str(exc)


def test_chat_nonstream_timeout_is_timeout_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    provider = _provider(handler, timeout=1.5)
    try:
        with pytest.raises(LocalProviderTimeoutError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}])
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_timeout"
    assert "timed out" in str(exc) and "1.5" in str(exc)


def test_unreachable_real_endpoint_raises_unavailable_without_network():
    # Port 1 on loopback is not listening.  On Windows the connection attempt
    # times out (ConnectTimeout) rather than being refused; the provider maps
    # "could not connect" to LocalProviderUnavailableError either way.
    provider = LocalOllamaProvider(base_url="http://127.0.0.1:1", model="qwen2.5:7b", timeout=0.6)
    try:
        with pytest.raises(LocalProviderUnavailableError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}], max_tokens=4)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_unavailable"
    assert "127.0.0.1:1" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Streaming chat
# ---------------------------------------------------------------------------


def test_stream_chat_orders_chunks_and_parses_provider_usage():
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=STREAM_OK
        )

    provider = _provider(handler)
    try:
        stream = provider.stream_chat(
            [{"role": "user", "content": "Reply with exactly one word: pong"}],
            system="You are terse.",
            temperature=0,
            max_tokens=8,
        )
        chunks = list(stream)
        result = stream.result
    finally:
        provider.close()

    body = captured[0]
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["model"] == "qwen2.5:7b"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]

    assert [c.text for c in chunks] == ["P", "ong"]
    assert [c.index for c in chunks] == [0, 1]
    assert [c.cumulative_chars for c in chunks] == [1, 4]
    assert chunks[0].elapsed_ms <= chunks[1].elapsed_ms
    assert chunks[0].time_to_first_chunk_ms is not None
    joined = "".join(c.text for c in chunks)
    assert joined == result.text == "Pong"
    assert stream.partial_text == "Pong"

    assert result is not None
    assert result.streaming is True
    assert result.chunk_count == 2
    assert result.done_marker_seen is True
    assert result.model == "qwen2.5:7b" and result.requested_model == "qwen2.5:7b"
    assert result.finish_reason == "stop"
    assert result.token_usage_source == "provider_reported"
    assert result.token_usage == {
        "input_tokens": 30,
        "output_tokens": 3,
        "total_tokens": 33,
        "cached_tokens": 7,
        "reasoning_tokens": 0,
    }
    assert result.duration_ms >= 0
    assert result.time_to_first_chunk_ms is not None
    assert result.provider_timings == {
        "prompt_n": 30,
        "prompt_ms": 32,
        "predicted_n": 3,
        "predicted_ms": 47,
        "predicted_per_second": 63.8,
    }
    meta = result.to_run_metadata()
    assert meta["token_usage_source"] == "provider_reported"
    assert meta["streaming"] is True and meta["chunk_count"] == 2
    assert meta["cost_type"] == "LOCAL_INFERENCE"
    assert meta["provider_timings"]["predicted_n"] == 3
    json.dumps(meta)


def test_stream_chat_without_usage_is_explicitly_estimated():
    blob = (
        _sse(_chunk("Hel"))
        + _sse(_chunk("lo"))
        + _sse(_chunk(finish="stop"))
        + b"data: [DONE]\n\n"
    )
    provider = _provider(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=blob)
    )
    try:
        stream = provider.stream_chat([{"role": "user", "content": "say hello"}], max_tokens=8)
        chunks = list(stream)
        result = stream.result
    finally:
        provider.close()
    assert "".join(c.text for c in chunks) == result.text == "Hello"
    assert result.token_usage_source == "estimated"
    assert result.estimated is True
    est = estimate_token_usage([{"role": "user", "content": "say hello"}], "Hello")
    assert result.token_usage == est["token_usage"]
    assert result.token_usage_detail["source"] == "heuristic_chars_per_token_fallback"
    assert "NOT provider-reported" in result.token_usage_detail["note"]
    assert result.to_run_metadata()["token_usage_source"] == "estimated"


def test_stream_malformed_json_event_is_protocol_error():
    blob = b'data: {"choices": [{"delta": {"content": "ok"}}]}\n\ndata: {not valid json!!\n\n'
    provider = _provider(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=blob)
    )
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            list(stream)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"
    assert "malformed SSE JSON" in str(excinfo.value)


def test_stream_clean_eof_without_finish_or_done_is_interrupted():
    blob = _sse(_chunk("Partial ")) + _sse(_chunk("answer"))
    provider = _provider(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=blob)
    )
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderStreamInterruptedError) as excinfo:
            list(stream)
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_stream_interrupted"
    assert exc.partial_text == "Partial answer"
    assert exc.chunks_received == 2
    assert exc.token_usage_source == "estimated"
    assert exc.partial_token_usage["total_tokens"] > 0
    assert exc.partial_token_usage_detail["source"] == "heuristic_chars_per_token"
    assert stream.partial_text == "Partial answer"
    assert stream.result is None
    assert stream.error is exc
    assert "neither finish_reason nor [DONE]" in str(exc)


def test_stream_midstream_transport_error_is_interrupted_with_partial():
    first = _sse(_chunk("Partial "))
    broken = _BrokenByteStream(first, httpx.RemoteProtocolError("peer closed connection prematurely"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=broken)

    provider = _provider(handler)
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderStreamInterruptedError) as excinfo:
            list(stream)
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_stream_interrupted"
    assert exc.partial_text == "Partial "
    assert exc.chunks_received == 1
    assert "interrupted mid-response" in str(exc)


def test_stream_midstream_timeout_attaches_partial_text():
    first = _sse(_chunk("Partial "))
    broken = _BrokenByteStream(first, httpx.ReadTimeout("read timed out"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=broken)

    provider = _provider(handler, timeout=2.0)
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderTimeoutError) as excinfo:
            list(stream)
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_timeout"
    assert exc.partial_text == "Partial "
    assert exc.chunks_received == 1
    assert exc.token_usage_source == "estimated"


def test_stream_http_error_is_http_error():
    provider = _provider(
        lambda request: httpx.Response(500, json={"error": "stub upstream failure"})
    )
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderHTTPError) as excinfo:
            list(stream)
    finally:
        provider.close()
    exc = excinfo.value
    assert exc.code == "local_provider_http_error"
    assert exc.status_code == 500
    assert "stub upstream failure" in str(exc)


def test_stream_http_200_with_no_sse_events_is_protocol_error():
    provider = _provider(
        lambda request: httpx.Response(200, text="<html>proxy error page</html>", headers={"content-type": "text/html"})
    )
    try:
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            list(stream)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"
    assert "no parseable SSE events" in str(excinfo.value)


def test_stream_chat_invalid_messages_raise_before_any_request():
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(200, content=STREAM_OK)

    provider = _provider(handler)
    try:
        with pytest.raises(LocalProviderConfigError):
            provider.stream_chat([{"role": "tool", "content": "x"}])
    finally:
        provider.close()
    assert called["n"] == 0


# ---------------------------------------------------------------------------
# SDK run error capture (offline: enabled=False, nothing is sent)
# ---------------------------------------------------------------------------


def test_sdk_run_captures_local_provider_exception_type_message_and_code():
    from opensmith import OpenSmith

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    provider = _provider(handler)
    client = OpenSmith(enabled=False)
    try:
        with pytest.raises(LocalProviderUnavailableError):
            with client.trace("local.fault.offline") as trace:
                with trace.run(
                    "llm.local.unavailable",
                    run_type="llm",
                    model="qwen2.5:7b",
                    provider="ollama",
                    metadata={"fault_injection": True, "inference_performed": False},
                ) as run:
                    provider.chat([{"role": "user", "content": "hi"}], max_tokens=4)
    finally:
        provider.close()
        client.shutdown()

    assert run.status == "failed"
    assert run.error is not None
    assert run.error["type"] == "LocalProviderUnavailableError"
    assert run.error["code"] == "local_provider_unavailable"
    assert "Cannot reach local Ollama" in run.error["message"]
    assert "Traceback" in run.error["stack"]
    assert run.duration_ms is not None and run.duration_ms >= 0
    assert run._metadata["fault_injection"] is True


def test_sdk_run_captures_stream_interruption_and_partial_metadata():
    from opensmith import OpenSmith

    blob = _sse(_chunk("Partial ")) + _sse(_chunk("answer"))
    provider = _provider(
        lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=blob)
    )
    client = OpenSmith(enabled=False)
    try:
        with pytest.raises(LocalProviderStreamInterruptedError):
            with client.trace("local.fault.offline.stream") as trace:
                with trace.run(
                    "llm.local.stream.interrupted",
                    run_type="llm",
                    model="fault-injection-stub",
                    provider="fault-injection-stub",
                ) as run:
                    stream = provider.stream_chat([{"role": "user", "content": "hi"}])
                    try:
                        for _ in stream:
                            pass
                    except LocalProviderStreamInterruptedError as exc:
                        run.add_metadata(
                            {
                                "partial_text": exc.partial_text,
                                "chunks_received": exc.chunks_received,
                                "token_usage_source": "estimated",
                            }
                        )
                        run.set_token_usage(exc.partial_token_usage)
                        run.set_outputs({"partial_text": exc.partial_text})
                        raise
    finally:
        provider.close()
        client.shutdown()

    assert run.status == "failed"
    assert run.error["type"] == "LocalProviderStreamInterruptedError"
    assert run.error["code"] == "local_provider_stream_interrupted"
    assert run._metadata["token_usage_source"] == "estimated"
    assert run._metadata["partial_text"] == "Partial answer"
    assert run._metadata["chunks_received"] == 2
    assert run._outputs == {"partial_text": "Partial answer"}
    assert run._token_usage["output_tokens"] > 0
