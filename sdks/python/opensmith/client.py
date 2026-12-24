"""OpenSmith Python SDK client.

Wire protocol: ``data_format_version: "1"`` as specified in docs/API.md.
The SDK buffers run events (create / update / end), reports them in batches on
a bounded queue from a background thread, and retries retryable failures with
exponential backoff + jitter.
"""

from __future__ import annotations

import atexit
import contextvars
import json
import math
import os
import random
import re
import threading
import time
import traceback as traceback_module
import uuid
import weakref
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Callable

import httpx

from ._version import DATA_FORMAT_VERSION, SDK_NAME, __version__
from .errors import (
    OpenSmithAPIError,
    OpenSmithBufferFullError,
    OpenSmithConfigError,
    OpenSmithError,
    OpenSmithNetworkError,
    OpenSmithRetryExhaustedError,
    OpenSmithSerializationError,
    OpenSmithTimeoutError,
)

__all__ = [
    "OpenSmith",
    "Run",
    "Trace",
    "use_client",
    "get_client",
    "trace",
    "run",
    "feedback",
]

# ---------------------------------------------------------------------------
# Protocol constants (kept in sync with sdks/typescript/src/constants.ts)
# ---------------------------------------------------------------------------

RUN_TYPES = frozenset({"llm", "tool", "agent", "chain", "retriever", "embedding", "reranker", "custom"})
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
ALL_STATUSES = frozenset({"pending", "running"}) | TERMINAL_STATUSES
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "cached_tokens", "reasoning_tokens")
FEEDBACK_SOURCES = frozenset({"user", "human", "programmatic"})
FEEDBACK_KEY_DEFAULT = "quality"

#: Error codes inside a per-event rejection that the SDK treats as retryable
#: (bounded by ``max_retries``). Everything else is terminal for that event.
RETRYABLE_EVENT_CODES = frozenset(
    {
        "retryable",
        "retry_later",
        "internal_error",
        "server_error",
        "service_unavailable",
        "unavailable",
        "temporarily_unavailable",
        "database_unavailable",
        "not_ready",
        "rate_limited",
        "too_many_requests",
        "timeout",
        "request_timeout",
        "429",
        "500",
        "502",
        "503",
        "504",
    }
)

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

DEFAULT_BASE_URL = "http://localhost:18080"
DEFAULT_TIMEOUT = 10.0
DEFAULT_BATCH_SIZE = 100
MAX_BATCH_SIZE = 500
DEFAULT_FLUSH_INTERVAL = 1.0
DEFAULT_MAX_BUFFER_SIZE = 2000
DEFAULT_MAX_RETRIES = 5
DEFAULT_RETRY_BASE_DELAY = 0.25
DEFAULT_FEEDBACK_NOT_FOUND_RETRIES = 4  # total 5 attempts; bounded wait for the Worker to persist the run
MAX_BACKOFF_SECONDS = 60.0
MAX_RETRY_AFTER_SECONDS = 60.0


class _Unset:
    """Sentinel so ``None`` can be passed explicitly for nullable options."""

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return "<UNSET>"


_UNSET = _Unset()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _new_hex_id() -> str:
    """32 lowercase hex characters (16 random bytes / UUIDv4 without dashes)."""
    return uuid.uuid4().hex


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _iso_or_now(value: Any) -> str:
    if value is None:
        return _now_iso()
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, str):
        return value
    raise OpenSmithConfigError(f"Timestamp must be an ISO-8601 string or datetime, got {type(value).__name__}")


def _json_default(value: Any) -> Any:
    """Lenient JSON encoder for common Python values (no external deps)."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return list(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _capture_exception(exc: BaseException) -> dict[str, Any]:
    error: dict[str, Any] = {
        "type": type(exc).__name__,
        "message": str(exc),
        "stack": "".join(traceback_module.format_exception(type(exc), exc, exc.__traceback__)),
    }
    code = getattr(exc, "code", None)
    if isinstance(code, (str, int)) and not isinstance(code, bool):
        error["code"] = code
    return error


def _validate_trace_id(value: str) -> str:
    if not isinstance(value, str) or not _TRACE_ID_RE.match(value):
        raise OpenSmithConfigError("trace_id must be 32 lowercase hexadecimal characters")
    return value


def _validate_run_id(value: str) -> str:
    if not isinstance(value, str) or not _RUN_ID_RE.match(value):
        raise OpenSmithConfigError("run_id must be 8-64 characters from [A-Za-z0-9_-]")
    return value


def _validate_thread_id(value: str) -> str:
    if not isinstance(value, str) or not _THREAD_ID_RE.match(value):
        raise OpenSmithConfigError("thread_id must be 1-128 characters from [A-Za-z0-9_.:-]")
    return value


def _validate_run_type(value: str) -> str:
    if not isinstance(value, str) or value not in RUN_TYPES:
        raise OpenSmithConfigError(f"run_type must be one of {sorted(RUN_TYPES)}, got {value!r}")
    return value


def _validate_name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OpenSmithConfigError("name must be a non-empty string")
    return value


def _validate_status(value: str, *, terminal_only: bool = False) -> str:
    allowed = TERMINAL_STATUSES if terminal_only else ALL_STATUSES
    if not isinstance(value, str) or value not in allowed:
        raise OpenSmithConfigError(f"status must be one of {sorted(allowed)}, got {value!r}")
    return value


def _validate_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, (str, bytes)) or not isinstance(tags, Sequence):
        raise OpenSmithConfigError("tags must be a list of strings")
    out: list[str] = []
    for tag in tags:
        if not isinstance(tag, str):
            raise OpenSmithConfigError("tags must be a list of strings")
        out.append(tag)
    return out


def _validate_metadata(metadata: Any, *, field: str = "metadata") -> dict[str, Any]:
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise OpenSmithConfigError(f"{field} must be a mapping/dict")
    return dict(metadata)


def _validate_partial_token_usage(usage: Any) -> dict[str, int]:
    if not isinstance(usage, Mapping):
        raise OpenSmithConfigError("token_usage must be a mapping")
    unknown = [str(key) for key in usage.keys() if key not in TOKEN_FIELDS]
    if unknown:
        raise OpenSmithConfigError(
            f"Unknown token_usage field(s): {', '.join(sorted(unknown))}; allowed: {', '.join(TOKEN_FIELDS)}"
        )
    clean: dict[str, int] = {}
    for key, value in usage.items():
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise OpenSmithConfigError(f"token_usage.{key} must be a non-negative integer")
        if value < 0:
            raise OpenSmithConfigError(f"token_usage.{key} must be a non-negative integer")
        clean[key] = value
    return clean


def _normalize_token_usage(partial: Mapping[str, int]) -> dict[str, int]:
    result = {key: 0 for key in TOKEN_FIELDS}
    result.update(partial)
    if "total_tokens" not in partial or partial.get("total_tokens") is None:
        result["total_tokens"] = result["input_tokens"] + result["output_tokens"]
    return result


def _normalize_event(item: Any, *, allow_missing_id: bool = True) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise OpenSmithConfigError("each event must be a mapping with a name")
    name = item.get("name")
    _validate_name(name)
    event_id = item.get("event_id")
    if event_id is None:
        if not allow_missing_id:
            raise OpenSmithConfigError("event_id is required")
        event_id = _new_uuid()
    elif not isinstance(event_id, str) or not event_id:
        raise OpenSmithConfigError("event_id must be a non-empty string")
    attributes = item.get("attributes")
    if attributes is not None and not isinstance(attributes, Mapping):
        raise OpenSmithConfigError("event attributes must be a mapping")
    return {
        "event_id": event_id,
        "name": name,
        "time": _iso_or_now(item.get("time")),
        "attributes": dict(attributes) if attributes is not None else {},
    }


def _normalize_events(events: Any) -> list[dict[str, Any]]:
    if events is None:
        return []
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Sequence):
        raise OpenSmithConfigError("events must be a list of event objects")
    return [_normalize_event(item) for item in events]


def _event_run_id(event: Mapping[str, Any]) -> str | None:
    op = event.get("op")
    if op == "create":
        run = event.get("run")
        if isinstance(run, Mapping):
            value = run.get("id")
            return value if isinstance(value, str) else None
        return None
    value = event.get("run_id")
    return value if isinstance(value, str) else None


def _is_retryable_event_code(code: Any) -> bool:
    if not isinstance(code, str):
        return False
    normalized = code.strip().lower()
    return normalized in RETRYABLE_EVENT_CODES or normalized.startswith("retry")


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        if math.isnan(seconds) or math.isinf(seconds):
            return None
        return max(0.0, min(seconds, MAX_RETRY_AFTER_SECONDS))
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(text)
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        delta = (when - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, min(delta, MAX_RETRY_AFTER_SECONDS))
    except Exception:
        return None


def _normalize_base_url(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise OpenSmithConfigError("base_url must be a non-empty http(s) URL")
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise OpenSmithConfigError("base_url must be an absolute http(s) URL (for example http://localhost:18080)")
    path = parts.path.rstrip("/")
    if not path.endswith("/api/v1"):
        path = f"{path}/api/v1" if path else "/api/v1"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _normalize_feedback_response(data: Any) -> dict[str, Any]:
    """Return the server's ``{feedback, deduplicated}`` envelope (lenient)."""
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("feedback"), dict):
        out = dict(data)
        out.setdefault("deduplicated", False)
        return out
    if "id" in data and "run_id" in data:
        return {"feedback": data, "deduplicated": False}
    return data


class _BatchFailure(Exception):
    """Internal: a batch send attempt failed (retryable or terminal)."""

    def __init__(self, error: OpenSmithError, *, retryable: bool, retry_after: float | None = None) -> None:
        super().__init__(error.message)
        self.error = error
        self.retryable = retryable
        self.retry_after = retry_after


def _build_create_payload(
    *,
    run_id: str,
    trace_id: str,
    parent_run_id: str | None,
    thread_id: str | None,
    name: str,
    run_type: str,
    start_time: str,
    status: str = "running",
    end_time: str | None = None,
    inputs: Any = None,
    outputs: Any = None,
    error: Any = None,
    metadata: Mapping[str, Any] | None = None,
    tags: Sequence[str] | None = None,
    events: Sequence[Mapping[str, Any]] | None = None,
    model: str | None = None,
    provider: str | None = None,
    token_usage: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": run_id,
        "trace_id": trace_id,
        "parent_run_id": parent_run_id,
        "thread_id": thread_id,
        "name": name,
        "run_type": run_type,
        "status": status,
        "start_time": start_time,
        "inputs": {} if inputs is None else inputs,
        "outputs": {} if outputs is None else outputs,
        "metadata": _validate_metadata(metadata),
        "tags": _validate_tags(tags),
        "events": _normalize_events(events),
        "source": "sdk",
    }
    if end_time is not None:
        payload["end_time"] = end_time
    if error is not None:
        payload["error"] = error
    if model is not None:
        if not isinstance(model, str):
            raise OpenSmithConfigError("model must be a string")
        payload["model"] = model
    if provider is not None:
        if not isinstance(provider, str):
            raise OpenSmithConfigError("provider must be a string")
        payload["provider"] = provider
    if token_usage is not None:
        payload["token_usage"] = _normalize_token_usage(_validate_partial_token_usage(token_usage))
    return payload


def _validate_patch(patch: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "name",
        "status",
        "start_time",
        "end_time",
        "inputs",
        "outputs",
        "error",
        "metadata",
        "tags",
        "events",
        "model",
        "provider",
        "token_usage",
    }
    unknown = [str(key) for key in patch.keys() if key not in allowed]
    if unknown:
        raise OpenSmithConfigError(f"Unsupported update field(s): {', '.join(sorted(unknown))}")
    clean: dict[str, Any] = {}
    for key, value in patch.items():
        if key == "name":
            clean[key] = _validate_name(value)
        elif key == "status":
            clean[key] = _validate_status(value)
        elif key in ("start_time", "end_time"):
            clean[key] = _iso_or_now(value)
        elif key == "metadata":
            clean[key] = _validate_metadata(value)
        elif key == "tags":
            clean[key] = _validate_tags(value)
        elif key == "events":
            clean[key] = _normalize_events(value)
        elif key == "token_usage":
            clean[key] = value if value is None else _validate_partial_token_usage(value)
        elif key in ("model", "provider"):
            if value is not None and not isinstance(value, str):
                raise OpenSmithConfigError(f"{key} must be a string or null")
            clean[key] = value
        else:
            clean[key] = value
    return clean


def _build_end_payload(
    *,
    status: str,
    end_time: str,
    outputs: Any = _UNSET,
    error: Any = _UNSET,
    metadata: Mapping[str, Any] | None = None,
    tags: Sequence[str] | None = None,
    events: Sequence[Mapping[str, Any]] | None = None,
    model: str | None = None,
    provider: str | None = None,
    token_usage: Mapping[str, int] | None = None,
    normalize_token_usage: bool = True,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"status": status, "end_time": end_time}
    if outputs is not _UNSET:
        payload["outputs"] = outputs
    if error is not _UNSET:
        payload["error"] = error
    if metadata is not None:
        payload["metadata"] = _validate_metadata(metadata)
    if tags is not None:
        payload["tags"] = _validate_tags(tags)
    if events:
        payload["events"] = _normalize_events(events)
    if model is not None:
        payload["model"] = model
    if provider is not None:
        payload["provider"] = provider
    if token_usage is not None:
        clean_usage = _validate_partial_token_usage(token_usage)
        payload["token_usage"] = _normalize_token_usage(clean_usage) if normalize_token_usage else clean_usage
    return payload


# ---------------------------------------------------------------------------
# Context variables (auto parent linking / trace propagation)
# ---------------------------------------------------------------------------

_current_run: contextvars.ContextVar["Run | None"] = contextvars.ContextVar("opensmith_current_run", default=None)
_current_trace: contextvars.ContextVar["Trace | None"] = contextvars.ContextVar(
    "opensmith_current_trace", default=None
)
_default_client: contextvars.ContextVar["OpenSmith | None"] = contextvars.ContextVar(
    "opensmith_default_client", default=None
)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


class Run:
    """A span-like unit of work. Use through ``client.run(...)`` / ``trace.run(...)``."""

    def __init__(
        self,
        client: "OpenSmith",
        *,
        id: str,
        trace_id: str,
        parent_run_id: str | None,
        thread_id: str | None,
        name: str,
        run_type: str,
        inputs: Any = None,
        outputs: Any = None,
        metadata: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        events: Sequence[Mapping[str, Any]] | None = None,
        model: str | None = None,
        provider: str | None = None,
        token_usage: Mapping[str, int] | None = None,
        start_time: Any = None,
        trace: "Trace | None" = None,
    ) -> None:
        self._client = client
        self.id = _validate_run_id(id)
        self.trace_id = _validate_trace_id(trace_id)
        self.parent_run_id = _validate_run_id(parent_run_id) if parent_run_id is not None else None
        self.thread_id = _validate_thread_id(thread_id) if thread_id is not None else None
        self.name = _validate_name(name)
        self.run_type = _validate_run_type(run_type)
        self.status: str = "running"
        self._trace = trace

        self._inputs: Any = {} if inputs is None else inputs
        self._outputs: Any = {} if outputs is None else outputs
        self._metadata: dict[str, Any] = _validate_metadata(metadata)
        self._tags: list[str] = _validate_tags(tags)
        self._events: list[dict[str, Any]] = _normalize_events(events)
        self._token_usage: dict[str, int] = (
            _validate_partial_token_usage(token_usage) if token_usage is not None else {}
        )
        if token_usage is None:
            self._token_usage = {}
            self._has_token_usage = False
        else:
            self._has_token_usage = True
        self._model: str | None = model
        self._provider: str | None = provider
        self._error: Any = None

        self._start_iso: str | None = None if start_time is None else _iso_or_now(start_time)
        self._started_at: str | None = None
        self._ended_at: str | None = None
        self._start_perf: float | None = None
        self._duration_ms: float | None = None
        self._started = False
        self._ended = False
        self._run_token: contextvars.Token["Run | None"] | None = None
        self._pending_status: str | None = None
        self._end_event_id: str | None = None

    # -- public read-only-ish attributes -----------------------------------
    @property
    def started_at(self) -> str | None:
        return self._started_at

    @property
    def ended_at(self) -> str | None:
        return self._ended_at

    @property
    def duration_ms(self) -> float | None:
        if self._ended:
            return self._duration_ms
        if self._started and self._start_perf is not None:
            return round((time.perf_counter() - self._start_perf) * 1000.0, 3)
        return None

    @property
    def error(self) -> Any:
        return self._error

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"Run(id={self.id!r}, name={self.name!r}, run_type={self.run_type!r}, "
            f"status={self.status!r}, trace_id={self.trace_id!r})"
        )

    # -- context manager ---------------------------------------------------
    def __enter__(self) -> "Run":
        if self._started:
            raise OpenSmithError("Run context has already been entered")
        self._started = True
        self._start_perf = time.perf_counter()
        self._started_at = self._start_iso or _now_iso()
        self._start_iso = self._started_at
        create = self._build_create()
        self._run_token = _current_run.set(self)
        try:
            self._enqueue("create", run=create)
        except BaseException:
            _current_run.reset(self._run_token)
            self._run_token = None
            raise
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        try:
            if self._started and not self._ended:
                self._finalize(exc)
        finally:
            if self._run_token is not None:
                _current_run.reset(self._run_token)
                self._run_token = None
        # Never suppress exceptions: standard re-raise behaviour.
        return False

    # -- helpers -----------------------------------------------------------
    def _enqueue(self, op: str, **fields: Any) -> str:
        event_id = _new_uuid()
        self._client._enqueue({"op": op, "event_id": event_id, **fields})
        return event_id

    def _ensure_open(self) -> None:
        if self._ended:
            raise OpenSmithError("Run has already ended")
        if not self._started:
            raise OpenSmithError("Run has not been started yet; use it as a context manager")

    def _build_create(self) -> dict[str, Any]:
        return _build_create_payload(
            run_id=self.id,
            trace_id=self.trace_id,
            parent_run_id=self.parent_run_id,
            thread_id=self.thread_id,
            name=self.name,
            run_type=self.run_type,
            start_time=self._start_iso or _now_iso(),
            status="running",
            inputs=self._inputs,
            outputs=self._outputs,
            metadata=self._metadata,
            tags=self._tags,
            events=self._events,
            model=self._model,
            provider=self._provider,
            token_usage=self._token_usage if self._has_token_usage else None,
        )

    def _build_end(self, status: str, error: Any) -> dict[str, Any]:
        end = _build_end_payload(
            status=status,
            end_time=self._ended_at or _now_iso(),
            outputs=self._outputs,
            metadata=self._metadata or None,
            tags=self._tags,
            events=self._events,
            model=self._model,
            provider=self._provider,
            token_usage=self._token_usage if self._has_token_usage else None,
        )
        if error is not None:
            end["error"] = error
        return end

    def _finalize(self, exc: BaseException | None) -> None:
        if self._ended or not self._started:
            return
        if exc is not None:
            status = "failed"
            error: Any = _capture_exception(exc)
            self._error = error
        else:
            if self._pending_status in TERMINAL_STATUSES:
                status = self._pending_status
            else:
                status = "succeeded"
            error = self._error
        self._ended_at = _now_iso()
        if self._start_perf is not None:
            self._duration_ms = round(max(0.0, (time.perf_counter() - self._start_perf) * 1000.0), 3)
        self.status = status
        end = self._build_end(status, error)
        self._ended = True
        self._end_event_id = self._enqueue("end", run_id=self.id, end=end)

    # -- mutators (buffered locally, sent in the end event) ----------------
    def set_inputs(self, inputs: Any) -> "Run":
        """Replace the inputs snapshot. Sent immediately as an update (end cannot carry inputs)."""
        self._ensure_open()
        self._inputs = inputs
        self._enqueue("update", run_id=self.id, patch={"inputs": inputs})
        return self

    def set_outputs(self, outputs: Any) -> "Run":
        self._ensure_open()
        self._outputs = outputs
        return self

    def set_metadata(self, metadata: Mapping[str, Any]) -> "Run":
        """Shallow-merge metadata keys into the run's metadata snapshot."""
        self._ensure_open()
        self._metadata.update(_validate_metadata(metadata))
        return self

    def add_metadata(self, key: Any, value: Any = _UNSET) -> "Run":
        """Add one metadata key, or several via ``add_metadata({"k": v})``."""
        self._ensure_open()
        if isinstance(key, Mapping):
            if value is not _UNSET:
                raise OpenSmithConfigError("add_metadata accepts either a mapping or a key/value pair")
            self._metadata.update(_validate_metadata(key))
            return self
        if value is _UNSET:
            raise OpenSmithConfigError("add_metadata requires a value when a key is given")
        if not isinstance(key, str) or not key:
            raise OpenSmithConfigError("metadata key must be a non-empty string")
        self._metadata[key] = value
        return self

    def set_tags(self, tags: Sequence[str]) -> "Run":
        self._ensure_open()
        self._tags = _validate_tags(tags)
        return self

    def add_tags(self, *tags: str) -> "Run":
        self._ensure_open()
        for tag in tags:
            if not isinstance(tag, str):
                raise OpenSmithConfigError("tags must be strings")
            if tag not in self._tags:
                self._tags.append(tag)
        return self

    def set_token_usage(self, token_usage: Mapping[str, int] | None = None, **kwargs: int) -> "Run":
        """Merge token usage fields. Accepts a mapping and/or keyword arguments.

        Allowed fields: ``input_tokens``, ``output_tokens``, ``total_tokens``,
        ``cached_tokens``, ``reasoning_tokens``. ``total_tokens`` defaults to
        ``input_tokens + output_tokens`` when omitted.
        """
        self._ensure_open()
        combined: dict[str, Any] = {}
        if token_usage is not None:
            if not isinstance(token_usage, Mapping):
                raise OpenSmithConfigError("token_usage must be a mapping")
            combined.update(token_usage)
        combined.update(kwargs)
        clean = _validate_partial_token_usage(combined)
        self._token_usage.update(clean)
        self._has_token_usage = True
        return self

    def set_model(self, model: str | None, provider: str | None = _UNSET) -> "Run":  # type: ignore[assignment]
        self._ensure_open()
        if model is not None and not isinstance(model, str):
            raise OpenSmithConfigError("model must be a string or null")
        self._model = model
        if provider is not _UNSET:
            if provider is not None and not isinstance(provider, str):
                raise OpenSmithConfigError("provider must be a string or null")
            self._provider = provider
        return self

    def add_event(self, name: str, attributes: Mapping[str, Any] | None = None, time: Any = None) -> str:
        """Append an event and stream it immediately via an update op. Returns ``event_id``."""
        self._ensure_open()
        event = _normalize_event({"name": name, "attributes": attributes, "time": time})
        self._events.append(event)
        self._enqueue("update", run_id=self.id, patch={"events": [event]})
        return event["event_id"]

    def update(self, patch: Mapping[str, Any] | None = None, **fields: Any) -> str:
        """Low-level explicit update (escape hatch). Mirrors fields into the local snapshot."""
        self._ensure_open()
        combined: dict[str, Any] = {}
        if patch is not None:
            if not isinstance(patch, Mapping):
                raise OpenSmithConfigError("patch must be a mapping")
            combined.update(patch)
        combined.update(fields)
        if not combined:
            raise OpenSmithConfigError("update requires at least one field")
        clean = _validate_patch(combined)
        event_id = self._enqueue("update", run_id=self.id, patch=clean)

        # Mirror into local state so the automatic end event does not clobber it.
        if "name" in clean:
            self.name = clean["name"]
        if "status" in clean:
            if clean["status"] in TERMINAL_STATUSES:
                self._pending_status = clean["status"]
        if "inputs" in clean:
            self._inputs = clean["inputs"]
        if "outputs" in clean:
            self._outputs = clean["outputs"]
        if "metadata" in clean and clean["metadata"] is not None:
            self._metadata.update(clean["metadata"])
        if "tags" in clean:
            self._tags = list(clean["tags"])
        if "events" in clean:
            self._events.extend(clean["events"])
        if "token_usage" in clean and clean["token_usage"] is not None:
            self._token_usage.update(clean["token_usage"])
            self._has_token_usage = True
        if "model" in clean:
            self._model = clean["model"]
        if "provider" in clean:
            self._provider = clean["provider"]
        if "error" in clean:
            self._error = clean["error"]
        return event_id

    def end(
        self,
        status: str = "succeeded",
        *,
        outputs: Any = _UNSET,
        error: Any = _UNSET,
    ) -> str | None:
        """Explicitly end the run (e.g. to mark a non-exception failure). Idempotent."""
        if not self._started:
            raise OpenSmithError("Run has not been started yet; use it as a context manager")
        if self._ended:
            return None
        _validate_status(status, terminal_only=True)
        if outputs is not _UNSET:
            self._outputs = outputs
        if error is not _UNSET:
            self._error = error
        self._ended_at = _now_iso()
        if self._start_perf is not None:
            self._duration_ms = round(max(0.0, (time.perf_counter() - self._start_perf) * 1000.0), 3)
        self.status = status
        end = self._build_end(status, self._error)
        self._ended = True
        self._end_event_id = self._enqueue("end", run_id=self.id, end=end)
        return self._end_event_id

    # -- convenience -------------------------------------------------------
    def flush(self) -> None:
        self._client.flush()

    def feedback(
        self,
        key: str | None = None,
        score: float | None = None,
        comment: str | None = None,
        *,
        source: str = "programmatic",
        created_by_label: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Submit feedback for this run (separate ``POST /feedback``; synchronous)."""
        return self._client.feedback(
            self.id,
            key,
            score,
            comment,
            source=source,
            created_by_label=created_by_label,
            metadata=metadata,
            idempotency_key=idempotency_key,
        )


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------


class Trace:
    """Groups runs under one trace ID and a shared thread ID."""

    def __init__(
        self,
        client: "OpenSmith",
        name: str | None = None,
        *,
        trace_id: str | None = None,
        thread_id: str | None = None,
    ) -> None:
        self._client = client
        if name is not None and not isinstance(name, str):
            raise OpenSmithConfigError("trace name must be a string")
        self.name = name
        self.trace_id = _validate_trace_id(trace_id) if trace_id is not None else _new_hex_id()
        self.thread_id = _validate_thread_id(thread_id) if thread_id is not None else _new_uuid()
        self._entered = False
        self._trace_token: contextvars.Token["Trace | None"] | None = None
        self._run_token: contextvars.Token["Run | None"] | None = None

    @property
    def id(self) -> str:
        return self.trace_id

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"Trace(trace_id={self.trace_id!r}, thread_id={self.thread_id!r}, name={self.name!r})"

    def __enter__(self) -> "Trace":
        if self._entered:
            raise OpenSmithError("Trace context has already been entered")
        self._entered = True
        self._trace_token = _current_trace.set(self)
        # Isolate nested traces: runs in an inner trace must not parent-link to the outer run.
        self._run_token = _current_run.set(None)
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        try:
            pass
        finally:
            if self._run_token is not None:
                _current_run.reset(self._run_token)
                self._run_token = None
            if self._trace_token is not None:
                _current_trace.reset(self._trace_token)
                self._trace_token = None
            self._entered = False
        return False

    def run(self, name: str | None = None, run_type: str = "agent", **kwargs: Any) -> Run:
        """Create (but do not start) a run attached to this trace.

        Use ``with trace.run(...) as run:``. Nested runs auto-link to the run
        that is currently active in this context.
        """
        if "trace_id" in kwargs:
            raise OpenSmithConfigError("trace.run() does not accept trace_id; the trace's ID is always used")
        explicit_thread = "thread_id" in kwargs
        thread_id = kwargs.pop("thread_id") if explicit_thread else self.thread_id
        if name is None:
            name = self.name or "run"
        return self._client._make_run(
            name=name,
            run_type=run_type,
            trace_id=self.trace_id,
            thread_id=thread_id,
            trace=self,
            **kwargs,
        )

    def flush(self) -> None:
        self._client.flush()

    def feedback(
        self,
        run_id: str,
        key: str | None = None,
        score: float | None = None,
        comment: str | None = None,
        *,
        source: str = "programmatic",
        created_by_label: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        return self._client.feedback(
            run_id,
            key,
            score,
            comment,
            source=source,
            created_by_label=created_by_label,
            metadata=metadata,
            idempotency_key=idempotency_key,
        )


# ---------------------------------------------------------------------------
# OpenSmith client
# ---------------------------------------------------------------------------


class OpenSmith:
    """OpenSmith ingestion client.

    Parameters
    ----------
    base_url:
        Web origin (``http://localhost:18080``) or an already-suffixed API base
        (``http://localhost:18080/api/v1``). A trailing ``/api/v1`` is not
        duplicated. Falls back to ``OPENSMITH_BASE_URL`` when omitted.
    api_key:
        Project-scoped API key (``osm_live_...``). Falls back to
        ``OPENSMITH_API_KEY``. Never included in repr/logs/errors.
    timeout:
        Per-request timeout in seconds (default 10).
    batch_size:
        Max events per batch request (default 100, clamped to 500).
    flush_interval:
        Background flush interval in seconds (default 1.0).
    max_buffer_size:
        Max buffered events before new events are dropped (default 2000).
    max_retries:
        Max retries after the first attempt (default 5). Total attempts = 1 + max_retries.
    retry_base_delay:
        Base retry delay in seconds (default 0.25); exponential with jitter.
    enabled:
        When ``False`` the client is a safe no-op: callbacks still run, nothing is sent.
    on_error:
        Optional callback receiving typed SDK errors from background reporting
        (buffer overflow, terminal batch failures, rejected events, ...).
    transport:
        Advanced/testing: custom ``httpx.BaseTransport`` (e.g. ``httpx.MockTransport``).
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        batch_size: int = DEFAULT_BATCH_SIZE,
        flush_interval: float = DEFAULT_FLUSH_INTERVAL,
        max_buffer_size: int = DEFAULT_MAX_BUFFER_SIZE,
        max_retries: int = DEFAULT_MAX_RETRIES,
        retry_base_delay: float = DEFAULT_RETRY_BASE_DELAY,
        enabled: bool = True,
        on_error: Callable[[OpenSmithError], Any] | None = None,
        transport: httpx.BaseTransport | None = None,
        feedback_not_found_retries: int = DEFAULT_FEEDBACK_NOT_FOUND_RETRIES,
    ) -> None:
        if not isinstance(enabled, bool):
            raise OpenSmithConfigError("enabled must be a boolean")
        if on_error is not None and not callable(on_error):
            raise OpenSmithConfigError("on_error must be callable or None")

        raw_base = base_url if base_url is not None else os.environ.get("OPENSMITH_BASE_URL")
        raw_key = api_key if api_key is not None else os.environ.get("OPENSMITH_API_KEY")

        if enabled:
            if not raw_key or not isinstance(raw_key, str):
                raise OpenSmithConfigError(
                    "api_key is required when enabled=True (pass api_key=... or set OPENSMITH_API_KEY)"
                )
            if not raw_base:
                raise OpenSmithConfigError(
                    "base_url is required when enabled=True (pass base_url=... or set OPENSMITH_BASE_URL)"
                )
        else:
            raw_base = raw_base or DEFAULT_BASE_URL

        self._enabled = enabled
        self.base_url = _normalize_base_url(raw_base)  # type: ignore[arg-type]
        self._api_key = raw_key if isinstance(raw_key, str) else ""

        if isinstance(timeout, bool):
            raise OpenSmithConfigError("timeout must be a positive number of seconds")
        try:
            timeout_val = float(timeout)
        except (TypeError, ValueError) as exc:
            raise OpenSmithConfigError("timeout must be a positive number of seconds") from exc
        if not math.isfinite(timeout_val) or timeout_val <= 0:
            raise OpenSmithConfigError("timeout must be a positive number of seconds")
        self.timeout = timeout_val

        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise OpenSmithConfigError("batch_size must be an integer >= 1")
        self.batch_size = min(batch_size, MAX_BATCH_SIZE)

        if isinstance(flush_interval, bool):
            raise OpenSmithConfigError("flush_interval must be a positive number of seconds")
        try:
            flush_val = float(flush_interval)
        except (TypeError, ValueError) as exc:
            raise OpenSmithConfigError("flush_interval must be a positive number of seconds") from exc
        if not math.isfinite(flush_val) or flush_val <= 0:
            raise OpenSmithConfigError("flush_interval must be a positive number of seconds")
        self.flush_interval = flush_val

        if isinstance(max_buffer_size, bool) or not isinstance(max_buffer_size, int) or max_buffer_size < 1:
            raise OpenSmithConfigError("max_buffer_size must be an integer >= 1")
        self.max_buffer_size = max_buffer_size

        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise OpenSmithConfigError("max_retries must be an integer >= 0")
        self.max_retries = max_retries

        if isinstance(retry_base_delay, bool):
            raise OpenSmithConfigError("retry_base_delay must be a non-negative number of seconds")
        try:
            delay_val = float(retry_base_delay)
        except (TypeError, ValueError) as exc:
            raise OpenSmithConfigError("retry_base_delay must be a non-negative number of seconds") from exc
        if not math.isfinite(delay_val) or delay_val < 0:
            raise OpenSmithConfigError("retry_base_delay must be a non-negative number of seconds")
        self.retry_base_delay = delay_val

        if (
            isinstance(feedback_not_found_retries, bool)
            or not isinstance(feedback_not_found_retries, int)
            or feedback_not_found_retries < 0
        ):
            raise OpenSmithConfigError("feedback_not_found_retries must be an integer >= 0")
        self.feedback_not_found_retries = feedback_not_found_retries

        self._on_error = on_error

        # Reporting state
        self._lock = threading.RLock()
        self._send_lock = threading.RLock()
        self._shutdown_lock = threading.RLock()
        self._queue: deque[dict[str, Any]] = deque()
        self._metrics: dict[str, int] = {
            "accepted": 0,
            "rejected": 0,
            "dropped_events": 0,
            "retries": 0,
            "batches_sent": 0,
        }
        self._event_attempts: dict[str, int] = {}
        self._last_error: OpenSmithError | None = None
        self._wake = threading.Event()
        self._stop = False
        self._closed = False
        self._thread: threading.Thread | None = None
        self._atexit_cb: Callable[[], None] | None = None

        self._http: httpx.Client | None = None
        if enabled:
            self._http = httpx.Client(timeout=httpx.Timeout(self.timeout), transport=transport)
            self._register_atexit()

    # -- lifecycle / introspection -----------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"OpenSmith(base_url={self.base_url!r}, api_key='***', enabled={self._enabled}, "
            f"batch_size={self.batch_size}, flush_interval={self.flush_interval}, "
            f"max_buffer_size={self.max_buffer_size}, max_retries={self.max_retries})"
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def metrics(self) -> dict[str, int]:
        """Snapshot of delivery metrics: accepted, rejected, dropped_events, retries, batches_sent."""
        with self._lock:
            return dict(self._metrics)

    @property
    def dropped_events(self) -> int:
        with self._lock:
            return self._metrics["dropped_events"]

    @property
    def pending_events(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def last_error(self) -> OpenSmithError | None:
        with self._lock:
            return self._last_error

    @property
    def closed(self) -> bool:
        return self._closed

    # -- configuration helpers ---------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"{SDK_NAME}/{__version__}",
        }

    def _register_atexit(self) -> None:
        ref = weakref.ref(self)

        def _callback() -> None:
            client = ref()
            if client is not None:
                try:
                    client.shutdown()
                except Exception:  # never let atexit raise
                    pass

        self._atexit_cb = _callback
        atexit.register(_callback)

    def _inc(self, metric: str, amount: int = 1) -> None:
        with self._lock:
            self._metrics[metric] += amount

    def _emit_error(self, error: OpenSmithError) -> None:
        """Record ``last_error`` and invoke ``on_error`` without ever raising."""
        with self._lock:
            self._last_error = error
        callback = self._on_error
        if callback is None:
            return
        try:
            callback(error)
        except Exception:
            # A misbehaving user callback must not break reporting or leak.
            pass

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    def _backoff_delay(self, attempt: int) -> float:
        """Exponential backoff with equal jitter: base*2^attempt * U(0.5, 1.0)."""
        exponent = max(0, attempt)
        try:
            base = self.retry_base_delay * (2**exponent)
        except OverflowError:  # pragma: no cover - absurd retry settings
            base = MAX_BACKOFF_SECONDS
        capped = min(base, MAX_BACKOFF_SECONDS)
        if capped <= 0:
            return 0.0
        return capped * (0.5 + random.random() * 0.5)

    # -- public tracing API -------------------------------------------------
    def trace(
        self,
        name: str | None = None,
        *,
        trace_id: str | None = None,
        thread_id: str | None = None,
    ) -> Trace:
        """Create a :class:`Trace` context manager (groups runs + thread)."""
        return Trace(self, name=name, trace_id=trace_id, thread_id=thread_id)

    def _make_run(
        self,
        *,
        name: str,
        run_type: str = "custom",
        trace_id: str,
        thread_id: str | None,
        parent_run_id: Any = _UNSET,
        run_id: str | None = None,
        trace: Trace | None = None,
        **kwargs: Any,
    ) -> Run:
        if parent_run_id is _UNSET:
            current = _current_run.get()
            if current is not None and current.trace_id == trace_id and not current._ended:
                parent_run_id = current.id
            else:
                parent_run_id = None
        elif parent_run_id is not None:
            parent_run_id = _validate_run_id(parent_run_id)
        return Run(
            self,
            id=run_id if run_id is not None else _new_hex_id(),
            trace_id=trace_id,
            parent_run_id=parent_run_id,
            thread_id=thread_id,
            name=name,
            run_type=run_type,
            trace=trace,
            **kwargs,
        )

    def run(self, name: str, run_type: str = "custom", **kwargs: Any) -> Run:
        """Create (but do not start) a :class:`Run`. Use ``with client.run(...) as run:``.

        Inside an active trace, the run joins that trace/thread and auto-links
        its parent to the currently active run. Outside a trace, a fresh trace
        ID and thread UUID are generated for the run unless supplied.
        """
        current_trace = _current_trace.get()
        current_run = _current_run.get()

        trace_id = kwargs.pop("trace_id", None)
        if trace_id is None:
            if current_trace is not None:
                trace_id = current_trace.trace_id
            elif current_run is not None:
                trace_id = current_run.trace_id
            else:
                trace_id = _new_hex_id()
        else:
            trace_id = _validate_trace_id(trace_id)

        thread_id = kwargs.pop("thread_id", _UNSET)
        if thread_id is _UNSET:
            if current_run is not None and current_run.trace_id == trace_id:
                thread_id = current_run.thread_id
            elif current_trace is not None and current_trace.trace_id == trace_id:
                thread_id = current_trace.thread_id
            else:
                thread_id = _new_uuid()
        elif thread_id is not None:
            thread_id = _validate_thread_id(thread_id)

        owning_trace = current_trace if (current_trace is not None and current_trace.trace_id == trace_id) else None
        return self._make_run(
            name=name,
            run_type=run_type,
            trace_id=trace_id,
            thread_id=thread_id,
            trace=owning_trace,
            **kwargs,
        )

    # -- explicit lower-level lifecycle methods (queued, ordered) -----------
    def create_run(
        self,
        name: str,
        run_type: str = "custom",
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        parent_run_id: str | None = None,
        thread_id: str | None | _Unset = _UNSET,
        start_time: Any = None,
        end_time: Any = None,
        status: str = "running",
        inputs: Any = None,
        outputs: Any = None,
        error: Any = None,
        metadata: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        events: Sequence[Mapping[str, Any]] | None = None,
        model: str | None = None,
        provider: str | None = None,
        token_usage: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        """Enqueue an explicit ``create`` event; returns ``{id, trace_id, thread_id, event_id}``.

        This is a lower-level escape hatch: no context manager or automatic end
        is installed. Call :meth:`update_run` / :meth:`end_run` / :meth:`flush`.
        """
        _validate_name(name)
        _validate_run_type(run_type)
        _validate_status(status)
        rid = _validate_run_id(run_id) if run_id is not None else _new_hex_id()
        tid = _validate_trace_id(trace_id) if trace_id is not None else _new_hex_id()
        if parent_run_id is not None:
            parent_run_id = _validate_run_id(parent_run_id)
        if thread_id is _UNSET:
            thread = _new_uuid()
        elif thread_id is None:
            thread = None
        else:
            thread = _validate_thread_id(thread_id)  # type: ignore[arg-type]
        start = _iso_or_now(start_time)
        end: str | None = None
        if status in TERMINAL_STATUSES:
            end = _iso_or_now(end_time) if end_time is not None else start
        elif end_time is not None:
            end = _iso_or_now(end_time)
        payload = _build_create_payload(
            run_id=rid,
            trace_id=tid,
            parent_run_id=parent_run_id,
            thread_id=thread,
            name=name,
            run_type=run_type,
            start_time=start,
            status=status,
            end_time=end,
            inputs=inputs,
            outputs=outputs,
            error=error,
            metadata=metadata,
            tags=tags,
            events=events,
            model=model,
            provider=provider,
            token_usage=token_usage,
        )
        event_id = self._enqueue({"op": "create", "event_id": _new_uuid(), "run": payload})
        return {"id": rid, "trace_id": tid, "thread_id": thread, "event_id": event_id}

    def update_run(self, run_id: str, patch: Mapping[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
        """Enqueue an explicit ``update`` event with the given patch."""
        rid = _validate_run_id(run_id)
        combined: dict[str, Any] = {}
        if patch is not None:
            if not isinstance(patch, Mapping):
                raise OpenSmithConfigError("patch must be a mapping")
            combined.update(patch)
        combined.update(fields)
        if not combined:
            raise OpenSmithConfigError("update_run requires at least one patch field")
        clean = _validate_patch(combined)
        event_id = self._enqueue({"op": "update", "event_id": _new_uuid(), "run_id": rid, "patch": clean})
        return {"event_id": event_id, "run_id": rid}

    def end_run(
        self,
        run_id: str,
        status: str = "succeeded",
        *,
        end_time: Any = None,
        outputs: Any = _UNSET,
        error: Any = _UNSET,
        metadata: Mapping[str, Any] | None = None,
        tags: Sequence[str] | None = None,
        events: Sequence[Mapping[str, Any]] | None = None,
        model: str | None = None,
        provider: str | None = None,
        token_usage: Mapping[str, int] | None = None,
    ) -> dict[str, Any]:
        """Enqueue an explicit ``end`` event for ``run_id``."""
        rid = _validate_run_id(run_id)
        _validate_status(status, terminal_only=True)
        end = _build_end_payload(
            status=status,
            end_time=_iso_or_now(end_time),
            outputs=outputs,
            error=error,
            metadata=metadata,
            tags=tags,
            events=events,
            model=model,
            provider=provider,
            token_usage=token_usage,
            normalize_token_usage=False,
        )
        event_id = self._enqueue({"op": "end", "event_id": _new_uuid(), "run_id": rid, "end": end})
        return {"event_id": event_id, "run_id": rid, "status": status}

    # -- queueing / background reporting -----------------------------------
    def _ensure_thread_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            thread = threading.Thread(target=self._background_loop, name="opensmith-reporter", daemon=True)
            self._thread = thread
            thread.start()

    def _enqueue(self, event: dict[str, Any]) -> str:
        """Append an event to the bounded queue (or drop it). Returns the event_id."""
        event_id = str(event.get("event_id") or "")
        if not self._enabled:
            return event_id
        overflow: OpenSmithBufferFullError | None = None
        with self._lock:
            if self._closed or self._stop:
                self._metrics["dropped_events"] += 1
                return event_id
            if len(self._queue) >= self.max_buffer_size:
                self._metrics["dropped_events"] += 1
                overflow = OpenSmithBufferFullError(
                    event_id=event.get("event_id"), op=event.get("op"), capacity=self.max_buffer_size
                )
            else:
                self._queue.append(event)
                if len(self._queue) >= self.batch_size:
                    self._wake.set()
                self._ensure_thread_locked()
                return event_id
        # Buffer overflow: never block the caller; surface via on_error + last_error.
        self._emit_error(overflow)  # type: ignore[arg-type]
        return event_id

    def _background_loop(self) -> None:
        while True:
            self._wake.wait(self.flush_interval)
            with self._lock:
                self._wake.clear()
                should_stop = self._stop
            if should_stop:
                break
            try:
                with self._lock:
                    has_pending = bool(self._queue)
                if not has_pending:
                    continue
                with self._send_lock:
                    self._drain_locked()
            except Exception as exc:  # defensive: the reporter thread must never die
                self._emit_error(
                    OpenSmithError(f"Background reporter error: {type(exc).__name__}: {exc}", cause=exc)
                )

    def flush(self) -> None:
        """Synchronously drain buffered events (with retry/backoff until done or terminal).

        Safe to call concurrently with producers and the background reporter;
        in-flight batches are awaited before draining remaining events, so no
        event is sent twice.
        """
        if not self._enabled:
            return
        with self._send_lock:
            self._drain_locked()

    def shutdown(self) -> None:
        """Flush buffered events, stop the background thread, close HTTP resources.

        Idempotent and safe to call from multiple threads. After shutdown new
        events are dropped (and counted in ``dropped_events``).
        """
        if not self._enabled:
            self._closed = True
            return
        with self._shutdown_lock:
            if self._closed:
                return
            try:
                self.flush()
            finally:
                with self._lock:
                    self._closed = True
                    self._stop = True
                    self._wake.set()
                    thread = self._thread
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=10.0)
                http = self._http
                if http is not None:
                    try:
                        http.close()
                    except Exception:
                        pass
                callback = self._atexit_cb
                if callback is not None:
                    try:
                        atexit.unregister(callback)
                    except Exception:
                        pass
                    self._atexit_cb = None

    def close(self) -> None:
        self.shutdown()

    def __enter__(self) -> "OpenSmith":
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> bool:
        self.shutdown()
        return False

    # -- batch delivery internals ------------------------------------------
    def _parse_error_response(self, resp: httpx.Response) -> tuple[str | None, str, dict[str, Any] | None]:
        code: str | None = None
        message: str | None = None
        details: dict[str, Any] | None = None
        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                details = err
                raw_code = err.get("code")
                if isinstance(raw_code, str) and raw_code:
                    code = raw_code
                raw_message = err.get("message")
                if isinstance(raw_message, str) and raw_message.strip():
                    message = raw_message
        if message is None:
            text = ""
            try:
                text = (resp.text or "").strip()
            except Exception:
                text = ""
            if text:
                message = f"HTTP {resp.status_code}: {text[:300]}"
            else:
                message = f"HTTP {resp.status_code}"
        return code, message, details

    def _post_batch(self, batch_id: str, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        body = {"data_format_version": DATA_FORMAT_VERSION, "batch_id": batch_id, "events": events}
        try:
            encoded = json.dumps(
                body, ensure_ascii=False, separators=(",", ":"), default=_json_default
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError) as exc:
            raise _BatchFailure(
                OpenSmithSerializationError(
                    f"Could not serialize batch to JSON: {type(exc).__name__}: {exc}",
                    cause=exc,
                    event_ids=[str(e.get("event_id")) for e in events],
                ),
                retryable=False,
            ) from exc

        self._inc("batches_sent")
        http = self._http
        assert http is not None  # enabled clients always have an HTTP client
        try:
            resp = http.post(f"{self.base_url}/runs/batch", content=encoded, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise _BatchFailure(
                OpenSmithTimeoutError(f"Batch request timed out after {self.timeout}s", cause=exc),
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise _BatchFailure(
                OpenSmithNetworkError(f"Batch request failed: {type(exc).__name__}: {exc}", cause=exc),
                retryable=True,
            ) from exc
        except Exception as exc:
            raise _BatchFailure(
                OpenSmithNetworkError(f"Batch request failed: {type(exc).__name__}: {exc}", cause=exc),
                retryable=True,
            ) from exc

        status = resp.status_code
        if 200 <= status < 300:
            try:
                data = resp.json()
            except Exception:
                return None
            return data if isinstance(data, dict) else None

        code, message, details = self._parse_error_response(resp)
        retryable = status == 429 or 500 <= status <= 599
        retry_after = _parse_retry_after(resp.headers.get("retry-after")) if retryable else None
        raise _BatchFailure(
            OpenSmithAPIError(message, status_code=status, code=code, details=details),
            retryable=retryable,
            retry_after=retry_after,
        )

    def _fail_batch(self, batch: list[dict[str, Any]], failure: _BatchFailure, attempt: int) -> None:
        event_ids = [str(e.get("event_id")) for e in batch]
        error: OpenSmithError = failure.error
        if failure.retryable:
            error = OpenSmithRetryExhaustedError(
                f"Batch delivery failed after {attempt + 1} attempts: {failure.error.message}",
                attempts=attempt + 1,
                cause=failure.error if isinstance(failure.error, OpenSmithError) else None,
                event_ids=event_ids,
            )
        elif isinstance(error, OpenSmithAPIError) and not error.event_ids:
            error.event_ids = event_ids
        with self._lock:
            self._metrics["rejected"] += len(batch)
            for event in batch:
                self._event_attempts.pop(str(event.get("event_id")), None)
        self._emit_error(error)

    def _handle_batch_result(
        self, batch: list[dict[str, Any]], data: dict[str, Any] | None
    ) -> tuple[list[dict[str, Any]], float]:
        if data is None:
            # 2xx with an empty/non-JSON body: the envelope was accepted, nothing was rejected.
            with self._lock:
                self._metrics["accepted"] += len(batch)
                for event in batch:
                    self._event_attempts.pop(str(event.get("event_id")), None)
            return [], 0.0

        accepted_raw = data.get("accepted")
        rejected_raw = data.get("rejected")
        if not isinstance(accepted_raw, list) and not isinstance(rejected_raw, list):
            with self._lock:
                self._metrics["accepted"] += len(batch)
                for event in batch:
                    self._event_attempts.pop(str(event.get("event_id")), None)
            return [], 0.0
        rejected_items = rejected_raw if isinstance(rejected_raw, list) else []

        rejected_by_event: dict[str, Mapping[str, Any]] = {}
        for item in rejected_items:
            if not isinstance(item, Mapping):
                continue
            event_id = item.get("event_id")
            index = item.get("index")
            if not isinstance(event_id, str) or not event_id:
                if isinstance(index, int) and 0 <= index < len(batch):
                    event_id = str(batch[index].get("event_id"))
                else:
                    continue
            rejected_by_event[event_id] = item

        accepted_count = 0
        requeue: list[dict[str, Any]] = []
        errors: list[OpenSmithAPIError] = []
        max_requeue_attempt = 0

        for event in batch:
            event_id = str(event.get("event_id"))
            item = rejected_by_event.get(event_id)
            if item is None:
                # Events not listed as rejected are treated as accepted (accepted list is
                # informational). This avoids replaying already-accepted events.
                self._event_attempts.pop(event_id, None)
                accepted_count += 1
                continue
            err_obj = item.get("error")
            err_map: Mapping[str, Any] = err_obj if isinstance(err_obj, Mapping) else {}
            code = err_map.get("code") if isinstance(err_map.get("code"), str) else None
            message = err_map.get("message") if isinstance(err_map.get("message"), str) else None
            field = err_map.get("field") if isinstance(err_map.get("field"), str) else None
            attempts = self._event_attempts.get(event_id, 0)
            if _is_retryable_event_code(code) and attempts < self.max_retries:
                self._event_attempts[event_id] = attempts + 1
                requeue.append(event)
                max_requeue_attempt = max(max_requeue_attempt, attempts + 1)
                continue
            self._event_attempts.pop(event_id, None)
            details: dict[str, Any] = dict(err_map)
            if field is not None and "field" not in details:
                details["field"] = field
            op = item.get("op") if isinstance(item.get("op"), str) else event.get("op")
            run_id = item.get("run_id") if isinstance(item.get("run_id"), str) else _event_run_id(event)
            errors.append(
                OpenSmithAPIError(
                    message or "Event rejected by OpenSmith",
                    status_code=202,
                    code=code,
                    details=details or None,
                    event_id=event_id,
                    op=op if isinstance(op, str) else None,
                    run_id=run_id,
                    index=item.get("index") if isinstance(item.get("index"), int) else None,
                    event_ids=[event_id],
                )
            )

        with self._lock:
            self._metrics["accepted"] += accepted_count
            self._metrics["rejected"] += len(errors)
            self._metrics["retries"] += len(requeue)
        for error in errors:
            self._emit_error(error)
        delay = self._backoff_delay(max_requeue_attempt - 1) if requeue else 0.0
        return requeue, delay

    def _deliver_batch(self, batch: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
        batch_id = _new_uuid()
        attempt = 0
        while True:
            try:
                data = self._post_batch(batch_id, batch)
            except _BatchFailure as failure:
                if failure.retryable and attempt < self.max_retries:
                    delay = (
                        failure.retry_after
                        if failure.retry_after is not None
                        else self._backoff_delay(attempt)
                    )
                    self._inc("retries")
                    attempt += 1
                    self._sleep(delay)
                    continue
                self._fail_batch(batch, failure, attempt)
                return [], 0.0
            except Exception as exc:  # defensive: unexpected bug / transport oddity
                failure = _BatchFailure(
                    OpenSmithError(f"Unexpected error while sending batch: {type(exc).__name__}: {exc}", cause=exc),
                    retryable=False,
                )
                self._fail_batch(batch, failure, attempt)
                return [], 0.0
            try:
                return self._handle_batch_result(batch, data)
            except Exception as exc:  # defensive: malformed 2xx response handling
                failure = _BatchFailure(
                    OpenSmithError(
                        f"Unexpected error while processing batch response: {type(exc).__name__}: {exc}", cause=exc
                    ),
                    retryable=False,
                )
                self._fail_batch(batch, failure, attempt)
                return [], 0.0

    def _drain_locked(self) -> None:
        """Drain the queue. Caller must hold ``_send_lock``."""
        while True:
            with self._lock:
                if not self._queue:
                    return
                count = min(self.batch_size, len(self._queue))
                batch = [self._queue.popleft() for _ in range(count)]
            requeue, delay = self._deliver_batch(batch)
            if requeue:
                with self._lock:
                    for event in reversed(requeue):
                        self._queue.appendleft(event)
                self._sleep(delay)

    # -- feedback -----------------------------------------------------------
    @staticmethod
    def _build_feedback_payload(
        run_id: str,
        key: str | None,
        score: float | None,
        comment: str | None,
        source: str,
        created_by_label: str | None,
        metadata: Mapping[str, Any] | None,
        idempotency_key: str | None,
    ) -> tuple[dict[str, Any], str]:
        if not isinstance(run_id, str) or not run_id:
            raise OpenSmithConfigError("run_id must be a non-empty string")
        resolved_key = FEEDBACK_KEY_DEFAULT if key is None else key
        if not isinstance(resolved_key, str) or not resolved_key.strip():
            raise OpenSmithConfigError("feedback key must be a non-empty string")
        if score is not None:
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)):
                raise OpenSmithConfigError("feedback score must be a finite number or None")
        if comment is not None and not isinstance(comment, str):
            raise OpenSmithConfigError("feedback comment must be a string or None")
        if score is None and not (isinstance(comment, str) and comment.strip()):
            raise OpenSmithConfigError("feedback requires at least one of a numeric score or a non-empty comment")
        if source not in FEEDBACK_SOURCES:
            raise OpenSmithConfigError(f"feedback source must be one of {sorted(FEEDBACK_SOURCES)}")
        if created_by_label is not None and not isinstance(created_by_label, str):
            raise OpenSmithConfigError("created_by_label must be a string or None")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise OpenSmithConfigError("feedback metadata must be a mapping/dict or None")
        if idempotency_key is not None and (not isinstance(idempotency_key, str) or not idempotency_key):
            raise OpenSmithConfigError("idempotency_key must be a non-empty string or None")
        resolved_idem = idempotency_key or _new_uuid()
        payload: dict[str, Any] = {
            "run_id": run_id,
            "key": resolved_key,
            "source": source,
            "idempotency_key": resolved_idem,
        }
        if score is not None:
            payload["score"] = score
        if comment is not None:
            payload["comment"] = comment
        if created_by_label is not None:
            payload["created_by_label"] = created_by_label
        if metadata is not None:
            payload["metadata"] = dict(metadata)
        return payload, resolved_idem

    def feedback(
        self,
        run_id: str,
        key: str | None = None,
        score: float | None = None,
        comment: str | None = None,
        *,
        source: str = "programmatic",
        created_by_label: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Submit run feedback via ``POST /api/v1/feedback`` (separate from the batch queue).

        The request carries an ``idempotency_key`` (auto UUID when omitted, also
        sent as the ``Idempotency-Key`` header) and is retried on network errors,
        timeouts, 429 and 5xx with backoff/jitter and ``Retry-After`` support.

        Feedback is not queued like run events: pending run events are flushed
        synchronously first. Because the backend's worker persists runs
        asynchronously, a ``404 run_not_found`` is retried with bounded
        backoff (default 4 extra attempts, ``feedback_not_found_retries``)
        before the 404 is raised. Returns the parsed ``{feedback, deduplicated}``
        envelope, or ``None`` when the client is disabled. Raises a typed error
        on terminal failure.
        """
        payload, resolved_idem = self._build_feedback_payload(
            run_id, key, score, comment, source, created_by_label, metadata, idempotency_key
        )
        if not self._enabled:
            return None
        with self._lock:
            if self._closed:
                raise OpenSmithError("OpenSmith client has been shut down")
        # The backend requires the run to be persisted by its worker; make sure
        # our create/update/end events are on the wire before submitting feedback.
        self.flush()
        try:
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=_json_default).encode(
                "utf-8"
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise OpenSmithSerializationError(
                f"Could not serialize feedback payload to JSON: {type(exc).__name__}: {exc}", cause=exc
            ) from exc

        headers = self._headers()
        headers["Idempotency-Key"] = resolved_idem
        url = f"{self.base_url}/feedback"
        attempt = 0
        not_found_attempts = 0
        http = self._http
        assert http is not None
        while True:
            error: OpenSmithError | None = None
            retryable = False
            retry_after: float | None = None
            run_not_found = False
            try:
                resp = http.post(url, content=encoded, headers=headers)
            except httpx.TimeoutException as exc:
                error = OpenSmithTimeoutError(f"Feedback request timed out after {self.timeout}s", cause=exc)
                retryable = True
            except httpx.HTTPError as exc:
                error = OpenSmithNetworkError(f"Feedback request failed: {type(exc).__name__}: {exc}", cause=exc)
                retryable = True
            except Exception as exc:
                error = OpenSmithNetworkError(f"Feedback request failed: {type(exc).__name__}: {exc}", cause=exc)
                retryable = True
            else:
                if 200 <= resp.status_code < 300:
                    try:
                        data = resp.json()
                    except Exception:
                        data = {}
                    return _normalize_feedback_response(data)
                code, message, details = self._parse_error_response(resp)
                error = OpenSmithAPIError(message, status_code=resp.status_code, code=code, details=details)
                retryable = resp.status_code == 429 or 500 <= resp.status_code <= 599
                if retryable:
                    retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                # Eventual consistency: 404 run_not_found right after a run ends means the
                # worker has not persisted it yet. Retry with bounded backoff + same key.
                run_not_found = resp.status_code == 404 and code == "run_not_found"

            assert error is not None
            if run_not_found and not_found_attempts < self.feedback_not_found_retries:
                delay = self._backoff_delay(not_found_attempts)
                self._inc("retries")
                not_found_attempts += 1
                self._sleep(delay)
                continue
            if retryable and attempt < self.max_retries:
                delay = retry_after if retry_after is not None else self._backoff_delay(attempt)
                self._inc("retries")
                attempt += 1
                self._sleep(delay)
                continue
            if retryable:
                raise OpenSmithRetryExhaustedError(
                    f"Feedback request failed after {attempt + 1} attempts: {error.message}",
                    attempts=attempt + 1,
                    cause=error,
                )
            raise error


# ---------------------------------------------------------------------------
# Module-level default-client convenience (optional)
# ---------------------------------------------------------------------------


def get_client() -> OpenSmith:
    """Return the default client set by :func:`use_client` for the current context."""
    client = _default_client.get()
    if client is None:
        raise OpenSmithConfigError(
            "No default OpenSmith client is active; use `with opensmith.use_client(client):` "
            "or `@opensmith.use_client(client)`"
        )
    return client


@contextmanager
def use_client(client: OpenSmith) -> Iterator[OpenSmith]:
    """Bind ``client`` as the default for module-level helpers.

    Works as a context manager and as a decorator::

        with opensmith.use_client(client):
            with opensmith.trace("my-trace") as trace:
                ...

        @opensmith.use_client(client)
        def handle_request():
            ...
    """
    if not isinstance(client, OpenSmith):
        raise OpenSmithConfigError("use_client expects an OpenSmith client instance")
    token = _default_client.set(client)
    try:
        yield client
    finally:
        _default_client.reset(token)


def trace(name: str | None = None, **kwargs: Any) -> Trace:
    """Module-level :meth:`OpenSmith.trace` using the default client."""
    return get_client().trace(name, **kwargs)


def run(name: str, run_type: str = "custom", **kwargs: Any) -> Run:
    """Module-level :meth:`OpenSmith.run` using the default client."""
    return get_client().run(name, run_type=run_type, **kwargs)


def feedback(
    run_id: str,
    key: str | None = None,
    score: float | None = None,
    comment: str | None = None,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Module-level :meth:`OpenSmith.feedback` using the default client."""
    return get_client().feedback(run_id, key, score, comment, **kwargs)
