"""OTLP/HTTP traces ingestion: parsing, mapping, durable enqueue.

Supported: OTLP/HTTP protobuf (``application/x-protobuf``) and JSON
(``application/json``), traces signal only, optional gzip encoding.  See
docs/API.md §7 for the mapping rules.  Not supported (explicitly): gRPC,
OTLP metrics, OTLP logs — those routes simply do not exist (404).
"""

from __future__ import annotations

import base64
import json
import math
import re
import zlib
from datetime import datetime, timezone
from typing import Any

from google.protobuf import json_format
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .ingestion import (
    PayloadTooLargeError,
    insert_job_dedupe,
    lock_project_shared,
    sanitize_and_measure,
)
from .pricing import normalize_usage
from .timeutil import iso, utcnow

PROTOBUF_CONTENT_TYPES = {
    "application/x-protobuf",
    "application/protobuf",
    "application/octet-stream",
}
JSON_CONTENT_TYPES = {"application/json", "application/json; charset=utf-8"}

SPAN_KINDS = {
    0: "UNSPECIFIED",
    1: "INTERNAL",
    2: "SERVER",
    3: "CLIENT",
    4: "PRODUCER",
    5: "CONSUMER",
}

GENAI_OP_RUN_TYPES = {
    "chat": "llm",
    "text_completion": "llm",
    "generate_content": "llm",
    "embeddings": "embedding",
    "execute_tool": "tool",
    "invoke_agent": "agent",
}
OPENINFERENCE_RUN_TYPES = {
    "LLM": "llm",
    "TOOL": "tool",
    "AGENT": "agent",
    "CHAIN": "chain",
    "RETRIEVER": "retriever",
    "EMBEDDING": "embedding",
    "RERANKER": "reranker",
}
INPUT_ATTR_KEYS = (
    "gen_ai.input.messages",
    "gen_ai.prompt",
    "gen_ai.content.prompt",
    "input.value",
    "input.mime_type",
)
OUTPUT_ATTR_KEYS = (
    "gen_ai.output.messages",
    "gen_ai.completion",
    "gen_ai.content.completion",
    "output.value",
    "output.mime_type",
)
THREAD_ATTR_KEYS = ("opensmith.thread_id", "session.id", "gen_ai.conversation.id")
THREAD_SAFE_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


class SpanMappingError(Exception):
    """A single span cannot be mapped; counted in partialSuccess.rejectedSpans."""


# ---------------------------------------------------------------------------
# Protobuf AnyValue -> JSON-safe Python
# ---------------------------------------------------------------------------


def _any_to_json(value: Any) -> Any:
    kind = value.WhichOneof("value")
    if kind is None:
        return None
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return bool(value.bool_value)
    if kind == "int_value":
        return int(value.int_value)
    if kind == "double_value":
        double = float(value.double_value)
        if math.isnan(double) or math.isinf(double):
            return str(double)
        return double
    if kind == "array_value":
        return [_any_to_json(item) for item in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _any_to_json(kv.value) for kv in value.kvlist_value.values}
    if kind == "bytes_value":
        return {"$bytes_base64": base64.b64encode(value.bytes_value).decode("ascii")}
    return None


def _attrs_to_dict(key_values: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kv in key_values:
        out[str(kv.key)] = _any_to_json(kv.value)
    return out


# ---------------------------------------------------------------------------
# OTLP request parsing
# ---------------------------------------------------------------------------


def content_kind(content_type: str | None) -> str:
    """Return ``protobuf`` or ``json``; raise 400 for anything unsupported."""

    raw = (content_type or "").split(";", 1)[0].strip().lower()
    if raw in PROTOBUF_CONTENT_TYPES:
        return "protobuf"
    if raw in ("application/json",) or raw.endswith("+json"):
        return "json"
    raise ApiError(
        400,
        "validation_error",
        "Unsupported Content-Type; use application/x-protobuf or application/json",
        fields={"content-type": "must be application/x-protobuf or application/json"},
    )


def decode_body(raw: bytes, content_encoding: str | None, limit: int) -> bytes:
    """Decompress gzip bodies with a hard output cap (zip-bomb safe)."""

    encoding = (content_encoding or "").strip().lower()
    if encoding in ("", "identity"):
        return raw
    if encoding not in ("gzip", "x-gzip"):
        raise ApiError(
            400,
            "validation_error",
            "Unsupported Content-Encoding; only gzip is accepted",
            fields={"content-encoding": "only gzip is supported"},
        )
    try:
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        result = decompressor.decompress(raw, limit + 1)
        if len(result) > limit or decompressor.unconsumed_tail:
            raise ApiError(
                413,
                "payload_too_large",
                f"Decompressed OTLP body exceeds the limit of {limit} bytes",
            )
        tail = decompressor.flush(limit + 1 - len(result))
        result += tail
        if len(result) > limit:
            raise ApiError(
                413,
                "payload_too_large",
                f"Decompressed OTLP body exceeds the limit of {limit} bytes",
            )
        if not decompressor.eof:
            raise ApiError(400, "validation_error", "Malformed gzip body (truncated)")
        return result
    except ApiError:
        raise
    except zlib.error:
        raise ApiError(400, "validation_error", "Malformed gzip body")


_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
#: OTLP/JSON encodings the protobuf JSON parser expects for ``bytes`` fields.
#: The OTLP/JSON spec uses *hex* for trace/span IDs, while protobuf JSON uses
#: base64 — so we normalise hex -> base64 before ParseDict (and also accept
#: already-base64 values for robustness).
_TRACE_ID_KEYS = ("traceId", "trace_id")
_SPAN_ID_KEYS = ("spanId", "span_id")
_PARENT_ID_KEYS = ("parentSpanId", "parent_span_id")
_JSON_ID_KEYS = _TRACE_ID_KEYS + _SPAN_ID_KEYS + _PARENT_ID_KEYS


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _normalise_json_id(value: Any) -> str:
    """Return a base64 string the protobuf JSON parser accepts for a bytes field.

    * 32/16-char hex (OTLP/JSON standard) -> base64 of those bytes.
    * Already-valid base64 -> kept as-is (the mapping step validates lengths).
    * Anything else -> "" so the *span* is rejected via partialSuccess instead
      of the whole request failing with a protobuf JSON parse error.
    """

    if not isinstance(value, str):
        return ""
    text_value = value.strip()
    if not text_value:
        return ""
    if _HEX_RE.match(text_value) and len(text_value) in (16, 32):
        try:
            return _b64(bytes.fromhex(text_value))
        except ValueError:
            return ""
    # Accept already-base64-encoded IDs (e.g. non-standard exporters).
    try:
        raw = base64.b64decode(text_value, validate=True)
    except Exception:  # noqa: BLE001 - anything unparsable is an invalid ID
        return ""
    if len(raw) not in (8, 16):
        # Keep the parsed bytes so map_span reports "invalid trace/span ID"
        # and the span is rejected individually; but such base64 cannot be a
        # valid ID, so empty is equally rejected and never becomes a parent.
        return ""
    return text_value


def _normalise_otlp_json_ids(data: dict[str, Any]) -> dict[str, Any]:
    """Normalise hex traceId/spanId/parentSpanId (and span links) in OTLP/JSON."""

    resource_spans = data.get("resourceSpans")
    if resource_spans is None:
        resource_spans = data.get("resource_spans")
    if not isinstance(resource_spans, list):
        return data
    for resource_span in resource_spans:
        if not isinstance(resource_span, dict):
            continue
        scope_spans = resource_span.get("scopeSpans")
        if scope_spans is None:
            scope_spans = resource_span.get("scope_spans")
        if not isinstance(scope_spans, list):
            continue
        for scope_span in scope_spans:
            if not isinstance(scope_span, dict):
                continue
            spans = scope_span.get("spans")
            if not isinstance(spans, list):
                continue
            for span in spans:
                if not isinstance(span, dict):
                    continue
                for key in _JSON_ID_KEYS:
                    if key in span:
                        span[key] = _normalise_json_id(span[key])
                links = span.get("links")
                if isinstance(links, list):
                    for link in links:
                        if not isinstance(link, dict):
                            continue
                        for key in _JSON_ID_KEYS:
                            if key in link:
                                link[key] = _normalise_json_id(link[key])
    return data


def parse_request(raw: bytes, kind: str) -> trace_service_pb2.ExportTraceServiceRequest:
    """Parse protobuf or OTLP-JSON into the canonical protobuf request message."""

    request = trace_service_pb2.ExportTraceServiceRequest()
    if kind == "protobuf":
        try:
            request.ParseFromString(raw)
        except (DecodeError, ValueError):
            raise ApiError(400, "validation_error", "Malformed protobuf OTLP request")
        return request
    try:
        text_value = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ApiError(400, "validation_error", "OTLP JSON body must be UTF-8")
    try:
        data = json.loads(
            text_value,
            parse_constant=lambda _x: (_ for _ in ()).throw(ValueError("invalid constant")),
        )
    except (json.JSONDecodeError, ValueError):
        raise ApiError(400, "validation_error", "Malformed JSON OTLP request")
    if not isinstance(data, dict):
        raise ApiError(400, "validation_error", "OTLP JSON body must be an object")
    data = _normalise_otlp_json_ids(data)
    try:
        json_format.ParseDict(data, request, ignore_unknown_fields=True)
    except (json_format.ParseError, TypeError, ValueError) as exc:
        raise ApiError(
            400,
            "validation_error",
            f"Invalid OTLP JSON request: {str(exc)[:200]}",
        )
    return request


# ---------------------------------------------------------------------------
# Mapping
# ---------------------------------------------------------------------------


def _ns_to_dt(ns: int) -> datetime | None:
    if not ns or ns <= 0:
        return None
    seconds = ns // 1_000_000_000
    micros = (ns % 1_000_000_000) // 1000
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=micros)
    except (OverflowError, OSError, ValueError):
        raise SpanMappingError("timestamp out of range")


def _str_attr(attrs: dict[str, Any], key: str) -> str | None:
    if key not in attrs:
        return None
    value = attrs[key]
    if value is None:
        return None
    text_value = value if isinstance(value, str) else str(value)
    return text_value if text_value.strip() else None


def _first_str(attrs: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = _str_attr(attrs, key)
        if value is not None:
            return value
    return None


def _int_attr(attrs: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        if key not in attrs or attrs[key] is None:
            continue
        value = attrs[key]
        try:
            if isinstance(value, bool):
                continue
            if isinstance(value, float) and not value.is_integer():
                continue
            number = int(value)
        except (TypeError, ValueError):
            continue
        return max(0, number)
    return None


def infer_run_type(attrs: dict[str, Any], span_kind: str) -> str:
    """Run-type mapping order per docs/API.md §7.2 (first match wins)."""

    op = _first_str(attrs, ("gen_ai.operation.name",))
    if op is not None:
        mapped = GENAI_OP_RUN_TYPES.get(op.strip().lower())
        if mapped is not None:
            return mapped

    oi = _first_str(attrs, ("openinference.span.kind",))
    if oi is not None:
        mapped = OPENINFERENCE_RUN_TYPES.get(oi.strip().upper())
        if mapped is not None:
            return mapped

    if "db.system" in attrs or any(str(key).startswith("http.") for key in attrs):
        return "tool"

    if span_kind in ("CLIENT", "SERVER"):
        return "tool"
    if span_kind == "INTERNAL":
        return "chain"
    return "custom"


def _safe_thread_id(raw: Any, notes: list[str]) -> str | None:
    raw_text = raw if isinstance(raw, str) else str(raw)
    candidate = THREAD_SAFE_RE.sub("", raw_text)
    if 1 <= len(candidate) <= 128:
        if candidate != raw_text:
            notes.append(
                f"thread_id sanitized from {raw_text!r} to {candidate!r} (invalid characters removed)"
            )
        return candidate
    notes.append(
        f"thread_id ignored: {raw_text[:80]!r} is empty or longer than 128 characters after sanitization"
    )
    return None


def map_span(
    span: Any,
    *,
    resource_attrs: dict[str, Any],
    scope_name: str,
    scope_version: str,
    now: datetime,
) -> dict[str, Any]:
    """Map one OTLP span to a canonical run-create payload (unsanitised)."""

    trace_bytes = span.trace_id
    if len(trace_bytes) != 16 or not any(trace_bytes):
        raise SpanMappingError("missing or invalid trace ID (must be 16 non-zero bytes)")
    span_bytes = span.span_id
    if len(span_bytes) != 8 or not any(span_bytes):
        raise SpanMappingError("missing or invalid span ID (must be 8 non-zero bytes)")
    trace_hex = trace_bytes.hex()
    span_hex = span_bytes.hex()
    run_id = f"{trace_hex}-{span_hex}"

    parent = None
    parent_bytes = span.parent_span_id
    if len(parent_bytes) == 8 and any(parent_bytes):
        parent = f"{trace_hex}-{parent_bytes.hex()}"
    elif len(parent_bytes) not in (0, 8):
        # Malformed parent context: ignore the parent but keep the span.
        parent = None

    attrs = _attrs_to_dict(span.attributes)
    span_kind = SPAN_KINDS.get(int(span.kind), "UNSPECIFIED")

    start_dt = _ns_to_dt(int(span.start_time_unix_nano or 0)) or now
    end_dt = _ns_to_dt(int(span.end_time_unix_nano or 0)) or start_dt
    if end_dt < start_dt:
        end_dt = start_dt

    # -- events (raw, with JSON-safe attributes) ----------------------------
    events: list[dict[str, Any]] = []
    for event in span.events:
        event_attrs = _attrs_to_dict(event.attributes)
        event_time = _ns_to_dt(int(event.time_unix_nano or 0)) or start_dt
        events.append(
            {
                "name": event.name or "event",
                "time": iso(event_time),
                "attributes": event_attrs,
            }
        )

    # -- status / error ------------------------------------------------------
    status_code = int(span.status.code) if span.HasField("status") else 0
    error: dict[str, Any] | None = None
    exception_event = next(
        (
            ev
            for ev in events
            if ev["name"] == "exception"
            or "exception.type" in ev["attributes"]
            or "exception.message" in ev["attributes"]
            or "exception.stacktrace" in ev["attributes"]
        ),
        None,
    )
    if status_code == 2 or exception_event is not None or (span.status.message or ""):
        err: dict[str, Any] = {}
        message = (span.status.message or "").strip()
        if not message and exception_event is not None:
            raw_msg = exception_event["attributes"].get("exception.message")
            if raw_msg is not None:
                message = str(raw_msg)
        if message:
            err["message"] = message
        if exception_event is not None:
            exc_attrs = exception_event["attributes"]
            exc_type = exc_attrs.get("exception.type")
            exc_stack = exc_attrs.get("exception.stacktrace")
            if exc_type is not None:
                err["type"] = str(exc_type)
            if exc_stack is not None:
                err["stack"] = str(exc_stack)
        if not err:
            err["message"] = "Span reported an error status"
        error = err
    status = "failed" if status_code == 2 else "succeeded"

    # -- model / provider / token usage -------------------------------------
    model = _first_str(attrs, ("gen_ai.response.model", "gen_ai.request.model"))
    provider = _first_str(attrs, ("gen_ai.provider.name", "gen_ai.system"))
    if model is not None and len(model) > 128:
        model = model[:128]
    if provider is not None and len(provider) > 64:
        provider = provider[:64]

    input_tokens = _int_attr(attrs, ("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"))
    output_tokens = _int_attr(
        attrs, ("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens")
    )
    cached_tokens = _int_attr(
        attrs, ("gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cached_tokens")
    )
    reasoning_tokens = _int_attr(
        attrs, ("gen_ai.usage.reasoning.output_tokens", "gen_ai.usage.reasoning_tokens")
    )
    total_tokens = _int_attr(attrs, ("gen_ai.usage.total_tokens",))
    token_usage = normalize_usage(
        {
            "input_tokens": input_tokens or 0,
            "output_tokens": output_tokens or 0,
            "total_tokens": total_tokens,
            "cached_tokens": cached_tokens or 0,
            "reasoning_tokens": reasoning_tokens or 0,
        }
    )

    # -- inputs / outputs lifting --------------------------------------------
    inputs = {key: attrs[key] for key in INPUT_ATTR_KEYS if key in attrs}
    outputs = {key: attrs[key] for key in OUTPUT_ATTR_KEYS if key in attrs}

    # -- thread ----------------------------------------------------------------
    # Precedence: opensmith.thread_id, session.id, gen_ai.conversation.id.
    # The first non-empty candidate that sanitises to a valid thread id wins;
    # invalid values are ignored (and noted) and the next candidate is tried.
    notes: list[str] = []
    thread_id: str | None = None
    for key in THREAD_ATTR_KEYS:
        value = attrs.get(key)
        if value is None or str(value).strip() == "":
            continue
        candidate = _safe_thread_id(value, notes)
        if candidate is not None:
            thread_id = candidate
            break

    # -- run type -------------------------------------------------------------
    run_type = infer_run_type(attrs, span_kind)

    # -- metadata (all span attributes preserved after redaction) -----------
    metadata: dict[str, Any] = {
        "otlp": {
            "span_id": span_hex,
            "span_kind": span_kind,
            "attributes": attrs,
            "resource": resource_attrs,
            "scope": {"name": scope_name, "version": scope_version},
        }
    }
    # Span links are preserved too (normalised hex trace/span IDs), so no
    # information from the OTLP span is silently dropped.
    if span.links:
        links: list[dict[str, Any]] = []
        for link in span.links:
            links.append(
                {
                    "trace_id": link.trace_id.hex() if link.trace_id else None,
                    "span_id": link.span_id.hex() if link.span_id else None,
                    "attributes": _attrs_to_dict(link.attributes),
                }
            )
        metadata["otlp"]["links"] = links
    if notes:
        metadata["otlp"]["notes"] = notes

    return {
        "id": run_id,
        "trace_id": trace_hex,
        "parent_run_id": parent,
        "thread_id": thread_id,
        "name": (span.name or "span")[:255],
        "run_type": run_type,
        "status": status,
        "start_time": iso(start_dt),
        "end_time": iso(end_dt),
        "inputs": inputs,
        "outputs": outputs,
        "error": error,
        "metadata": metadata,
        "tags": [],
        "events": events,
        "model": model,
        "provider": provider,
        "token_usage": token_usage,
        "source": "otlp",
    }


def count_spans(request: trace_service_pb2.ExportTraceServiceRequest) -> int:
    return sum(
        len(scope_span.spans)
        for resource_span in request.resource_spans
        for scope_span in resource_span.scope_spans
    )


def enqueue_otlp(
    db: Session,
    *,
    project_id: Any,
    request: trace_service_pb2.ExportTraceServiceRequest,
    settings: Settings,
) -> tuple[int, int, str | None]:
    """Map + enqueue all spans in one transaction.

    Returns ``(accepted_count, rejected_count, error_message)`` for the OTLP
    response.  Raises ``ApiError`` (409 archived, 503 enqueue failure) when the
    whole request cannot be durably enqueued.
    """

    now = utcnow()
    accepted = 0
    rejected = 0
    errors: list[str] = []

    # Validate + sanitise all spans before touching the database so an
    # invalid span never partially enqueues.
    prepared: list[tuple[str, str, str, dict[str, Any]]] = []
    span_index = 0
    for resource_span in request.resource_spans:
        resource_attrs = _attrs_to_dict(resource_span.resource.attributes)
        for scope_span in resource_span.scope_spans:
            scope_name = scope_span.scope.name or ""
            scope_version = scope_span.scope.version or ""
            for span in scope_span.spans:
                span_index += 1
                try:
                    payload = map_span(
                        span,
                        resource_attrs=resource_attrs,
                        scope_name=scope_name,
                        scope_version=scope_version,
                        now=now,
                    )
                    payload = sanitize_and_measure(payload, settings)
                except SpanMappingError as exc:
                    rejected += 1
                    errors.append(f"span #{span_index}: {exc}")
                    continue
                except PayloadTooLargeError as exc:
                    rejected += 1
                    errors.append(f"span #{span_index} ({payload.get('id')}): {exc.message}")
                    continue
                run_id = payload["id"]
                trace_id = payload["trace_id"]
                event_id = f"otlp:{run_id}"
                prepared.append((run_id, trace_id, event_id, payload))

    if span_index == 0:
        raise ApiError(
            400,
            "validation_error",
            "OTLP request contains no spans",
        )

    lock_project_shared(db, project_id)
    try:
        for run_id, trace_id, event_id, payload in prepared:
            insert_job_dedupe(
                db,
                project_id=project_id,
                op="create",
                run_id=run_id,
                trace_id=trace_id,
                payload=payload,
                event_id=event_id,
                batch_id=None,
                settings=settings,
                now=now,
            )
            accepted += 1
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(
            503,
            "enqueue_failed",
            "Ingestion queue is temporarily unavailable; the OTLP exporter can retry",
        )

    error_message = None
    if rejected:
        error_message = (
            f"{rejected} of {span_index} spans rejected: " + "; ".join(errors[:10])
        )
        if len(errors) > 10:
            error_message += f"; ... ({len(errors) - 10} more)"
        error_message = error_message[:1000]
    return accepted, rejected, error_message


def build_otlp_response(
    kind: str, *, rejected: int, error_message: str | None
) -> tuple[bytes, str]:
    response = trace_service_pb2.ExportTraceServiceResponse()
    if rejected:
        response.partial_success.rejected_spans = int(rejected)
        response.partial_success.error_message = error_message or ""
    if kind == "protobuf":
        return response.SerializeToString(), "application/x-protobuf"
    payload = json_format.MessageToJson(response, preserving_proto_field_name=False)
    return payload.encode("utf-8"), "application/json"
