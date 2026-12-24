"""Fault-injection tests against the controlled local stub HTTP server.

These are **not** real model inference tests: the stub (examples/local_model/
fault_stub.py) returns canned bytes and is clearly labelled
``fault-injection-stub``.  It runs on 127.0.0.1 on an ephemeral port and
exercises the real provider's HTTP/SSE error paths end-to-end over a socket.
"""

from __future__ import annotations

import time

import pytest

from fault_stub import (
    STUB_MODEL,
    STUB_PROVIDER,
    STUB_SCENARIOS,
    STUB_STATUS_TEXT,
    FaultStubServer,
)
from local_provider import (
    LocalOllamaProvider,
    LocalProviderError,
    LocalProviderHTTPError,
    LocalProviderProtocolError,
    LocalProviderStreamInterruptedError,
    LocalProviderTimeoutError,
    estimate_token_usage,
)


@pytest.fixture(scope="module")
def stub():
    server = FaultStubServer(slow_delay=1.8)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _provider(stub: FaultStubServer, scenario: str, *, timeout: float = 3.0) -> LocalOllamaProvider:
    return LocalOllamaProvider(
        base_url=stub.base_url,
        model=STUB_MODEL,
        timeout=timeout,
        provider_name=STUB_PROVIDER,
        local_inference=False,
        extra_headers={"X-Stub-Scenario": scenario},
    )


def _no_usage_messages():
    return [
        {"role": "system", "content": "Fault-injection stub (not real model inference)."},
        {"role": "user", "content": "Return a stub answer."},
    ]


def test_stub_health_and_request_recording(stub):
    assert stub.port > 0
    assert STUB_STATUS_TEXT.startswith("FAULT-INJECTION STUB")
    assert set(STUB_SCENARIOS) >= {
        "invalid_json",
        "interrupted_stream",
        "slow",
        "http_500",
        "malformed_usage",
        "no_usage_stream",
    }
    assert stub.base_url.startswith("http://127.0.0.1:")
    assert STUB_MODEL == "fault-injection-stub" and STUB_PROVIDER == "fault-injection-stub"


def test_stub_invalid_json_raises_protocol_error(stub):
    provider = _provider(stub, "invalid_json")
    try:
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}], max_tokens=8)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"
    assert "non-JSON" in str(excinfo.value)
    rec = next(r for r in stub.requests if r["scenario"] == "invalid_json")
    assert rec["stub"] is True and rec["real_model_inference"] is False
    assert rec["status_text"] == STUB_STATUS_TEXT


def test_stub_interrupted_stream_raises_with_partial_text_and_estimated_usage(stub):
    provider = _provider(stub, "interrupted_stream", timeout=5.0)
    try:
        stream = provider.stream_chat(_no_usage_messages(), temperature=0.0, max_tokens=32)
        with pytest.raises(LocalProviderError) as excinfo:
            list(stream)
    finally:
        provider.close()
    exc = excinfo.value
    # Abrupt TCP cut before finish_reason/[DONE] => interrupted classification.
    assert isinstance(exc, LocalProviderStreamInterruptedError), f"got {type(exc).__name__}: {exc}"
    assert exc.code == "local_provider_stream_interrupted"
    assert [c.text for c in stream.chunks] == ["Partial ", "answer "]
    assert exc.partial_text == "Partial answer "
    assert exc.chunks_received == 2
    assert exc.token_usage_source == "estimated"
    assert exc.partial_token_usage["output_tokens"] > 0
    assert exc.partial_token_usage_detail["source"] == "heuristic_chars_per_token"
    assert stream.result is None
    assert "partial_text_chars" in exc.details
    rec = next(r for r in stub.requests if r["scenario"] == "interrupted_stream")
    assert rec["stream"] is True and rec["stream_options"] == {"include_usage": True}
    assert rec["stub"] is True and rec["real_model_inference"] is False


def test_stub_slow_endpoint_times_out(stub):
    provider = _provider(stub, "slow", timeout=0.35)
    started = time.perf_counter()
    try:
        with pytest.raises(LocalProviderTimeoutError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}], max_tokens=8)
    finally:
        provider.close()
    elapsed = time.perf_counter() - started
    assert excinfo.value.code == "local_provider_timeout"
    assert "timed out" in str(excinfo.value)
    assert elapsed < 1.5, f"timeout took too long: {elapsed:.2f}s"


def test_stub_http_500_raises_http_error(stub):
    provider = _provider(stub, "http_500")
    try:
        with pytest.raises(LocalProviderHTTPError) as excinfo:
            provider.chat([{"role": "user", "content": "hi"}], max_tokens=8)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_http_error"
    assert excinfo.value.status_code == 500
    assert "HTTP 500" in str(excinfo.value)


def test_stub_malformed_usage_raises_protocol_error(stub):
    provider = _provider(stub, "malformed_usage", timeout=5.0)
    try:
        stream = provider.stream_chat(_no_usage_messages(), max_tokens=8)
        with pytest.raises(LocalProviderProtocolError) as excinfo:
            list(stream)
    finally:
        provider.close()
    assert excinfo.value.code == "local_provider_protocol_error"
    assert "usage.prompt_tokens" in str(excinfo.value)
    assert stream.result is None


def test_stub_stream_without_usage_succeeds_but_is_labelled_estimated(stub):
    provider = _provider(stub, "no_usage_stream", timeout=5.0)
    try:
        stream = provider.stream_chat(_no_usage_messages(), temperature=0.0, max_tokens=16)
        chunks = list(stream)
        result = stream.result
    finally:
        provider.close()
    assert result is not None
    assert [c.text for c in chunks] == ["Estimated ", "text."]
    assert result.text == "Estimated text."
    assert result.finish_reason == "stop"
    assert result.done_marker_seen is True
    assert result.token_usage_source == "estimated"
    assert result.estimated is True
    assert result.token_usage == estimate_token_usage(_no_usage_messages(), "Estimated text.")["token_usage"]
    assert result.token_usage_detail["source"] == "heuristic_chars_per_token_fallback"
    meta = result.to_run_metadata()
    assert meta["token_usage_source"] == "estimated"
    # Stub responses are explicitly NOT real local inference / LOCAL_INFERENCE cost.
    assert meta["real_model_inference"] is False
    assert meta["local_inference"] is False
    assert meta["cost_type"] == "UNPRICED"
    assert meta["billing"] == "NOT_APPLICABLE_FAULT_INJECTION_STUB"
    assert result.provider == STUB_PROVIDER
    assert result.model == STUB_MODEL
    rec = next(r for r in stub.requests if r["scenario"] == "no_usage_stream")
    assert rec["stream"] is True and rec["stream_options"] == {"include_usage": True}
    assert rec["message_roles"] == ["system", "user"]


def test_stub_never_claims_provider_reported_when_usage_is_absent(stub):
    provider = _provider(stub, "no_usage_stream", timeout=5.0)
    try:
        result = provider.chat  # noqa: F841 - ensure provider has both APIs
        stream = provider.stream_chat([{"role": "user", "content": "hi"}])
        list(stream)
        assert stream.result is not None
        assert stream.result.token_usage_source != "provider_reported"
        assert stream.result.token_usage_source == "estimated"
    finally:
        provider.close()
