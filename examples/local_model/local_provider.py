#!/usr/bin/env python3
"""Real local Ollama provider for OpenSmith v0.1.1 (no cloud vendor SDK).

What this module does
---------------------
It calls a **real local Ollama** runtime through its OpenAI-compatible
``/v1/chat/completions`` endpoint (``provider = "ollama"``):

* non-streaming chat completions (``LocalOllamaProvider.chat``);
* streaming chat completions (``LocalOllamaProvider.stream_chat``) with
  ``stream_options: {"include_usage": true}`` so the final SSE chunk carries
  real provider token usage (and Ollama's ``timings`` extension);
* multi-turn ``system`` / ``user`` / ``assistant`` message lists;
* real model name (``qwen2.5:7b`` primary, ``llama3.1:8b`` secondary),
  wall-clock duration, time-to-first-chunk, provider timing details;
* typed failures for service-unavailable, timeout, HTTP error, malformed /
  invalid responses and interrupted streams.  Exceptions are plain Python
  exceptions with a ``code`` attribute, so the OpenSmith Python SDK's
  ``with trace.run(...)`` context manager captures them into a ``failed`` run
  (``error.type`` / ``error.message`` / ``error.stack`` / ``error.code``).

Token usage and honesty
-----------------------
Every result carries ``token_usage_source``:

* ``provider_reported`` — counts came from Ollama's response ``usage``
  (``prompt_tokens`` / ``completion_tokens`` / ``prompt_tokens_details``).
  This is what real Ollama 0.40.25 returns for both non-streaming and
  streaming calls.
* ``estimated`` — Ollama did not return (complete) usage for this call; a
  documented client-side heuristic (``ceil(chars / 4)``) is used and clearly
  labelled with the method and character counts.  Never reported as
  provider-reported.

Cost
----
Local inference is labelled ``LOCAL_INFERENCE`` in run metadata.  It is **not**
a cloud provider bill; the OpenSmith backend's cost_estimate for
``provider=ollama`` / ``qwen2.5:7b`` / ``llama3.1:8b`` is ``status=unpriced``,
``cost_type=LOCAL_INFERENCE``, ``estimated_cost=null`` (never ``$0``).  This
provider never fabricates a cloud cost.

Fault injection
---------------
The same provider class can be pointed at a controlled local stub HTTP server
(see ``tests/v011/local_model/stub_ollama.py``) with ``provider_name`` and
``local_inference=False`` so fault scenarios are clearly *not* real inference.
The stub is never used for the real-inference paths.

Environment
-----------
``OLLAMA_BASE_URL``  default ``http://127.0.0.1:11434``
``OLLAMA_MODEL``     default ``qwen2.5:7b``
``OLLAMA_TIMEOUT``   default ``120`` seconds
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping, Sequence

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:7b"
SECONDARY_MODEL = "llama3.1:8b"
PROVIDER_NAME = "ollama"
PROVIDER_PROTOCOL = "openai-compatible"
ENDPOINT = "/v1/chat/completions"
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_CHARS_PER_TOKEN = 4.0
TOKEN_USAGE_SOURCE_PROVIDER = "provider_reported"
TOKEN_USAGE_SOURCE_ESTIMATED = "estimated"
ALLOWED_ROLES = ("system", "user", "assistant")
LOCAL_COST_TYPE = "LOCAL_INFERENCE"


# ---------------------------------------------------------------------------
# Exceptions (``code`` is captured by the OpenSmith SDK into run.error.code)
# ---------------------------------------------------------------------------


class LocalProviderError(RuntimeError):
    """Base class for all local-provider failures."""

    code = "local_provider_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.status_code = status_code
        self.details: dict[str, Any] = dict(details or {})


class LocalProviderConfigError(ValueError):
    """Invalid caller input (bad messages, bad base URL, ...). Not a service fault."""

    code = "local_provider_config_error"


class LocalProviderUnavailableError(LocalProviderError):
    """Ollama is not reachable (connection refused, DNS, network failure)."""

    code = "local_provider_unavailable"


class LocalProviderTimeoutError(LocalProviderError):
    """The request (or stream read) exceeded the configured timeout."""

    code = "local_provider_timeout"


class LocalProviderHTTPError(LocalProviderError):
    """Ollama answered with a non-2xx HTTP status."""

    code = "local_provider_http_error"


class LocalProviderProtocolError(LocalProviderError):
    """Malformed / invalid response: non-JSON, missing fields, bad usage shape."""

    code = "local_provider_protocol_error"


class LocalProviderStreamInterruptedError(LocalProviderError):
    """The SSE stream ended (or errored) before a finish_reason / [DONE] signal.

    Carries ``partial_text``, ``chunks_received``, ``elapsed_ms``,
    ``time_to_first_chunk_ms`` and an *estimated* partial token usage so the
    caller can record what was actually received without pretending it was a
    complete provider-reported result.
    """

    code = "local_provider_stream_interrupted"

    def __init__(
        self,
        message: str,
        *,
        partial_text: str = "",
        chunks_received: int = 0,
        elapsed_ms: float = 0.0,
        time_to_first_chunk_ms: float | None = None,
        partial_token_usage: Mapping[str, int] | None = None,
        partial_token_usage_detail: Mapping[str, Any] | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=self.code, details=details)
        self.partial_text = partial_text
        self.chunks_received = chunks_received
        self.elapsed_ms = elapsed_ms
        self.time_to_first_chunk_ms = time_to_first_chunk_ms
        self.partial_token_usage = dict(partial_token_usage or {})
        self.partial_token_usage_detail = dict(partial_token_usage_detail or {})
        self.token_usage_source = TOKEN_USAGE_SOURCE_ESTIMATED if partial_token_usage else None


# ---------------------------------------------------------------------------
# Message validation and token estimation
# ---------------------------------------------------------------------------


def normalize_messages(
    messages: Sequence[Mapping[str, Any]] | None,
    *,
    system: str | None = None,
) -> list[dict[str, str]]:
    """Validate a chat transcript and optionally prepend a ``system`` message.

    Supported roles: ``system``, ``user``, ``assistant`` (the multi-turn chat
    roles Ollama's OpenAI-compatible endpoint accepts).  Each content must be a
    string.  The returned list is a fresh, JSON-serializable copy.
    """

    if messages is None:
        messages = []
    if isinstance(messages, (str, bytes)) or not isinstance(messages, Sequence):
        raise LocalProviderConfigError("messages must be a list of {role, content} objects")
    out: list[dict[str, str]] = []
    if system is not None:
        if not isinstance(system, str):
            raise LocalProviderConfigError("system must be a string")
        out.append({"role": "system", "content": system})
    for index, item in enumerate(messages):
        if not isinstance(item, Mapping):
            raise LocalProviderConfigError(f"messages[{index}] must be an object")
        role = item.get("role")
        content = item.get("content")
        if role not in ALLOWED_ROLES:
            raise LocalProviderConfigError(
                f"messages[{index}].role must be one of {list(ALLOWED_ROLES)}, got {role!r}"
            )
        if not isinstance(content, str):
            raise LocalProviderConfigError(
                f"messages[{index}].content must be a string, got {type(content).__name__}"
            )
        out.append({"role": str(role), "content": content})
    if not out:
        raise LocalProviderConfigError("messages must contain at least one system/user/assistant message")
    return out


def _prompt_chars(messages: Sequence[Mapping[str, str]]) -> int:
    """Character count used by the heuristic: ``role: content`` + newline per turn."""

    return sum(len(str(m.get("role", ""))) + 2 + len(str(m.get("content", ""))) + 1 for m in messages)


def estimate_tokens_for_text(text: str, *, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    """Documented heuristic: ``ceil(len(text) / chars_per_token)``; empty -> 0."""

    if not text:
        return 0
    return max(1, int(math.ceil(len(text) / float(chars_per_token))))


def estimate_token_usage(
    messages: Sequence[Mapping[str, str]],
    output_text: str,
    *,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
) -> dict[str, Any]:
    """Client-side heuristic token estimate, explicitly *not* provider-reported.

    Returns ``{"token_usage": {...}, "detail": {...}}``.  Input characters are
    counted as ``"<role>: <content>\\n"`` per message; output characters are the
    assistant text length.  Tokens are ``ceil(chars / 4)`` with a minimum of 1
    for non-empty text.  No tokenizer is available for these GGUF models, so
    this is an approximation only.
    """

    prompt_chars = _prompt_chars(messages)
    output_chars = len(output_text or "")
    input_tokens = (
        max(1, int(math.ceil(prompt_chars / float(chars_per_token)))) if prompt_chars else 0
    )
    output_tokens = estimate_tokens_for_text(output_text or "", chars_per_token=chars_per_token)
    usage = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }
    return {
        "token_usage": usage,
        "detail": {
            "source": "heuristic_chars_per_token",
            "method": "ceil(chars / chars_per_token); prompt counts 'role: content\\n' per message",
            "chars_per_token": float(chars_per_token),
            "prompt_chars": prompt_chars,
            "output_chars": output_chars,
            "note": "Client-side heuristic estimate — NOT provider-reported token usage",
        },
    }


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def resolve_usage(
    raw_usage: Any,
    messages: Sequence[Mapping[str, str]],
    output_text: str,
    *,
    streaming: bool,
    endpoint: str = ENDPOINT,
) -> tuple[dict[str, int], str, dict[str, Any]]:
    """Turn Ollama/OpenAI ``usage`` into contract token fields + a source label.

    * complete, well-typed ``prompt_tokens`` + ``completion_tokens`` ->
      ``provider_reported`` (cached/reasoning taken from the provider's detail
      objects when present);
    * absent ``usage`` -> heuristic ``estimated`` fallback;
    * partially present usage -> provider counts for present fields and
      heuristic for missing ones, labelled ``estimated`` (never
      ``provider_reported``);
    * present-but-invalid usage -> ``LocalProviderProtocolError`` (malformed
      response), never silently fabricated as provider-reported.
    """

    estimated = estimate_token_usage(messages, output_text)
    if raw_usage is None:
        detail = dict(estimated["detail"])
        detail.update(
            {
                "source": "heuristic_chars_per_token_fallback",
                "reason": "provider returned no usage object for this "
                + ("streaming" if streaming else "non-streaming")
                + " call",
                "note": "Ollama did not report token usage; this is a client-side heuristic estimate — NOT provider-reported.",
            }
        )
        return estimated["token_usage"], TOKEN_USAGE_SOURCE_ESTIMATED, detail
    if not isinstance(raw_usage, Mapping):
        raise LocalProviderProtocolError(
            f"Ollama response 'usage' is malformed: expected an object, got {type(raw_usage).__name__}"
        )

    prompt = raw_usage.get("prompt_tokens")
    completion = raw_usage.get("completion_tokens")
    total_raw = raw_usage.get("total_tokens")
    if prompt is not None and not _is_non_negative_int(prompt):
        raise LocalProviderProtocolError(
            f"Ollama response usage.prompt_tokens is malformed: expected a non-negative integer, got {prompt!r}"
        )
    if completion is not None and not _is_non_negative_int(completion):
        raise LocalProviderProtocolError(
            f"Ollama response usage.completion_tokens is malformed: expected a non-negative integer, got {completion!r}"
        )
    if total_raw is not None and not _is_non_negative_int(total_raw):
        raise LocalProviderProtocolError(
            f"Ollama response usage.total_tokens is malformed: expected a non-negative integer, got {total_raw!r}"
        )

    if prompt is None or completion is None:
        # Partial usage: keep what the provider gave, estimate the rest, and
        # label the whole result as estimated (never provider_reported).
        prompt_value = prompt if prompt is not None else estimated["token_usage"]["input_tokens"]
        completion_value = (
            completion if completion is not None else estimated["token_usage"]["output_tokens"]
        )
        detail = {
            "source": "partial_provider_usage_plus_heuristic",
            "provider_prompt_tokens": prompt,
            "provider_completion_tokens": completion,
            "estimated_prompt_tokens": None if prompt is not None else prompt_value,
            "estimated_completion_tokens": None if completion is not None else completion_value,
            "chars_per_token": DEFAULT_CHARS_PER_TOKEN,
            "prompt_chars": estimated["detail"]["prompt_chars"],
            "output_chars": estimated["detail"]["output_chars"],
            "raw_usage_keys": sorted(str(k) for k in raw_usage.keys()),
            "note": "Ollama returned incomplete usage; missing fields were estimated client-side — NOT fully provider-reported.",
        }
        usage = {
            "input_tokens": int(prompt_value),
            "output_tokens": int(completion_value),
            "total_tokens": int(prompt_value) + int(completion_value),
            "cached_tokens": 0,
            "reasoning_tokens": 0,
        }
        return usage, TOKEN_USAGE_SOURCE_ESTIMATED, detail

    # Complete provider-reported usage.
    total = int(total_raw) if total_raw is not None else int(prompt) + int(completion)

    raw_cached = 0
    prompt_details = raw_usage.get("prompt_tokens_details")
    if prompt_details is not None:
        if not isinstance(prompt_details, Mapping):
            raise LocalProviderProtocolError(
                "Ollama response usage.prompt_tokens_details is malformed: expected an object"
            )
        if prompt_details.get("cached_tokens") is not None:
            if not _is_non_negative_int(prompt_details.get("cached_tokens")):
                raise LocalProviderProtocolError(
                    "Ollama response usage.prompt_tokens_details.cached_tokens is malformed: "
                    f"expected a non-negative integer, got {prompt_details.get('cached_tokens')!r}"
                )
            raw_cached = int(prompt_details["cached_tokens"])
    # cached_tokens is a subset of input tokens; clamp to keep the contract sane.
    cached = min(raw_cached, int(prompt))

    reasoning = 0
    completion_details = raw_usage.get("completion_tokens_details")
    if isinstance(completion_details, Mapping) and completion_details.get("reasoning_tokens") is not None:
        value = completion_details.get("reasoning_tokens")
        if _is_non_negative_int(value):
            reasoning = int(value)

    usage = {
        "input_tokens": int(prompt),
        "output_tokens": int(completion),
        "total_tokens": total,
        "cached_tokens": cached,
        "reasoning_tokens": reasoning,
    }
    detail: dict[str, Any] = {
        "source": "ollama_openai_usage",
        "endpoint": endpoint,
        "streaming": streaming,
        "prompt_tokens": int(prompt),
        "completion_tokens": int(completion),
        "total_tokens": total,
        "cached_tokens": cached,
        "raw_cached_tokens": raw_cached,
        "reasoning_tokens": reasoning,
        "raw_usage_keys": sorted(str(k) for k in raw_usage.keys()),
        "note": "Provider-reported token usage from Ollama /v1/chat/completions (real counts, not estimated)",
    }
    if total_raw is not None and int(total_raw) != int(prompt) + int(completion):
        detail["provider_total_tokens"] = int(total_raw)
        detail["total_tokens_note"] = "provider total_tokens differs from prompt_tokens + completion_tokens; provider value kept"
    return usage, TOKEN_USAGE_SOURCE_PROVIDER, detail


# ---------------------------------------------------------------------------
# Result / chunk types
# ---------------------------------------------------------------------------


@dataclass
class StreamChunk:
    """One ordered content delta received from the SSE stream."""

    index: int
    text: str
    cumulative_chars: int
    elapsed_ms: float
    time_to_first_chunk_ms: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "text": self.text,
            "cumulative_chars": self.cumulative_chars,
            "elapsed_ms": self.elapsed_ms,
            "time_to_first_chunk_ms": self.time_to_first_chunk_ms,
        }


@dataclass
class ChatResult:
    """Outcome of one real (or stub) chat completion."""

    text: str
    model: str
    requested_model: str
    provider: str = PROVIDER_NAME
    token_usage: dict[str, int] = field(default_factory=dict)
    token_usage_source: str = TOKEN_USAGE_SOURCE_PROVIDER
    token_usage_detail: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None
    duration_ms: float = 0.0
    time_to_first_chunk_ms: float | None = None
    streaming: bool = False
    endpoint: str = ENDPOINT
    request_id: str | None = None
    provider_timings: dict[str, Any] | None = None
    raw_usage: dict[str, Any] | None = None
    local_inference: bool = True
    chunk_count: int = 0
    done_marker_seen: bool = False
    message_roles: list[str] = field(default_factory=list)
    message_count: int = 0

    @property
    def estimated(self) -> bool:
        return self.token_usage_source == TOKEN_USAGE_SOURCE_ESTIMATED

    def to_run_metadata(self, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Metadata to attach to the OpenSmith ``llm`` run (JSON-serializable)."""

        duration_s = self.duration_ms / 1000.0 if self.duration_ms > 0 else 0.0
        output_tokens = int(self.token_usage.get("output_tokens") or 0)
        client_tps = round(output_tokens / duration_s, 3) if duration_s > 0 and output_tokens > 0 else None
        meta: dict[str, Any] = {
            "local_inference": bool(self.local_inference),
            "real_model_inference": bool(self.local_inference),
            "provider": self.provider,
            "model": self.model,
            "requested_model": self.requested_model,
            "provider_protocol": PROVIDER_PROTOCOL,
            "endpoint": self.endpoint,
            "streaming": self.streaming,
            "token_usage_source": self.token_usage_source,
            "token_usage_detail": self.token_usage_detail,
            "duration_ms": round(self.duration_ms, 3),
            "time_to_first_chunk_ms": self.time_to_first_chunk_ms,
            "client_observed_output_tokens_per_second": client_tps,
            "finish_reason": self.finish_reason,
            "response_chars": len(self.text),
            "request_message_roles": list(self.message_roles),
            "request_message_count": self.message_count,
            "chunk_count": self.chunk_count,
            "done_marker_seen": self.done_marker_seen,
            "provider_timings": self.provider_timings,
            "request_id": self.request_id,
            "billing": LOCAL_COST_TYPE if self.local_inference else "NOT_APPLICABLE_FAULT_INJECTION_STUB",
            "cost_type": LOCAL_COST_TYPE if self.local_inference else "UNPRICED",
            "cost_note": (
                "Local Ollama inference — no cloud provider bill; backend cost_estimate is "
                "status=unpriced, cost_type=LOCAL_INFERENCE, estimated_cost=null (not $0)."
                if self.local_inference
                else "Fault-injection stub response — not real model inference; no cost applies."
            ),
        }
        if self.raw_usage is not None:
            meta["provider_usage_raw"] = self.raw_usage
        if extra:
            meta.update(dict(extra))
        return meta


# ---------------------------------------------------------------------------
# Streaming handle
# ---------------------------------------------------------------------------


class LocalStream:
    """Iterator over ordered :class:`StreamChunk` deltas.

    Iterate to consume the stream; after exhaustion ``result`` holds the final
    :class:`ChatResult` (text, token usage + source, timings).  On failure the
    raised exception is also stored on ``error``; partial text/chunks received
    before the failure remain available as ``partial_text`` / ``chunks`` and
    (for interruption/timeout) on the exception.
    """

    def __init__(
        self,
        provider: "LocalOllamaProvider",
        messages: list[dict[str, str]],
        payload: dict[str, Any],
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._provider = provider
        self.messages = messages
        self._payload = payload
        self._timeout = timeout
        self._headers = dict(headers or {})
        self.chunks: list[StreamChunk] = []
        self.partial_text = ""
        self.result: ChatResult | None = None
        self.error: LocalProviderError | None = None
        self._generator = self._iterate()

    def __iter__(self) -> "LocalStream":
        return self

    def __next__(self) -> StreamChunk:
        return next(self._generator)

    # -- internals ---------------------------------------------------------
    def _attach_partial(
        self,
        err: LocalProviderError,
        *,
        text: str,
        started: float,
        first_chunk_ms: float | None,
        include_usage: bool = True,
    ) -> LocalProviderError:
        elapsed = round((time.perf_counter() - started) * 1000.0, 3)
        err.partial_text = text  # type: ignore[attr-defined]
        err.chunks_received = len(self.chunks)  # type: ignore[attr-defined]
        err.elapsed_ms = elapsed  # type: ignore[attr-defined]
        err.time_to_first_chunk_ms = first_chunk_ms  # type: ignore[attr-defined]
        if include_usage:
            est = estimate_token_usage(self.messages, text)
            err.partial_token_usage = est["token_usage"]  # type: ignore[attr-defined]
            err.partial_token_usage_detail = est["detail"]  # type: ignore[attr-defined]
            err.token_usage_source = TOKEN_USAGE_SOURCE_ESTIMATED  # type: ignore[attr-defined]
        else:
            # No content was received: do not invent token usage for a request
            # that never produced a model response.
            err.partial_token_usage = None  # type: ignore[attr-defined]
            err.partial_token_usage_detail = None  # type: ignore[attr-defined]
            err.token_usage_source = None  # type: ignore[attr-defined]
        err.details.update(
            {
                "partial_text_chars": len(text),
                "chunks_received": len(self.chunks),
                "elapsed_ms": elapsed,
                "time_to_first_chunk_ms": first_chunk_ms,
                "token_usage_source": TOKEN_USAGE_SOURCE_ESTIMATED if include_usage else None,
            }
        )
        return err

    def _iterate(self) -> Iterator[StreamChunk]:
        provider = self._provider
        started = time.perf_counter()
        first_content_ms: float | None = None
        parts: list[str] = []
        finish_reason: str | None = None
        done_marker = False
        usage_raw: Any = None
        timings: dict[str, Any] | None = None
        returned_model = provider.model
        request_id: str | None = None
        event_count = 0
        non_sse_lines: list[str] = []
        content_type: str | None = None
        try:
            with provider._client.stream(
                "POST",
                ENDPOINT,
                json=self._payload,
                timeout=provider._timeout(self._timeout),
                headers=self._headers,
            ) as resp:
                content_type = resp.headers.get("content-type")
                if resp.status_code != 200:
                    body_text = resp.read().decode("utf-8", errors="replace")[:400]
                    raise provider._http_error(resp.status_code, body_text, content_type=content_type)
                for raw_line in resp.iter_lines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    if line.startswith(":"):
                        continue  # SSE comment / keep-alive
                    if line.startswith("data:"):
                        data = line[5:].strip()
                    elif line.startswith(("event:", "id:", "retry:")):
                        continue
                    elif line.startswith("{"):
                        data = line  # tolerate NDJSON from an OpenAI-compatible proxy
                    else:
                        if len(non_sse_lines) < 3:
                            non_sse_lines.append(line[:200])
                        continue
                    if not data:
                        continue
                    if data == "[DONE]":
                        done_marker = True
                        continue
                    try:
                        obj = json.loads(data)
                    except (ValueError, TypeError) as exc:
                        raise LocalProviderProtocolError(
                            "Ollama sent a malformed SSE JSON event: "
                            f"{data[:200]!r} (content-type={content_type})"
                        ) from exc
                    if not isinstance(obj, Mapping):
                        raise LocalProviderProtocolError(
                            "Ollama sent an SSE event that is not a JSON object"
                        )
                    if obj.get("error") is not None:
                        raise LocalProviderProtocolError(
                            f"Ollama stream reported an error: {str(obj.get('error'))[:300]}"
                        )
                    event_count += 1
                    if isinstance(obj.get("model"), str) and obj["model"].strip():
                        returned_model = obj["model"]
                    if isinstance(obj.get("id"), str) and obj["id"].strip():
                        request_id = obj["id"]
                    if obj.get("usage") is not None:
                        usage_raw = obj.get("usage")
                    if isinstance(obj.get("timings"), Mapping):
                        timings = dict(obj["timings"])
                    choices = obj.get("choices")
                    if choices is None:
                        choices = []
                    if not isinstance(choices, list):
                        raise LocalProviderProtocolError(
                            "Ollama SSE 'choices' field is malformed: expected a list"
                        )
                    for choice in choices:
                        if not isinstance(choice, Mapping):
                            raise LocalProviderProtocolError(
                                "Ollama SSE choice is malformed: expected an object"
                            )
                        delta = choice.get("delta") or {}
                        if not isinstance(delta, Mapping):
                            raise LocalProviderProtocolError(
                                "Ollama SSE choice.delta is malformed: expected an object"
                            )
                        content = delta.get("content")
                        if content is not None and not isinstance(content, str):
                            raise LocalProviderProtocolError(
                                "Ollama SSE delta.content is malformed: expected a string, "
                                f"got {type(content).__name__}"
                            )
                        if content:
                            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
                            if first_content_ms is None:
                                first_content_ms = elapsed
                            parts.append(content)
                            cumulative = sum(len(p) for p in parts)
                            chunk = StreamChunk(
                                index=len(self.chunks),
                                text=content,
                                cumulative_chars=cumulative,
                                elapsed_ms=elapsed,
                                time_to_first_chunk_ms=first_content_ms,
                            )
                            self.chunks.append(chunk)
                            self.partial_text = "".join(parts)
                            yield chunk
                        fr = choice.get("finish_reason")
                        if fr is not None:
                            finish_reason = str(fr)
            # -- stream closed ------------------------------------------------
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            text = "".join(parts)
            if event_count == 0:
                raise LocalProviderProtocolError(
                    "Ollama returned HTTP 200 but no parseable SSE events "
                    f"(content-type={content_type}; non-SSE sample={non_sse_lines[:2]!r})"
                )
            if finish_reason is None and not done_marker:
                err = LocalProviderStreamInterruptedError(
                    "Ollama stream ended before completion: neither finish_reason nor [DONE] "
                    f"was received ({len(self.chunks)} content chunk(s), {len(text)} char(s), "
                    f"{elapsed:.1f} ms)",
                    partial_text=text,
                    chunks_received=len(self.chunks),
                    elapsed_ms=elapsed,
                    time_to_first_chunk_ms=first_content_ms,
                )
                self.error = self._attach_partial(
                    err, text=text, started=started, first_chunk_ms=first_content_ms
                )  # type: ignore[assignment]
                raise self.error
            token_usage, source, detail = resolve_usage(
                usage_raw, self.messages, text, streaming=True, endpoint=ENDPOINT
            )
            self.result = ChatResult(
                text=text,
                model=returned_model,
                requested_model=provider.model,
                provider=provider.provider_name,
                token_usage=token_usage,
                token_usage_source=source,
                token_usage_detail=detail,
                finish_reason=finish_reason,
                duration_ms=elapsed,
                time_to_first_chunk_ms=first_content_ms,
                streaming=True,
                endpoint=ENDPOINT,
                request_id=request_id,
                provider_timings=timings,
                raw_usage=dict(usage_raw) if isinstance(usage_raw, Mapping) else None,
                local_inference=provider.local_inference,
                chunk_count=len(self.chunks),
                done_marker_seen=done_marker,
                message_roles=[m["role"] for m in self.messages],
                message_count=len(self.messages),
            )
            return
        except LocalProviderError as exc:
            if self.error is None:
                self.error = exc
            raise
        except httpx.ConnectTimeout as exc:
            # TCP connect never completed: the service is unreachable (on some
            # hosts a closed localhost port drops packets instead of refusing).
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            err = LocalProviderUnavailableError(
                "Could not connect to local Ollama at "
                f"{provider.base_url}{ENDPOINT} within {self._timeout}s ({type(exc).__name__}); "
                "the service appears unreachable. Is Ollama running (e.g. 'ollama serve')?",
                details={"elapsed_ms": elapsed, "timeout_s": self._timeout, "connect_timeout": True},
            )
            self.error = err
            raise err from exc
        except httpx.TimeoutException as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            text = "".join(parts)
            err = LocalProviderTimeoutError(
                f"Ollama stream timed out after {self._timeout}s at {provider.base_url}{ENDPOINT} "
                f"({type(exc).__name__}; {len(self.chunks)} content chunk(s), {len(text)} char(s) received)",
                details={"timeout_s": self._timeout, "elapsed_ms": elapsed},
            )
            self.error = self._attach_partial(
                err,
                text=text,
                started=started,
                first_chunk_ms=first_content_ms,
                include_usage=bool(self.chunks or text),
            )  # type: ignore[assignment]
            raise self.error from exc
        except httpx.ConnectError as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            err = LocalProviderUnavailableError(
                "Cannot reach local Ollama at "
                f"{provider.base_url}{ENDPOINT}: {type(exc).__name__}: {exc}. "
                "Is the Ollama service running (e.g. 'ollama serve')?",
                details={"elapsed_ms": elapsed, "timeout_s": self._timeout},
            )
            self.error = err
            raise err from exc
        except httpx.TransportError as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            text = "".join(parts)
            if self.chunks or event_count > 0:
                err = LocalProviderStreamInterruptedError(
                    "Ollama stream interrupted mid-response: "
                    f"{type(exc).__name__}: {exc} ({len(self.chunks)} content chunk(s), "
                    f"{len(text)} char(s), {elapsed:.1f} ms)",
                    partial_text=text,
                    chunks_received=len(self.chunks),
                    elapsed_ms=elapsed,
                    time_to_first_chunk_ms=first_content_ms,
                    details={"transport_error": type(exc).__name__},
                )
                self.error = self._attach_partial(
                    err, text=text, started=started, first_chunk_ms=first_content_ms
                )  # type: ignore[assignment]
            else:
                self.error = LocalProviderUnavailableError(
                    "Local Ollama stream failed before any data was received at "
                    f"{provider.base_url}{ENDPOINT}: {type(exc).__name__}: {exc}",
                    details={"elapsed_ms": elapsed, "timeout_s": self._timeout},
                )
            raise self.error from exc
        except httpx.HTTPError as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            self.error = LocalProviderUnavailableError(
                f"Local Ollama stream request failed at {provider.base_url}{ENDPOINT}: "
                f"{type(exc).__name__}: {exc}",
                details={"elapsed_ms": elapsed},
            )
            raise self.error from exc


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


class LocalOllamaProvider:
    """OpenAI-compatible client for a real local Ollama server.

    Parameters
    ----------
    base_url:
        Ollama origin, default ``OLLAMA_BASE_URL`` or ``http://127.0.0.1:11434``.
    model:
        Actual installed model tag: ``qwen2.5:7b`` (primary) or
        ``llama3.1:8b`` (secondary).  No model is ever downloaded.
    timeout:
        Per-call timeout in seconds (connect/read/write/pool).  Default 120.
    transport:
        Optional ``httpx.BaseTransport`` for offline unit tests.
    provider_name / local_inference:
        Always ``"ollama"`` / ``True`` for real inference.  The fault-injection
        harness passes a distinct provider name and ``local_inference=False``
        when pointing at the controlled stub server.
    extra_headers:
        Optional headers (the stub fault harness sends ``X-Stub-Scenario``).
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
        provider_name: str = PROVIDER_NAME,
        local_inference: bool = True,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        raw_base = base_url or os.environ.get("OLLAMA_BASE_URL") or DEFAULT_BASE_URL
        raw_model = model or os.environ.get("OLLAMA_MODEL") or DEFAULT_MODEL
        env_timeout = os.environ.get("OLLAMA_TIMEOUT")
        if timeout is None:
            try:
                timeout = float(env_timeout) if env_timeout else DEFAULT_TIMEOUT_S
            except ValueError:
                timeout = DEFAULT_TIMEOUT_S
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise LocalProviderConfigError("timeout must be a positive number of seconds")
        if not isinstance(raw_base, str) or not raw_base.strip():
            raise LocalProviderConfigError("base_url must be a non-empty http(s) URL")
        self.base_url = raw_base.strip().rstrip("/")
        self.model = str(raw_model).strip()
        if not self.model:
            raise LocalProviderConfigError("model must be a non-empty Ollama model tag")
        self.timeout = float(timeout)
        self.provider_name = provider_name
        self.local_inference = bool(local_inference)
        self.extra_headers = dict(extra_headers or {})
        self._owns_client = True
        try:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=httpx.Timeout(self.timeout),
                transport=transport,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "opensmith-local-model-example/0.1.1",
                },
            )
        except Exception as exc:  # invalid URL scheme/host
            raise LocalProviderConfigError(f"invalid Ollama base_url {self.base_url!r}: {exc}") from exc

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "LocalOllamaProvider":
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        self.close()
        return False

    # -- payload / helpers -------------------------------------------------
    def _timeout(self, override: float | None) -> httpx.Timeout:
        if override is None:
            return httpx.Timeout(self.timeout)
        if isinstance(override, bool) or not isinstance(override, (int, float)) or override <= 0:
            raise LocalProviderConfigError("timeout must be a positive number of seconds")
        return httpx.Timeout(float(override))

    def _headers(self) -> dict[str, str]:
        return dict(self.extra_headers)

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        temperature: float | None,
        max_tokens: int | None,
        top_p: float | None,
        seed: int | None,
        extra_body: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "stream": stream}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
                raise LocalProviderConfigError("max_tokens must be a positive integer")
            payload["max_tokens"] = max_tokens
        if top_p is not None:
            payload["top_p"] = top_p
        if seed is not None:
            payload["seed"] = seed
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if extra_body:
            if not isinstance(extra_body, Mapping):
                raise LocalProviderConfigError("extra_body must be a mapping")
            payload.update(dict(extra_body))
        return payload

    def _http_error(
        self,
        status_code: int,
        body_text: str,
        *,
        content_type: str | None = None,
    ) -> LocalProviderHTTPError:
        snippet = (body_text or "")[:400].replace("\n", " ").strip()
        detail = snippet
        try:
            parsed = json.loads(body_text)
            if isinstance(parsed, Mapping) and parsed.get("error") is not None:
                detail = str(parsed.get("error"))[:400]
        except (ValueError, TypeError):
            pass
        message = f"Ollama endpoint {ENDPOINT} returned HTTP {status_code}"
        if detail:
            message += f": {detail}"
        return LocalProviderHTTPError(
            message,
            status_code=status_code,
            details={"status_code": status_code, "body_snippet": snippet[:200], "content_type": content_type},
        )

    # -- public API --------------------------------------------------------
    def chat(
        self,
        messages: Sequence[Mapping[str, Any]] | None = None,
        *,
        system: str | None = None,
        temperature: float | None = 0.2,
        max_tokens: int | None = 256,
        top_p: float | None = None,
        seed: int | None = None,
        timeout: float | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> ChatResult:
        """Non-streaming ``POST /v1/chat/completions`` call against real Ollama."""

        msgs = normalize_messages(messages, system=system)
        payload = self._build_payload(
            msgs,
            stream=False,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            seed=seed,
            extra_body=extra_body,
        )
        started = time.perf_counter()
        try:
            resp = self._client.post(
                ENDPOINT, json=payload, timeout=self._timeout(timeout), headers=self._headers()
            )
        except httpx.ConnectTimeout as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            raise LocalProviderUnavailableError(
                "Could not connect to local Ollama at "
                f"{self.base_url}{ENDPOINT} within {timeout or self.timeout}s ({type(exc).__name__}); "
                "the service appears unreachable. Is Ollama running (e.g. 'ollama serve')?",
                details={"elapsed_ms": elapsed, "timeout_s": timeout or self.timeout, "connect_timeout": True},
            ) from exc
        except httpx.TimeoutException as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            raise LocalProviderTimeoutError(
                f"Ollama request timed out after {timeout or self.timeout}s at "
                f"{self.base_url}{ENDPOINT} ({type(exc).__name__})",
                details={"timeout_s": timeout or self.timeout, "elapsed_ms": elapsed},
            ) from exc
        except httpx.ConnectError as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            raise LocalProviderUnavailableError(
                "Cannot reach local Ollama at "
                f"{self.base_url}{ENDPOINT}: {type(exc).__name__}: {exc}. "
                "Is the Ollama service running (e.g. 'ollama serve')?",
                details={"elapsed_ms": elapsed, "timeout_s": timeout or self.timeout},
            ) from exc
        except httpx.HTTPError as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 3)
            raise LocalProviderUnavailableError(
                f"Local Ollama request failed at {self.base_url}{ENDPOINT}: "
                f"{type(exc).__name__}: {exc}",
                details={"elapsed_ms": elapsed, "timeout_s": timeout or self.timeout},
            ) from exc
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        content_type = resp.headers.get("content-type")
        if resp.status_code != 200:
            raise self._http_error(resp.status_code, resp.text, content_type=content_type)
        try:
            body = resp.json()
        except ValueError as exc:
            raise LocalProviderProtocolError(
                f"Ollama returned a non-JSON response (HTTP {resp.status_code}, "
                f"content-type={content_type}): {resp.text[:200]!r}"
            ) from exc
        if not isinstance(body, Mapping):
            raise LocalProviderProtocolError(
                f"Ollama response JSON is malformed: expected an object, got {type(body).__name__}"
            )
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LocalProviderProtocolError(
                "Ollama response is malformed: 'choices' is missing/empty or not a list"
            )
        choice = choices[0]
        if not isinstance(choice, Mapping):
            raise LocalProviderProtocolError("Ollama response is malformed: choices[0] is not an object")
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise LocalProviderProtocolError(
                "Ollama response is malformed: choices[0].message is missing or not an object"
            )
        content = message.get("content")
        if not isinstance(content, str):
            raise LocalProviderProtocolError(
                "Ollama response is malformed: choices[0].message.content is missing or "
                f"not a string (got {type(content).__name__})"
            )
        finish_reason = choice.get("finish_reason")
        returned_model = body.get("model")
        if not isinstance(returned_model, str) or not returned_model.strip():
            returned_model = self.model
        request_id = body.get("id") if isinstance(body.get("id"), str) else resp.headers.get("x-request-id")
        usage_raw = body.get("usage")
        token_usage, source, detail = resolve_usage(
            usage_raw, msgs, content, streaming=False, endpoint=ENDPOINT
        )
        timings = body.get("timings")
        provider_timings = dict(timings) if isinstance(timings, Mapping) else None
        return ChatResult(
            text=content,
            model=returned_model,
            requested_model=self.model,
            provider=self.provider_name,
            token_usage=token_usage,
            token_usage_source=source,
            token_usage_detail=detail,
            finish_reason=str(finish_reason) if finish_reason is not None else None,
            duration_ms=duration_ms,
            time_to_first_chunk_ms=None,
            streaming=False,
            endpoint=ENDPOINT,
            request_id=request_id,
            provider_timings=provider_timings,
            raw_usage=dict(usage_raw) if isinstance(usage_raw, Mapping) else None,
            local_inference=self.local_inference,
            chunk_count=0,
            done_marker_seen=False,
            message_roles=[m["role"] for m in msgs],
            message_count=len(msgs),
        )

    def stream_chat(
        self,
        messages: Sequence[Mapping[str, Any]] | None = None,
        *,
        system: str | None = None,
        temperature: float | None = 0.2,
        max_tokens: int | None = 256,
        top_p: float | None = None,
        seed: int | None = None,
        timeout: float | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> LocalStream:
        """Streaming ``POST /v1/chat/completions`` call (``stream_options.include_usage``).

        Returns a :class:`LocalStream` iterator; iterate it for ordered
        :class:`StreamChunk` deltas and read ``stream.result`` afterwards.
        """

        msgs = normalize_messages(messages, system=system)
        payload = self._build_payload(
            msgs,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            top_p=top_p,
            seed=seed,
            extra_body=extra_body,
        )
        return LocalStream(
            self,
            msgs,
            payload,
            timeout=float(self.timeout if timeout is None else timeout),
            headers=self._headers(),
        )

    # -- runtime discovery (no inference, no downloads) --------------------
    def get_runtime_info(self, *, timeout: float = 15.0) -> dict[str, Any]:
        """Read-only Ollama runtime metadata: version, installed models, loaded models."""

        info: dict[str, Any] = {"base_url": self.base_url, "provider": self.provider_name}
        for name, path in (("version", "/api/version"), ("tags", "/api/tags"), ("ps", "/api/ps")):
            try:
                resp = self._client.get(path, timeout=httpx.Timeout(timeout))
                info[name] = resp.json() if resp.status_code == 200 else {"http_status": resp.status_code}
            except Exception as exc:  # discovery is best-effort
                info[name] = {"error": f"{type(exc).__name__}: {exc}"}
        return info


__all__ = [
    "ALLOWED_ROLES",
    "ChatResult",
    "DEFAULT_BASE_URL",
    "DEFAULT_CHARS_PER_TOKEN",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_S",
    "ENDPOINT",
    "LOCAL_COST_TYPE",
    "LocalOllamaProvider",
    "LocalProviderConfigError",
    "LocalProviderError",
    "LocalProviderHTTPError",
    "LocalProviderProtocolError",
    "LocalProviderStreamInterruptedError",
    "LocalProviderTimeoutError",
    "LocalProviderUnavailableError",
    "LocalStream",
    "PROVIDER_NAME",
    "PROVIDER_PROTOCOL",
    "SECONDARY_MODEL",
    "StreamChunk",
    "TOKEN_USAGE_SOURCE_ESTIMATED",
    "TOKEN_USAGE_SOURCE_PROVIDER",
    "estimate_token_usage",
    "estimate_tokens_for_text",
    "normalize_messages",
    "resolve_usage",
]
