"""Payload safety: sensitive-key redaction, inline media omission, truncation.

Applied *before* jobs are written to ``ingestion_jobs`` (and therefore before
anything is persisted).  See docs/API.md §8 and backend/README.md for the
exact marker formats.

Scope / non-goals (docs/API.md §8): this is **field-name based** redaction of
the payload-bearing run fields.  A value is replaced when its *key* matches a
sensitive name (``password``, ``database_url``, ``email`` ...).  It is **not a
full DLP engine**: secrets or PII embedded in free-text prompts, error
messages, tracebacks, URLs, or under innocuous key names are not detected and
will be stored as-is.  Inline media omission and truncation are likewise
best-effort.  Operators handling regulated data must minimise payloads at the
SDK/source and apply their own DLP/retention controls.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .config import Settings

REDACTED = "[REDACTED]"

#: Keys whose values are always replaced with ``[REDACTED]`` (case-insensitive,
#: matched on token boundaries so ``userPassword`` / ``x-api-key`` also match).
SENSITIVE_KEYS: frozenset[str] = frozenset(
      {
        "password",
        "passwd",
        "secret",
        "secret_key",
        "api_key",
        "apikey",
        "x_api_key",
        "authorization",
        "proxy_authorization",
        "bearer",
        "jwt",
        "cookie",
        "set_cookie",
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "private_key",
        "credit_card",
        "card_number",
        "cvv",
        "ssn",
        "national_id",
        "date_of_birth",
        "iban",
        "bank_account",
        "session_token",
        "auth_token",
        # Credentials embedded in connection strings / config values.
        "database_url",
        "connection_string",
        "dsn",
        # Common PII field names (field-name matching only; see module docstring).
        "email",
        "phone",
        "phone_number",
        "address",
    }
)

#: Token-usage style keys are never redacted (API.md §8).
SAFE_TOKEN_KEYS: frozenset[str] = frozenset(
    {
        "token_usage",
        "tokens",
        "token_count",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "prompt_tokens",
        "completion_tokens",
        "max_tokens",
        "max_completion_tokens",
    }
)

#: Fields that count toward the per-run payload limit and are sanitised.
PAYLOAD_FIELDS: tuple[str, ...] = (
    "inputs",
    "outputs",
    "error",
    "metadata",
    "events",
    "tags",
    "token_usage",
)

#: Fields redacted as key/value structures (event names are just strings).
REDACT_FIELDS: frozenset[str] = frozenset(
    {"inputs", "outputs", "error", "metadata", "events"}
)

BASE64_MIN_CHARS = 4096

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_DATA_URI_RE = re.compile(r"^data:([^,]*?),(.*)$", re.DOTALL)
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/_\-=\s]+$")
_WS_RE = re.compile(r"\s+")


def _key_segments(key: str) -> list[str]:
    spaced = _CAMEL_BOUNDARY.sub("_", key)
    return [seg for seg in _NON_ALNUM.split(spaced.lower()) if seg]


def is_sensitive_key(key: Any, extra_keys: frozenset[str] = frozenset()) -> bool:
    if not isinstance(key, str):
        return False
    segments = _key_segments(key)
    if not segments:
        return False
    normalized = "_".join(segments)
    if normalized in SAFE_TOKEN_KEYS:
        return False
    for candidate in SENSITIVE_KEYS | set(extra_keys):
        if normalized == candidate:
            return True
        if normalized.startswith(candidate + "_") or normalized.endswith("_" + candidate):
            return True
        if f"_{candidate}_" in normalized:
            return True
    return False


def redact_structure(value: Any, extra_keys: frozenset[str] = frozenset()) -> Any:
    """Recursively replace values of sensitive keys with ``[REDACTED]``."""

    if isinstance(value, dict):
        result: dict[Any, Any] = {}
        for key, item in value.items():
            if is_sensitive_key(key, extra_keys):
                result[key] = REDACTED
            else:
                result[key] = redact_structure(item, extra_keys)
        return result
    if isinstance(value, list):
        return [redact_structure(item, extra_keys) for item in value]
    if isinstance(value, tuple):
        return [redact_structure(item, extra_keys) for item in value]
    return value


def _estimated_base64_bytes(compact: str) -> int:
    if not compact:
        return 0
    padding = len(compact) - len(compact.rstrip("="))
    return max(0, (len(compact) * 3) // 4 - padding)


def omit_media(value: str) -> tuple[Any, bool]:
    """Replace inline data URIs / large base64 blobs with omission markers."""

    if not isinstance(value, str):
        return value, False

    if value.startswith("data:"):
        match = _DATA_URI_RE.match(value)
        if match:
            header, payload = match.group(1), match.group(2)
            parts = [p.strip() for p in header.split(";") if p.strip()]
            is_b64 = any(p.lower() == "base64" for p in parts)
            mime = parts[0] if parts and "/" in parts[0] else "text/plain"
            compact = _WS_RE.sub("", payload)
            if is_b64:
                estimated = _estimated_base64_bytes(compact)
            else:
                estimated = len(payload.encode("utf-8"))
            return (
                {
                    "$omitted_media": True,
                    "source": "data_uri",
                    "mime_type": mime,
                    "estimated_bytes": estimated,
                },
                True,
            )

    if len(value) > BASE64_MIN_CHARS and _BASE64_RE.match(value):
        compact = _WS_RE.sub("", value)
        # Reject strings that are obviously prose with spaces only.
        if len(compact) > BASE64_MIN_CHARS and _BASE64_RE.match(compact):
            return (
                {
                    "$omitted_media": True,
                    "source": "base64",
                    "mime_type": "application/octet-stream",
                    "estimated_bytes": _estimated_base64_bytes(compact),
                },
                True,
            )

    return value, False


def truncate_string(value: str, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    omitted = len(value) - max_chars
    return value[:max_chars] + f"[truncated: {omitted} characters omitted]"


def transform_strings(value: Any, max_chars: int) -> Any:
    """Recursively omit inline media and truncate over-long strings."""

    if isinstance(value, str):
        replaced, changed = omit_media(value)
        if changed:
            return replaced
        return truncate_string(value, max_chars)
    if isinstance(value, dict):
        return {k: transform_strings(v, max_chars) for k, v in value.items()}
    if isinstance(value, list):
        return [transform_strings(item, max_chars) for item in value]
    if isinstance(value, tuple):
        return [transform_strings(item, max_chars) for item in value]
    return value


def sanitize_payload_fields(
    fields: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    """Sanitise the payload-bearing fields of a run / patch / end payload.

    Redaction is applied first (so secrets never survive), then inline media
    omission, then truncation, both for safety and so that payload measurement
    reflects what will actually be stored.
    """

    max_chars = settings.max_string_chars
    extra = settings.redact_key_set
    result: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in PAYLOAD_FIELDS:
            result[key] = value
            continue
        working = value
        if key in REDACT_FIELDS:
            working = redact_structure(working, extra)
        result[key] = transform_strings(working, max_chars)
    return result


def _json_bytes(value: Any) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    )


def payload_size(fields: dict[str, Any]) -> int:
    """Byte size of the payload-bearing fields, after serialisation."""

    total = 0
    for key in PAYLOAD_FIELDS:
        if key in fields:
            total += _json_bytes(fields[key])
    return total


def largest_payload_field(fields: dict[str, Any]) -> str | None:
    best: str | None = None
    best_size = -1
    for key in PAYLOAD_FIELDS:
        if key in fields:
            size = _json_bytes(fields[key])
            if size > best_size:
                best, best_size = key, size
    return best


def sanitize_plain_string(value: str, settings: Settings) -> str:
    """Omit media + truncate a standalone string (not key-redacted)."""

    replaced, changed = omit_media(value)
    if changed:
        return json.dumps(replaced, ensure_ascii=False, separators=(",", ":"))
    return truncate_string(value, settings.max_string_chars)
