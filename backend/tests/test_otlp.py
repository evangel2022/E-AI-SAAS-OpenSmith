"""OTLP/HTTP ingestion tests: OTLP/JSON (hex IDs), protobuf, gzip, mapping, real OTel SDK."""

from __future__ import annotations

import base64
import gzip
import json
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import IngestionJob, Run, Trace
from app.timeutil import iso, utcnow
from conftest import new_run_ids

START = datetime(2026, 3, 1, 0, 0, 0, tzinfo=timezone.utc)
START_NS = int(START.timestamp()) * 1_000_000_000
END_NS = START_NS + 1_500_000_000  # +1500 ms
TRACE = "a" * 31 + "1"
TRACE2 = "b" * 32
SPAN_ROOT = "00000000000000a1"
SPAN_CHILD = "00000000000000b2"
SPAN_OTHER = "00000000000000c3"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def kv(key, value):
    return {"key": key, "value": value}


def s(value):
    return {"stringValue": value}


def i(value):
    return {"intValue": str(value)}


def d(value):
    return {"doubleValue": value}


def b(value):
    return {"boolValue": value}


def arr(*values):
    return {"arrayValue": {"values": list(values)}}


def kvlist(mapping):
    return {"kvlistValue": {"values": [kv(k, v) for k, v in mapping.items()]}}


def span_json(
    *,
    trace=TRACE,
    span=SPAN_ROOT,
    name="span",
    parent=None,
    kind=1,
    start=START_NS,
    end=END_NS,
    attrs=None,
    events=None,
    status=None,
    links=None,
):
    out = {
        "traceId": trace,
        "spanId": span,
        "name": name,
        "kind": kind,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(end),
    }
    if parent is not None:
        out["parentSpanId"] = parent
    if attrs:
        out["attributes"] = [kv(k, v) for k, v in attrs.items()]
    if events:
        out["events"] = events
    if status is not None:
        out["status"] = status
    if links:
        out["links"] = links
    return out


def json_body(spans, *, resource=None, scope=("test-scope", "1.0")):
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [kv(k, v) for k, v in (resource or {}).items()]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": scope[0], "version": scope[1]},
                        "spans": spans,
                    }
                ],
            }
        ]
    }


def post_json(admin, api_key, body, *, gzipped=False, raw=None, headers=None):
    data = raw if raw is not None else json.dumps(body).encode("utf-8")
    h = {"Content-Type": "application/json", **api_key["headers"]}
    if gzipped:
        data = gzip.compress(data)
        h["Content-Encoding"] = "gzip"
    if headers:
        h.update(headers)
    return admin.client.post("/api/v1/otlp/v1/traces", headers=h, content=data)


def jobs():
    with SessionLocal() as sess:
        return sess.execute(select(IngestionJob).order_by(IngestionJob.seq.asc())).scalars().all()


def get_run(admin, project, run_id):
    resp = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}")
    assert resp.status_code == 200, resp.text
    return resp.json()["run"]


def get_trace(admin, project, trace_id):
    resp = admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}")
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# OTLP/JSON with standard hex IDs
# ---------------------------------------------------------------------------


def test_otlp_json_hex_ids_full_mapping(admin, project, api_key, drain):
    events = [
        {
            "timeUnixNano": str(START_NS + 100_000_000),
            "name": "gen_ai.content.prompt",
            "attributes": [
                kv("prompt", s("hi")),
                kv("password", s("inline-secret")),
            ],
        },
        {
            "timeUnixNano": str(START_NS + 200_000_000),
            "name": "exception",
            "attributes": [
                kv("exception.type", s("RateLimitError")),
                kv("exception.message", s("too many requests")),
                kv("exception.stacktrace", s("Traceback...\nline 42")),
            ],
        },
    ]
    attrs = {
        "gen_ai.operation.name": s("chat"),
        "gen_ai.request.model": s("gpt-4o-mini"),
        "gen_ai.system": s("openai"),
        "gen_ai.usage.input_tokens": i(1000),
        "gen_ai.usage.output_tokens": i(500),
        "gen_ai.usage.cached_tokens": i(200),
        "gen_ai.usage.reasoning_tokens": i(100),
        "gen_ai.input.messages": arr(kvlist({"role": s("user"), "content": s("hi")})),
        "gen_ai.output.messages": arr(kvlist({"role": s("assistant"), "content": s("hello")})),
        "input.mime_type": s("application/json"),
        "opensmith.thread_id": s("thread-otlp-1"),
        "http.method": s("POST"),
        "custom.kv": kvlist({"a": i(1), "b": b(True), "nested": kvlist({"c": d(1.5)})}),
        "custom.array": arr(s("x"), i(2), d(1.5)),
        "custom.bytes": {"bytesValue": base64.b64encode(b"\x00\x01\xff").decode()},
        "custom.flag": b(False),
        "custom.double": d(2.25),
    }
    body = json_body(
        [
            span_json(
                name="chat.call",
                kind=3,  # CLIENT
                attrs=attrs,
                events=events,
                status={"code": "STATUS_CODE_ERROR", "message": "rate limited"},
                links=[
                    {
                        "traceId": TRACE2,
                        "spanId": SPAN_OTHER,
                        "attributes": [kv("link.kind", s("follows"))],
                    }
                ],
            )
        ],
        resource={
            "service.name": s("svc-otlp"),
            "deployment.environment": s("test"),
            "res.nested": kvlist({"x": i(7)}),
        },
        scope=("my-scope", "2.0"),
    )
    resp = post_json(admin, api_key, body)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {}
    assert len(jobs()) == 1
    job = jobs()[0]
    assert job.op == "create"
    assert job.event_id == f"otlp:{TRACE}-{SPAN_ROOT}"
    assert job.run_id == f"{TRACE}-{SPAN_ROOT}" and job.trace_id == TRACE

    stats = drain()
    assert stats["succeeded"] == 1 and stats["dead_letter"] == 0

    run_id = f"{TRACE}-{SPAN_ROOT}"
    run = get_run(admin, project, run_id)
    assert run["id"] == run_id and len(run["id"]) == 49
    assert run["trace_id"] == TRACE
    assert run["parent_run_id"] is None
    assert run["thread_id"] == "thread-otlp-1"
    assert run["name"] == "chat.call"
    assert run["run_type"] == "llm"  # gen_ai.operation.name=chat
    assert run["status"] == "failed"
    assert run["source"] == "otlp"
    assert run["tags"] == []
    assert run["start_time"] == "2026-03-01T00:00:00Z"
    assert run["end_time"] == "2026-03-01T00:00:01.500000Z"
    assert run["duration_ms"] == 1500.0
    # error from status message + first exception event
    assert run["error"]["message"] == "rate limited"
    assert run["error"]["type"] == "RateLimitError"
    assert run["error"]["stack"] == "Traceback...\nline 42"
    # model / provider / usage / cost
    assert run["model"] == "gpt-4o-mini" and run["provider"] == "openai"
    assert run["token_usage"] == {
        "input_tokens": 1000,
        "output_tokens": 500,
        "total_tokens": 1500,
        "cached_tokens": 200,
        "reasoning_tokens": 100,
    }
    assert run["cost_estimate"]["status"] == "estimated"
    assert run["cost_estimate"]["estimated_cost"] == pytest.approx(0.000435)
    assert "OpenAI" in run["cost_estimate"]["price_source"]
    # lifted inputs/outputs keyed by source attribute name
    assert run["inputs"]["gen_ai.input.messages"] == [{"role": "user", "content": "hi"}]
    assert run["inputs"]["input.mime_type"] == "application/json"
    assert run["outputs"]["gen_ai.output.messages"] == [{"role": "assistant", "content": "hello"}]
    # metadata.otlp preserves everything (attributes after redaction, resource, scope, links)
    otlp_meta = run["metadata"]["otlp"]
    assert otlp_meta["span_id"] == SPAN_ROOT
    assert otlp_meta["span_kind"] == "CLIENT"
    assert otlp_meta["scope"] == {"name": "my-scope", "version": "2.0"}
    assert otlp_meta["resource"]["service.name"] == "svc-otlp"
    assert otlp_meta["resource"]["res.nested"] == {"x": 7}
    raw_attrs = otlp_meta["attributes"]
    assert raw_attrs["gen_ai.request.model"] == "gpt-4o-mini"
    assert raw_attrs["custom.kv"] == {"a": 1, "b": True, "nested": {"c": 1.5}}
    assert raw_attrs["custom.array"] == ["x", 2, 1.5]
    assert raw_attrs["custom.bytes"] == {"$bytes_base64": "AAH/"}
    assert raw_attrs["custom.flag"] is False and raw_attrs["custom.double"] == 2.25
    assert raw_attrs["gen_ai.usage.input_tokens"] == 1000
    assert otlp_meta["links"] == [
        {"trace_id": TRACE2, "span_id": SPAN_OTHER, "attributes": {"link.kind": "follows"}}
    ]
    # events preserved raw; sensitive key in event attributes redacted.
    assert [e["name"] for e in run["events"]] == ["gen_ai.content.prompt", "exception"]
    assert run["events"][0]["time"] == "2026-03-01T00:00:00.100000Z"
    assert run["events"][0]["attributes"] == {"prompt": "hi", "password": "[REDACTED]"}
    assert run["events"][1]["attributes"]["exception.type"] == "RateLimitError"

    trace = get_trace(admin, project, TRACE)
    assert trace["trace"]["trace_id"] == TRACE
    assert trace["trace"]["name"] == "chat.call"
    assert trace["trace"]["root_run_id"] == run_id
    assert trace["trace"]["status"] == "failed"
    assert trace["trace"]["thread_id"] == "thread-otlp-1"
    assert trace["trace"]["run_count"] == 1
    assert trace["thread"]["id"] == "thread-otlp-1"


def test_otlp_json_run_type_mapping_matrix(admin, project, api_key, db, drain):
    cases = [
        ({"gen_ai.operation.name": "chat"}, 1, "llm"),
        ({"gen_ai.operation.name": "text_completion"}, 1, "llm"),
        ({"gen_ai.operation.name": "generate_content"}, 1, "llm"),
        ({"gen_ai.operation.name": "embeddings"}, 1, "embedding"),
        ({"gen_ai.operation.name": "execute_tool"}, 1, "tool"),
        ({"gen_ai.operation.name": "invoke_agent"}, 1, "agent"),
        ({"openinference.span.kind": "LLM"}, 1, "llm"),
        ({"openinference.span.kind": "TOOL"}, 1, "tool"),
        ({"openinference.span.kind": "AGENT"}, 1, "agent"),
        ({"openinference.span.kind": "CHAIN"}, 1, "chain"),
        ({"openinference.span.kind": "RETRIEVER"}, 1, "retriever"),
        ({"openinference.span.kind": "EMBEDDING"}, 1, "embedding"),
        ({"openinference.span.kind": "RERANKER"}, 1, "reranker"),
        ({"db.system": "postgresql"}, 1, "tool"),
        ({"http.method": "GET"}, 1, "tool"),
        ({}, 1, "chain"),  # INTERNAL
        ({}, 2, "tool"),  # SERVER
        ({}, 3, "tool"),  # CLIENT
        ({}, 4, "custom"),  # PRODUCER
        ({}, 5, "custom"),  # CONSUMER
        ({}, 0, "custom"),  # UNSPECIFIED
        ({"gen_ai.operation.name": "chat", "db.system": "postgresql"}, 3, "llm"),
        ({"openinference.span.kind": "AGENT", "db.system": "x"}, 1, "agent"),
    ]
    spans = []
    expected = {}
    for idx, (attr_map, kind, expected_type) in enumerate(cases):
        trace_hex = uuid.uuid4().hex
        span_hex = f"{idx + 1:016x}"
        attrs = {k: s(v) for k, v in attr_map.items()}
        spans.append(span_json(trace=trace_hex, span=span_hex, name=f"case-{idx}", kind=kind, attrs=attrs))
        expected[f"{trace_hex}-{span_hex}"] = expected_type
    resp = post_json(admin, api_key, json_body(spans))
    assert resp.status_code == 200, resp.text
    assert resp.json() == {}
    stats = drain()
    assert stats["succeeded"] == len(cases) and stats["dead_letter"] == 0
    db.expire_all()
    runs = db.execute(select(Run).where(Run.project_id == uuid.UUID(project["id"]))).scalars().all()
    got = {r.id: r.run_type for r in runs}
    assert got == expected


def test_otlp_json_parent_child_and_late_parent(admin, project, api_key, drain):
    child_run = f"{TRACE}-{SPAN_CHILD}"
    parent_run = f"{TRACE}-{SPAN_ROOT}"
    # Child arrives first (parent not received yet).
    child = span_json(
        span=SPAN_CHILD,
        parent=SPAN_ROOT,
        name="tool.call",
        kind=3,
        start=START_NS + 200_000_000,
        end=END_NS,
        attrs={"http.method": s("GET"), "http.url": s("https://example.test")},
    )
    assert post_json(admin, api_key, json_body([child])).status_code == 200
    drain()
    trace = get_trace(admin, project, TRACE)
    assert trace["trace"]["root_run_id"] is None
    assert trace["trace"]["name"] == "Untitled trace"
    assert trace["trace"]["start_time"] == "2026-03-01T00:00:00.200000Z"
    assert trace["trace"]["status"] == "succeeded"
    assert len(trace["runs"]) == 1
    run = trace["runs"][0]
    assert run["id"] == child_run
    assert run["parent_run_id"] == parent_run
    assert run["run_type"] == "tool"
    assert trace["trace"]["run_types"] == ["tool"]

    # Parent arrives later with an earlier start and later end.
    parent = span_json(
        span=SPAN_ROOT,
        name="agent.run",
        kind=1,
        start=START_NS - 1_000_000_000,
        end=END_NS + 1_000_000_000,
        attrs={"gen_ai.operation.name": s("invoke_agent")},
    )
    assert post_json(admin, api_key, json_body([parent])).status_code == 200
    drain()
    trace = get_trace(admin, project, TRACE)
    t = trace["trace"]
    assert t["root_run_id"] == parent_run
    assert t["name"] == "agent.run"
    assert t["start_time"] == "2026-02-28T23:59:59Z"
    assert t["end_time"] == "2026-03-01T00:00:02.500000Z"
    assert t["status"] == "succeeded"
    assert t["run_count"] == 2
    assert t["models"] == []
    assert t["run_types"] == ["agent", "tool"]
    assert t["metadata"]["root_run_name"] == "agent.run"
    assert t["thread_id"] is None
    # Runs ordered by start_time ASC: parent first, then child.
    assert [r["id"] for r in trace["runs"]] == [parent_run, child_run]
    assert trace["runs"][0]["parent_run_id"] is None
    assert trace["runs"][1]["parent_run_id"] == parent_run
    assert trace["runs"][0]["run_type"] == "agent"


def test_otlp_json_thread_precedence_sanitisation_and_invalid(admin, project, api_key, db, drain):
    # (attrs, expected thread)
    cases = [
        ({"opensmith.thread_id": "thread-valid_1.2:3"}, "thread-valid_1.2:3"),
        ({"opensmith.thread_id": "abc def/ghi"}, "abcdefghi"),
        ({"opensmith.thread_id": "", "session.id": "session-123"}, "session-123"),
        ({"opensmith.thread_id": "///", "session.id": "fallback-thread"}, "fallback-thread"),
        ({"gen_ai.conversation.id": "conv-99"}, "conv-99"),
        ({"opensmith.thread_id": "x" * 200, "session.id": "short-session"}, "short-session"),
        ({"session.id": "///", "opensmith.thread_id": "///"}, None),
    ]
    spans = []
    for idx, (attrs, _thread) in enumerate(cases):
        spans.append(
            span_json(
                trace=uuid.uuid4().hex,
                span=f"{idx + 1:016x}",
                name=f"thread-case-{idx}",
                attrs={k: s(v) for k, v in attrs.items()},
            )
        )
    resp = post_json(admin, api_key, json_body(spans))
    assert resp.status_code == 200 and resp.json() == {}
    drain()
    db.expire_all()
    runs = db.execute(select(Run).where(Run.project_id == uuid.UUID(project["id"]))).scalars().all()
    by_name = {r.name: r for r in runs}
    for idx, (_attrs, expected_thread) in enumerate(cases):
        run = by_name[f"thread-case-{idx}"]
        assert run.thread_id == expected_thread, (idx, run.thread_id)
    # Sanitisation / ignored notes are recorded in metadata.otlp.notes.
    assert any("sanitized" in n for n in by_name["thread-case-1"].metadata_["otlp"].get("notes", []))
    assert any("ignored" in n for n in by_name["thread-case-3"].metadata_["otlp"].get("notes", []))
    assert any("ignored" in n for n in by_name["thread-case-5"].metadata_["otlp"].get("notes", []))
    assert any("ignored" in n for n in by_name["thread-case-6"].metadata_["otlp"].get("notes", []))
    assert "notes" not in by_name["thread-case-0"].metadata_["otlp"]


def test_otlp_json_dedupe_reexport_is_idempotent(admin, project, api_key, drain):
    body = json_body(
        [
            span_json(
                name="dedupe.run",
                attrs={"gen_ai.operation.name": s("chat"), "gen_ai.usage.input_tokens": i(10)},
                status={"code": "STATUS_CODE_OK"},
            )
        ]
    )
    r1 = post_json(admin, api_key, body)
    assert r1.status_code == 200 and r1.json() == {}
    assert len(jobs()) == 1
    r2 = post_json(admin, api_key, body)
    assert r2.status_code == 200 and r2.json() == {}
    assert len(jobs()) == 1  # no new job
    drain()
    r3 = post_json(admin, api_key, body)  # re-export after processing
    assert r3.status_code == 200
    assert len(jobs()) == 1
    assert len(admin.client.get(f"/api/v1/traces?project_id={project['id']}").json()["items"]) == 1
    assert get_run(admin, project, f"{TRACE}-{SPAN_ROOT}")["status"] == "succeeded"


def test_otlp_json_partial_success_and_rejections(admin, project, api_key, override_settings, drain):
    override_settings(max_payload_bytes=2000)
    oversize_input = ("This is a long prompt value. " * 200)[:4000]
    valid_run = f"{TRACE}-{SPAN_ROOT}"
    spans = [
        span_json(name="valid.span", attrs={"gen_ai.operation.name": s("chat")}),
        span_json(trace="0" * 32, span="00000000000000d1", name="zero-trace"),
        span_json(trace="abcd", span="00000000000000d2", name="short-trace"),
        span_json(trace=TRACE, span="0" * 16, name="zero-span"),
        span_json(trace="zzzz", span="00000000000000d3", name="bad-trace"),
        span_json(
            trace=TRACE,
            span="00000000000000d4",
            name="too-big",
            attrs={"input.value": s(oversize_input)},
        ),
    ]
    resp = post_json(admin, api_key, json_body(spans))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["partialSuccess"]["rejectedSpans"] == "5"
    msg = body["partialSuccess"]["errorMessage"]
    assert "5 of 6 spans rejected" in msg
    assert "trace ID" in msg and "span ID" in msg
    assert "payload limit" in msg
    assert len(jobs()) == 1 and jobs()[0].run_id == valid_run
    stats = drain()
    assert stats["succeeded"] == 1 and stats["dead_letter"] == 0
    assert get_run(admin, project, valid_run)["status"] == "succeeded"
    assert admin.client.get(f"/api/v1/traces/{TRACE}?project_id={project['id']}").json()["trace"]["run_count"] == 1

    # All spans rejected -> still 200 with partialSuccess and no jobs.
    all_bad = json_body([span_json(trace="0" * 32, span="00000000000000e1", name="bad")])
    r2 = post_json(admin, api_key, all_bad)
    assert r2.status_code == 200
    assert r2.json()["partialSuccess"]["rejectedSpans"] == "1"
    assert len(jobs()) == 1


def test_otlp_json_gzip_and_base64_ids(admin, project, api_key, drain):
    # gzip-compressed OTLP/JSON with standard hex IDs.
    body = json_body([span_json(name="gzip.hex", attrs={"gen_ai.operation.name": s("chat")})])
    resp = post_json(admin, api_key, body, gzipped=True)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {}
    drain()
    run = get_run(admin, project, f"{TRACE}-{SPAN_ROOT}")
    assert run["name"] == "gzip.hex" and run["trace_id"] == TRACE

    # Base64-encoded IDs are accepted too (non-standard but tolerant).
    trace2 = uuid.uuid4().hex
    span2 = uuid.uuid4().hex[:16]
    body2 = json_body(
        [
            span_json(
                trace=base64.b64encode(bytes.fromhex(trace2)).decode(),
                span=base64.b64encode(bytes.fromhex(span2)).decode(),
                name="gzip.base64",
            )
        ]
    )
    resp2 = post_json(admin, api_key, body2, gzipped=True)
    assert resp2.status_code == 200 and resp2.json() == {}
    drain()
    assert get_run(admin, project, f"{trace2}-{span2}")["trace_id"] == trace2


def test_otlp_json_start_end_defaults_and_ok_unset_status(admin, project, api_key, db, drain):
    trace_hex = uuid.uuid4().hex
    spans = [
        span_json(trace=trace_hex, span="0000000000000001", name="no-times", start=0, end=0, status={"code": "STATUS_CODE_UNSET"}),
        span_json(trace=trace_hex, span="0000000000000002", name="ok-status", status={"code": "STATUS_CODE_OK"}),
    ]
    resp = post_json(admin, api_key, json_body(spans))
    assert resp.status_code == 200
    drain()
    db.expire_all()
    runs = db.execute(select(Run).where(Run.trace_id == trace_hex)).scalars().all()
    by_name = {r.name: r for r in runs}
    assert by_name["no-times"].status == "succeeded"
    assert by_name["no-times"].start_time is not None and by_name["no-times"].end_time is not None
    assert by_name["no-times"].error is None
    assert by_name["ok-status"].status == "succeeded" and by_name["ok-status"].error is None


# ---------------------------------------------------------------------------
# Protobuf
# ---------------------------------------------------------------------------


def _pb_request(*, with_bad_span=False, trace=TRACE, span=SPAN_ROOT, parent=None, gzip_unused=None):
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2
    from opentelemetry.proto.common.v1 import common_pb2
    from opentelemetry.proto.trace.v1 import trace_pb2

    req = trace_service_pb2.ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    rs.resource.attributes.add(key="service.name", value=common_pb2.AnyValue(string_value="pb-svc"))
    ss = rs.scope_spans.add()
    ss.scope.name = "pb-scope"
    ss.scope.version = "9.9"

    sp = ss.spans.add()
    sp.trace_id = bytes.fromhex(trace)
    sp.span_id = bytes.fromhex(span)
    if parent:
        sp.parent_span_id = bytes.fromhex(parent)
    sp.name = "pb.chat"
    sp.kind = trace_pb2.Span.SPAN_KIND_CLIENT
    sp.start_time_unix_nano = START_NS
    sp.end_time_unix_nano = END_NS
    sp.attributes.add(key="gen_ai.operation.name", value=common_pb2.AnyValue(string_value="chat"))
    sp.attributes.add(key="gen_ai.request.model", value=common_pb2.AnyValue(string_value="gpt-4o-mini"))
    sp.attributes.add(key="gen_ai.usage.input_tokens", value=common_pb2.AnyValue(int_value=100))
    sp.attributes.add(key="gen_ai.usage.output_tokens", value=common_pb2.AnyValue(int_value=20))
    sp.attributes.add(key="input.value", value=common_pb2.AnyValue(string_value="prompt text"))
    ev = sp.events.add()
    ev.name = "exception"
    ev.time_unix_nano = START_NS + 5_000_000
    ev.attributes.add(key="exception.type", value=common_pb2.AnyValue(string_value="ValueError"))
    ev.attributes.add(key="exception.message", value=common_pb2.AnyValue(string_value="pb boom"))
    sp.status.code = trace_pb2.Status.STATUS_CODE_ERROR
    sp.status.message = "pb failed"

    if with_bad_span:
        bad = ss.spans.add()
        bad.name = "bad.pb"
        bad.start_time_unix_nano = START_NS
        bad.end_time_unix_nano = END_NS
        # no trace/span id -> all zero -> rejected
    return req


def test_otlp_protobuf_full_mapping(admin, project, api_key, drain):
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2

    req = _pb_request()
    raw = req.SerializeToString()
    resp = admin.client.post(
        "/api/v1/otlp/v1/traces",
        headers={**api_key["headers"], "Content-Type": "application/x-protobuf"},
        content=raw,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/x-protobuf")
    out = trace_service_pb2.ExportTraceServiceResponse()
    out.ParseFromString(resp.content)
    assert out.partial_success.rejected_spans == 0
    assert out.partial_success.error_message == ""
    drain()
    run = get_run(admin, project, f"{TRACE}-{SPAN_ROOT}")
    assert run["name"] == "pb.chat" and run["run_type"] == "llm"
    assert run["status"] == "failed"
    assert run["error"] == {"message": "pb failed", "type": "ValueError"}
    assert run["model"] == "gpt-4o-mini" and run["provider"] is None
    assert run["token_usage"]["input_tokens"] == 100 and run["token_usage"]["total_tokens"] == 120
    assert run["inputs"] == {"input.value": "prompt text"}
    assert run["metadata"]["otlp"]["span_id"] == SPAN_ROOT
    assert run["metadata"]["otlp"]["span_kind"] == "CLIENT"
    assert run["metadata"]["otlp"]["resource"]["service.name"] == "pb-svc"
    assert run["metadata"]["otlp"]["scope"] == {"name": "pb-scope", "version": "9.9"}
    assert run["events"][0]["name"] == "exception"
    assert run["events"][0]["attributes"]["exception.type"] == "ValueError"
    assert run["cost_estimate"]["estimated_cost"] == pytest.approx(100 * 0.15 / 1e6 + 20 * 0.6 / 1e6)


def test_otlp_protobuf_partial_success_and_gzip(admin, project, api_key, drain):
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2

    req = _pb_request(with_bad_span=True)
    raw = req.SerializeToString()
    resp = admin.client.post(
        "/api/v1/otlp/v1/traces",
        headers={
            **api_key["headers"],
            "Content-Type": "application/x-protobuf",
            "Content-Encoding": "gzip",
        },
        content=gzip.compress(raw),
    )
    assert resp.status_code == 200, resp.text
    out = trace_service_pb2.ExportTraceServiceResponse()
    out.ParseFromString(resp.content)
    assert out.partial_success.rejected_spans == 1
    assert "invalid trace ID" in out.partial_success.error_message
    drain()
    assert get_run(admin, project, f"{TRACE}-{SPAN_ROOT}")["name"] == "pb.chat"


# ---------------------------------------------------------------------------
# Error handling / limits / auth
# ---------------------------------------------------------------------------


def test_otlp_errors_and_limits(admin, project, api_key, override_settings):
    valid = json.dumps(json_body([span_json()])).encode()
    hdr = {**api_key["headers"], "Content-Type": "application/json"}

    # Malformed JSON / non-object / no spans.
    assert admin.client.post("/api/v1/otlp/v1/traces", headers=hdr, content=b"{not json").status_code == 400
    assert admin.client.post("/api/v1/otlp/v1/traces", headers=hdr, content=b"[1,2]").status_code == 400
    r = admin.client.post("/api/v1/otlp/v1/traces", headers=hdr, content=b'{"resourceSpans": []}')
    assert r.status_code == 400 and r.json()["error"]["code"] == "validation_error"
    assert "no spans" in r.json()["error"]["message"]
    r = admin.client.post("/api/v1/otlp/v1/traces", headers=hdr, content=b'{"resourceSpans":[{"scopeSpans":[{"spans":[]}]}]}')
    assert r.status_code == 400
    # Unsupported content type.
    r = admin.client.post("/api/v1/otlp/v1/traces", headers={**api_key["headers"], "Content-Type": "text/plain"}, content=valid)
    assert r.status_code == 400 and r.json()["error"]["code"] == "validation_error"
    # Malformed protobuf.
    r = admin.client.post(
        "/api/v1/otlp/v1/traces",
        headers={**api_key["headers"], "Content-Type": "application/x-protobuf"},
        content=b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff",
    )
    assert r.status_code == 400
    # Invalid gzip / unsupported content-encoding.
    r = admin.client.post(
        "/api/v1/otlp/v1/traces",
        headers={**hdr, "Content-Encoding": "gzip"},
        content=b"not-gzip",
    )
    assert r.status_code == 400
    r = admin.client.post("/api/v1/otlp/v1/traces", headers={**hdr, "Content-Encoding": "br"}, content=valid)
    assert r.status_code == 400
    # Missing / invalid API key.
    r = admin.client.post("/api/v1/otlp/v1/traces", headers={"Content-Type": "application/json"}, content=valid)
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"
    r = admin.client.post(
        "/api/v1/otlp/v1/traces", headers={"Content-Type": "application/json", "X-API-Key": "nope"}, content=valid
    )
    assert r.status_code == 401

    # Body size limit (decompressed bytes count too).
    override_settings(otlp_max_body_bytes=1000)
    big = json.dumps(json_body([span_json(attrs={"input.value": s("x" * 3000)})])).encode()
    r = admin.client.post("/api/v1/otlp/v1/traces", headers=hdr, content=big)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"
    r = admin.client.post(
        "/api/v1/otlp/v1/traces",
        headers={**hdr, "Content-Encoding": "gzip"},
        content=gzip.compress(big),
    )
    assert r.status_code == 413
    assert jobs() == []


def test_otlp_archived_project_and_key_project_scoping(admin, project, api_key, make_project, make_key, db, drain):
    p2 = make_project("OTLP Project 2")
    key2 = make_key(p2["id"])
    trace_hex = uuid.uuid4().hex
    span_hex = "00000000000000f1"
    body = json_body([span_json(trace=trace_hex, span=span_hex, name="scoped.span")])
    assert post_json(admin, key2, body).status_code == 200
    drain()
    db.expire_all()
    run = db.execute(select(Run).where(Run.id == f"{trace_hex}-{span_hex}")).scalar_one()
    assert str(run.project_id) == p2["id"]
    assert admin.client.get(f"/api/v1/traces/{trace_hex}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/traces/{trace_hex}?project_id={p2['id']}").status_code == 200

    # Archived project rejects OTLP writes with 409.
    admin.client.patch(f"/api/v1/projects/{project['id']}", json={"status": "archived"})
    r = post_json(admin, api_key, json_body([span_json(trace=uuid.uuid4().hex, span="00000000000000f2")]))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "project_archived"


# ---------------------------------------------------------------------------
# Real OpenTelemetry SDK + OTLP HTTP exporter (protobuf) end-to-end
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_for_port(port: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def test_real_otel_sdk_exporter_end_to_end(admin, project, api_key, drain):
    """A real OpenTelemetry SDK + OTLPSpanExporter (http/protobuf) talks to uvicorn."""

    import uvicorn
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.trace import SpanKind, Status, StatusCode

    from app.main import app

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    assert _wait_for_port(port), "uvicorn did not start"

    exporter = None
    provider = None
    try:
        # NOTE: the Python exporter's constructor `endpoint` is the *full* traces
        # URL (the OTEL_EXPORTER_OTLP_ENDPOINT env base is what auto-appends
        # "/v1/traces").  Passing a base URL here would POST to /api/v1/otlp.
        exporter = OTLPSpanExporter(
            endpoint=f"http://127.0.0.1:{port}/api/v1/otlp/v1/traces",
            headers={"Authorization": f"Bearer {api_key['key']}"},
            timeout=10,
        )
        resource = Resource.create(
            {"service.name": "opensmith-e2e-svc", "deployment.environment": "test"}
        )
        provider = TracerProvider(
            resource=resource, active_span_processor=SimpleSpanProcessor(exporter)
        )
        tracer = provider.get_tracer("opensmith-e2e", "1.2.3")

        with tracer.start_as_current_span(
            "sdk.agent.run",
            kind=SpanKind.SERVER,
            attributes={
                "gen_ai.operation.name": "invoke_agent",
                "session.id": "sdk-thread-e2e",
                "custom.attribute": "hello",
                "custom.number": 42,
                "custom.bool": True,
                "custom.list": ["a", "b"],
            },
        ) as parent:
            parent_ctx = parent.get_span_context()
            with tracer.start_as_current_span(
                "sdk.llm.call",
                kind=SpanKind.CLIENT,
                attributes={
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": "gpt-4o-mini",
                    "gen_ai.system": "openai",
                    "gen_ai.usage.input_tokens": 100,
                    "gen_ai.usage.output_tokens": 20,
                    "input.value": "hello from the sdk",
                    "output.value": "hi there",
                },
            ) as child:
                child.add_event("gen_ai.content.prompt", {"prompt": "hello from the sdk"})
                try:
                    raise ValueError("sdk boom")
                except ValueError as exc:
                    child.record_exception(exc)
                child.set_status(Status(StatusCode.ERROR, "sdk failed"))
                child_ctx = child.get_span_context()
        provider.force_flush(timeout_millis=8000)
        provider.shutdown()

        trace_hex = f"{parent_ctx.trace_id:032x}"
        parent_span = f"{parent_ctx.span_id:016x}"
        child_span = f"{child_ctx.span_id:016x}"
        parent_run_id = f"{trace_hex}-{parent_span}"
        child_run_id = f"{trace_hex}-{child_span}"

        # Exporter returned 200 (simple processor would otherwise log/retry).
        stats = drain()
        assert stats["dead_letter"] == 0
        assert stats["succeeded"] >= 2

        detail = admin.client.get(f"/api/v1/traces/{trace_hex}?project_id={project['id']}")
        assert detail.status_code == 200, detail.text
        data = detail.json()
        t = data["trace"]
        assert t["name"] == "sdk.agent.run"
        assert t["root_run_id"] == parent_run_id
        assert t["status"] == "failed"  # child failed, parent succeeded
        assert t["thread_id"] == "sdk-thread-e2e"
        assert t["run_count"] == 2
        runs = {r["id"]: r for r in data["runs"]}
        assert set(runs) == {parent_run_id, child_run_id}

        p = runs[parent_run_id]
        assert p["run_type"] == "agent"
        assert p["status"] == "succeeded" and p["parent_run_id"] is None
        assert p["source"] == "otlp"
        assert p["thread_id"] == "sdk-thread-e2e"
        assert p["metadata"]["otlp"]["attributes"]["custom.attribute"] == "hello"
        assert p["metadata"]["otlp"]["attributes"]["custom.number"] == 42
        assert p["metadata"]["otlp"]["attributes"]["custom.bool"] is True
        assert p["metadata"]["otlp"]["attributes"]["custom.list"] == ["a", "b"]
        assert p["metadata"]["otlp"]["resource"]["service.name"] == "opensmith-e2e-svc"
        assert p["metadata"]["otlp"]["resource"]["deployment.environment"] == "test"
        assert p["metadata"]["otlp"]["scope"] == {"name": "opensmith-e2e", "version": "1.2.3"}
        assert p["metadata"]["otlp"]["span_id"] == parent_span
        assert p["metadata"]["otlp"]["span_kind"] == "SERVER"

        c = runs[child_run_id]
        assert c["run_type"] == "llm"
        assert c["status"] == "failed"
        assert c["parent_run_id"] == parent_run_id
        # The child span did not report a thread itself; it still belongs to the
        # trace's thread (thread detail includes it, see thread.run_count below).
        assert c["thread_id"] is None
        assert t["thread_id"] == "sdk-thread-e2e"
        assert c["model"] == "gpt-4o-mini" and c["provider"] == "openai"
        assert c["token_usage"]["input_tokens"] == 100 and c["token_usage"]["total_tokens"] == 120
        assert c["cost_estimate"]["status"] == "estimated"
        assert c["cost_estimate"]["estimated_cost"] == pytest.approx(0.000027)
        assert c["inputs"] == {"input.value": "hello from the sdk"}
        assert c["outputs"] == {"output.value": "hi there"}
        assert c["error"]["type"] == "ValueError"
        assert c["error"]["message"] == "sdk failed"  # status message wins
        assert "sdk boom" in c["error"]["stack"]
        assert any(e["name"] == "gen_ai.content.prompt" for e in c["events"])
        exc_events = [e for e in c["events"] if e["name"] == "exception"]
        assert exc_events and exc_events[0]["attributes"]["exception.type"] == "ValueError"
        # child ran inside the parent span: trace start == parent start and the
        # parent (which ends last) defines the trace end.
        assert t["start_time"] == p["start_time"]
        assert t["end_time"] == p["end_time"]
        assert t["end_time"] >= c["end_time"]
        # thread summary is available in trace detail.
        assert data["thread"]["id"] == "sdk-thread-e2e"
        assert data["thread"]["trace_count"] == 1
        assert data["thread"]["run_count"] == 2
    finally:
        try:
            if provider is not None:
                provider.shutdown()
        except Exception:
            pass
        try:
            if exporter is not None:
                exporter.shutdown()
        except Exception:
            pass
        server.should_exit = True
        thread.join(timeout=10)
