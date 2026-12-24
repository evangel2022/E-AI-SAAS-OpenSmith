"""Typed SDK errors.

None of these errors include the API key, request headers, or raw payloads in
their message or repr. Server error messages are truncated to keep error output
bounded.
"""

from __future__ import annotations

from typing import Any, Sequence

_MAX_MESSAGE_CHARS = 500


def _truncate(message: str, limit: int = _MAX_MESSAGE_CHARS) -> str:
    text = str(message)
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


class OpenSmithError(Exception):
    """Base class for all OpenSmith SDK errors."""

    #: Machine-readable error code when one is available (e.g. ``invalid_api_key``).
    code: str | None = None
    #: HTTP status code when the error came from an HTTP response.
    status_code: int | None = None

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.message = _truncate(message)
        self.code = code
        self.status_code = status_code
        self.cause = cause
        super().__init__(self.message)

    def __str__(self) -> str:  # pragma: no cover - formatting only
        bits = [self.message]
        meta = []
        if self.status_code is not None:
            meta.append(f"status={self.status_code}")
        if self.code:
            meta.append(f"code={self.code}")
        if meta:
            bits.append(f"({', '.join(meta)})")
        return " ".join(bits)

    def __repr__(self) -> str:  # pragma: no cover - formatting only
        return (
            f"{type(self).__name__}(message={self.message!r}, code={self.code!r}, "
            f"status_code={self.status_code!r})"
        )


class OpenSmithConfigError(OpenSmithError, ValueError):
    """Invalid client configuration or invalid SDK call arguments."""


class OpenSmithAPIError(OpenSmithError):
    """A non-2xx HTTP response from the OpenSmith API.

    ``details`` holds the parsed ``{"error": {...}}`` envelope (when present) and
    never contains request headers or the API key. For per-event rejections
    inside a 202 batch response, ``event_id`` / ``op`` / ``run_id`` / ``index``
    identify the rejected item and ``status_code`` is the envelope status (202).
    For whole-batch delivery failures, ``event_ids`` lists the affected events.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        event_id: str | None = None,
        op: str | None = None,
        run_id: str | None = None,
        index: int | None = None,
        event_ids: Sequence[str] | None = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code, cause=cause)
        self.details = details
        self.event_id = event_id
        self.op = op
        self.run_id = run_id
        self.index = index
        self.event_ids = list(event_ids) if event_ids is not None else []


class OpenSmithNetworkError(OpenSmithError):
    """A transport-level failure (connection refused, reset, DNS, ...)."""

    def __init__(self, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message, code="network_error", cause=cause)


class OpenSmithTimeoutError(OpenSmithNetworkError):
    """A request exceeded the configured timeout."""

    def __init__(self, message: str = "Request timed out", *, cause: BaseException | None = None) -> None:
        OpenSmithError.__init__(self, message, code="timeout", cause=cause)


class OpenSmithRetryExhaustedError(OpenSmithError):
    """A retryable operation still failed after ``max_retries`` retries."""

    def __init__(
        self,
        message: str,
        *,
        attempts: int,
        cause: OpenSmithError | None = None,
        event_ids: Sequence[str] | None = None,
    ) -> None:
        super().__init__(message, code="retries_exhausted", cause=cause)
        self.attempts = attempts
        self.last_error = cause
        self.event_ids = list(event_ids) if event_ids is not None else []


class OpenSmithBufferFullError(OpenSmithError):
    """A new event was dropped because the bounded buffer was full."""

    def __init__(self, *, event_id: str | None = None, op: str | None = None, capacity: int | None = None) -> None:
        message = "OpenSmith buffer is full; a new event was dropped"
        if capacity is not None:
            message = f"OpenSmith buffer is full (capacity {capacity}); a new event was dropped"
        super().__init__(message, code="buffer_full")
        self.event_id = event_id
        self.op = op
        self.capacity = capacity


class OpenSmithSerializationError(OpenSmithError):
    """An event could not be serialized to JSON; the affected batch was dropped."""

    def __init__(
        self,
        message: str,
        *,
        cause: BaseException | None = None,
        event_ids: Sequence[str] | None = None,
    ) -> None:
        super().__init__(message, code="serialization_error", cause=cause)
        self.event_ids = list(event_ids) if event_ids is not None else []
