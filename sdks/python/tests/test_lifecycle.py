"""Run/Trace lifecycle, nesting, exception capture, metadata and thread propagation."""

from __future__ import annotations

import re

import pytest

from conftest import API_KEY, all_event_ids, batch_requests, emitted_events
from opensmith import OpenSmithConfigError, OpenSmithError

HEX32 = re.compile(r"^[0-9a-f]{32}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def test_normal_run_lifecycle_wire_format(make_client, server):
    client = make_client()
    with client.trace("support-turn", thread_id="support-thread-1") as trace:
        assert trace.name == "support-turn"
        assert trace.id == trace.trace_id
        with trace.run(
            "support-agent",
            run_type="agent",
            inputs={"question": "Where is my order?"},
            metadata={"simulated": True},
            tags=["demo"],
            model="mock-llm-v1",
            provider="mock",
        ) as run:
            run.add_metadata("turn", 1)
            run.set_inputs({"question": "Where is my order?"})
            run.set_outputs({"answer": "It ships today."})
            event_id = run.add_event("tool.call", attributes={"tool": "lookup_order", "order_id": "A-1"})
            run.set_token_usage(input_tokens=12, output_tokens=8, cached_tokens=2)
            run.set_tags(["demo", "turn-1"])
            assert HEX32.match(run.id)
            assert run.status == "running"
            assert run.duration_ms is not None and run.duration_ms >= 0
            assert run.thread_id == "support-thread-1"

    client.flush()
    assert run.status == "succeeded"
    assert run.duration_ms is not None and run.duration_ms >= 0
    assert run.started_at and run.ended_at and run.ended_at >= run.started_at
    assert run.trace_id == trace.trace_id
    assert run.parent_run_id is None
    assert run.thread_id == "support-thread-1"

    requests = batch_requests(server)
    assert len(requests) == 1
    request = requests[0]
    assert request["method"] == "POST"
    assert request["path"] == "/api/v1/runs/batch"
    assert request["url"] == "http://opensmith.test/api/v1/runs/batch"
    assert request["headers"]["authorization"] == f"Bearer {API_KEY}"
    assert request["headers"]["content-type"] == "application/json"
    assert request["headers"]["accept"] == "application/json"
    assert request["headers"]["user-agent"].startswith("opensmith-python/")

    body = request["body"]
    assert body["data_format_version"] == "1"
    assert UUID_RE.match(body["batch_id"])
    events = body["events"]
    assert [e["op"] for e in events] == ["create", "update", "update", "end"]
    assert all(UUID_RE.match(e["event_id"]) for e in events)
    assert len(set(e["event_id"] for e in events)) == 4

    create = events[0]["run"]
    assert create["id"] == run.id
    assert HEX32.match(create["id"])
    assert create["trace_id"] == trace.trace_id
    assert HEX32.match(create["trace_id"])
    assert create["parent_run_id"] is None
    assert create["thread_id"] == "support-thread-1"
    assert create["name"] == "support-agent"
    assert create["run_type"] == "agent"
    assert create["status"] == "running"
    assert create["source"] == "sdk"
    assert create["start_time"].endswith("Z")
    assert create["inputs"] == {"question": "Where is my order?"}
    assert create["outputs"] == {}
    assert create["metadata"] == {"simulated": True}
    assert create["tags"] == ["demo"]
    assert create["events"] == []
    assert create["model"] == "mock-llm-v1"
    assert create["provider"] == "mock"
    assert "token_usage" not in create

    inputs_update, event_update = events[1], events[2]
    assert inputs_update["run_id"] == run.id
    assert inputs_update["patch"] == {"inputs": {"question": "Where is my order?"}}
    assert event_update["run_id"] == run.id
    assert event_update["patch"]["events"][0]["event_id"] == event_id
    assert event_update["patch"]["events"][0]["name"] == "tool.call"
    assert event_update["patch"]["events"][0]["attributes"] == {"tool": "lookup_order", "order_id": "A-1"}
    assert event_update["patch"]["events"][0]["time"].endswith("Z")

    end = events[3]["end"]
    assert events[3]["run_id"] == run.id
    assert end["status"] == "succeeded"
    assert end["end_time"].endswith("Z")
    assert end["outputs"] == {"answer": "It ships today."}
    assert end["metadata"] == {"simulated": True, "turn": 1}
    assert end["tags"] == ["demo", "turn-1"]
    assert end["model"] == "mock-llm-v1"
    assert end["provider"] == "mock"
    assert end["token_usage"] == {
        "input_tokens": 12,
        "output_tokens": 8,
        "total_tokens": 20,
        "cached_tokens": 2,
        "reasoning_tokens": 0,
    }
    assert "inputs" not in end  # inputs travel via the update op
    assert "error" not in end
    assert [e["event_id"] for e in end["events"]] == [event_id]

    assert client.metrics == {
        "accepted": 4,
        "rejected": 0,
        "dropped_events": 0,
        "retries": 0,
        "batches_sent": 1,
    }
    assert client.pending_events == 0
    assert client.last_error is None

    # Flushing again after a clean drain sends nothing.
    client.flush()
    assert len(batch_requests(server)) == 1


def test_exception_capture_failed_run_and_reraise(make_client, server):
    client = make_client()

    class ToolBoom(RuntimeError):
        code = "E_TOOL"

    with pytest.raises(ToolBoom, match="tool exploded"):
        with client.trace("failing-turn", thread_id="thread-fail") as trace:
            with trace.run("agent", run_type="agent") as agent:
                with trace.run("tool", run_type="tool") as tool:
                    raise ToolBoom("tool exploded")

    assert tool.status == "failed"
    assert agent.status == "failed"  # the exception also escaped the parent
    client.flush()

    events = emitted_events(server)
    assert [e["op"] for e in events] == ["create", "create", "end", "end"]
    agent_create, tool_create, tool_end, agent_end = events
    assert agent_create["run"]["parent_run_id"] is None
    assert tool_create["run"]["parent_run_id"] == agent.id
    assert tool_create["run"]["trace_id"] == trace.trace_id

    assert tool_end["run_id"] == tool.id
    assert tool_end["end"]["status"] == "failed"
    error = tool_end["end"]["error"]
    assert error["type"] == "ToolBoom"
    assert error["message"] == "tool exploded"
    assert error["code"] == "E_TOOL"
    assert "ToolBoom: tool exploded" in error["stack"]
    assert "raise ToolBoom" in error["stack"]
    assert agent_end["run_id"] == agent.id
    assert agent_end["end"]["status"] == "failed"
    assert agent_end["end"]["error"]["type"] == "ToolBoom"
    assert client.metrics["accepted"] == 4
    assert client.metrics["rejected"] == 0


def test_caught_child_exception_lets_parent_succeed(make_client, server):
    client = make_client()
    with client.trace("handled-error", thread_id="thread-handled") as trace:
        with trace.run("agent", run_type="agent") as agent:
            try:
                with trace.run("tool", run_type="tool") as tool:
                    raise ValueError("bad tool output")
            except ValueError:
                pass
            with trace.run("llm", run_type="llm") as llm:
                llm.set_outputs({"text": "recovered"})

    client.flush()
    assert tool.status == "failed"
    assert llm.status == "succeeded"
    assert agent.status == "succeeded"
    events = emitted_events(server)
    by_run = {}
    for event in events:
        if event["op"] == "end":
            by_run[event["run_id"]] = event["end"]
    assert by_run[tool.id]["status"] == "failed"
    assert by_run[tool.id]["error"]["message"] == "bad tool output"
    assert by_run[agent.id]["status"] == "succeeded"
    assert "error" not in by_run[agent.id]
    assert by_run[llm.id]["outputs"] == {"text": "recovered"}


def test_nested_runs_auto_parent_linking_and_threads(make_client, server):
    client = make_client()
    re_hex = HEX32
    with client.trace("nested-turn", thread_id="thread-xyz") as trace:
        with trace.run("agent", run_type="agent") as agent:
            with trace.run("llm", run_type="llm", model="m1", provider="p1") as llm:
                llm.set_token_usage(input_tokens=5, output_tokens=7)
            # client.run() inside an active trace joins the trace and auto-links parent.
            with client.run("tool", run_type="tool") as tool:
                with trace.run("retriever", run_type="retriever") as retriever:
                    pass

    client.flush()
    assert {agent.trace_id, llm.trace_id, tool.trace_id, retriever.trace_id} == {trace.trace_id}
    assert re_hex.match(trace.trace_id)
    assert {agent.thread_id, llm.thread_id, tool.thread_id, retriever.thread_id} == {"thread-xyz"}
    assert agent.parent_run_id is None
    assert llm.parent_run_id == agent.id
    assert tool.parent_run_id == agent.id
    assert retriever.parent_run_id == tool.id
    assert tool.trace_id == trace.trace_id

    events = emitted_events(server)
    creates = {e["run"]["name"]: e["run"] for e in events if e["op"] == "create"}
    assert creates["agent"]["parent_run_id"] is None
    assert creates["llm"]["parent_run_id"] == agent.id
    assert creates["tool"]["parent_run_id"] == agent.id
    assert creates["retriever"]["parent_run_id"] == tool.id
    ends = [e for e in events if e["op"] == "end"]
    assert [e["run_id"] for e in ends] == [llm.id, retriever.id, tool.id, agent.id]
    llm_end = next(e["end"] for e in ends if e["run_id"] == llm.id)
    assert llm_end["token_usage"]["total_tokens"] == 12


def test_nested_trace_is_isolated_then_outer_resumes(make_client, server):
    client = make_client()
    with client.trace("outer", thread_id="outer-thread") as outer:
        with outer.run("outer-agent", run_type="agent") as outer_agent:
            with client.trace("inner", thread_id="inner-thread") as inner:
                with inner.run("inner-agent", run_type="agent") as inner_agent:
                    pass
            with outer.run("outer-child", run_type="tool") as outer_child:
                pass
    client.flush()

    assert inner_agent.trace_id == inner.trace_id != outer.trace_id
    assert inner_agent.thread_id == "inner-thread"
    assert inner_agent.parent_run_id is None
    assert outer_child.trace_id == outer.trace_id
    assert outer_child.thread_id == "outer-thread"
    assert outer_child.parent_run_id == outer_agent.id
    assert outer_agent.parent_run_id is None


def test_thread_defaults_explicit_and_run_outside_trace(make_client, server):
    client = make_client()
    with client.trace("default-thread") as t1:
        with t1.run("a", run_type="custom") as a:
            pass
    assert UUID_RE.match(t1.thread_id)
    assert a.thread_id == t1.thread_id
    assert UUID_RE.match(a.thread_id)

    with client.trace("explicit-thread", thread_id="conversation:42") as t2:
        with t2.run("a", run_type="custom") as a2:
            pass
        with t2.run("override", run_type="custom", thread_id="other-thread-7") as a3:
            pass
        with t2.run("no-thread", run_type="custom", thread_id=None) as a4:
            pass
    assert a2.thread_id == "conversation:42"
    assert a3.thread_id == "other-thread-7"
    assert a3.trace_id == t2.trace_id
    assert a4.thread_id is None

    # Outside any trace: fresh trace + thread UUID, no parent.
    with client.run("solo", run_type="custom") as solo:
        pass
    assert HEX32.match(solo.trace_id)
    assert UUID_RE.match(solo.thread_id)
    assert solo.parent_run_id is None
    assert solo.trace_id != t1.trace_id and solo.trace_id != t2.trace_id

    # Explicit parent outside a trace is respected.
    with client.run("explicit-child", run_type="custom", trace_id=solo.trace_id, parent_run_id=solo.id) as ec:
        pass
    assert ec.trace_id == solo.trace_id
    assert ec.parent_run_id == solo.id

    client.flush()
    events = emitted_events(server)
    creates = {e["run"]["name"]: e["run"] for e in events if e["op"] == "create"}
    assert creates["solo"]["parent_run_id"] is None
    assert UUID_RE.match(creates["solo"]["thread_id"])
    assert creates["no-thread"]["thread_id"] is None
    assert creates["explicit-child"]["parent_run_id"] == solo.id


def test_token_usage_model_provider_metadata_helpers(make_client, server):
    client = make_client()
    with client.trace("meta", thread_id="meta-thread") as trace:
        with trace.run("run", run_type="llm", metadata={"initial": "yes"}, tags=["a"]) as run:
            run.set_metadata({"m1": 1})
            run.add_metadata("m2", 2)
            run.add_metadata({"m3": 3})
            run.set_token_usage(
                {"input_tokens": 100, "output_tokens": 50, "cached_tokens": 20, "reasoning_tokens": 5}
            )
            run.set_model("gpt-x", "openai")
            run.set_tags(["x", "y"])
            run.add_tags("z", "x")
    client.flush()

    end = next(e["end"] for e in emitted_events(server) if e["op"] == "end")
    assert end["token_usage"] == {
        "input_tokens": 100,
        "output_tokens": 50,
        "total_tokens": 150,
        "cached_tokens": 20,
        "reasoning_tokens": 5,
    }
    assert end["metadata"] == {"initial": "yes", "m1": 1, "m2": 2, "m3": 3}
    assert end["tags"] == ["x", "y", "z"]
    assert end["model"] == "gpt-x"
    assert end["provider"] == "openai"

    # Explicit total_tokens is preserved; a later partial set merges.
    with client.run("second", run_type="llm") as run2:
        run2.set_token_usage(input_tokens=10, output_tokens=5, total_tokens=99)
        run2.set_token_usage(output_tokens=6)
    client.flush()
    end2 = next(e["end"] for e in emitted_events(server) if e["op"] == "end" and e["run_id"] == run2.id)
    assert end2["token_usage"] == {
        "input_tokens": 10,
        "output_tokens": 6,
        "total_tokens": 99,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }


def test_run_end_explicit_and_idempotent(make_client, server):
    client = make_client()
    with client.trace("explicit-end") as trace:
        with trace.run("job", run_type="chain") as run:
            run.set_outputs({"partial": True})
            first = run.end("failed", error={"message": "bad input", "type": "ValidationError"})
            assert isinstance(first, str)
            assert run.status == "failed"
            assert run.duration_ms is not None
            assert run.end("succeeded") is None  # already ended -> idempotent no-op
    client.flush()

    events = emitted_events(server)
    assert [e["op"] for e in events] == ["create", "end"]
    end = events[1]["end"]
    assert end["status"] == "failed"
    assert end["outputs"] == {"partial": True}
    assert end["error"] == {"message": "bad input", "type": "ValidationError"}
    assert client.metrics["accepted"] == 2


def test_mutators_after_end_raise(make_client):
    client = make_client()
    with client.trace("guards") as trace:
        with trace.run("job", run_type="custom") as run:
            run.end()
    with pytest.raises(OpenSmithError):
        run.set_outputs({})
    with pytest.raises(OpenSmithError):
        run.add_event("late")
    assert run.end() is None  # ending an already-ended run is an idempotent no-op


def test_run_update_mirrors_into_end_snapshot(make_client, server):
    client = make_client()
    with client.trace("update") as trace:
        with trace.run("job", run_type="chain", outputs={"v": 0}) as run:
            event_id = run.update(outputs={"v": 1}, status="failed")
            assert isinstance(event_id, str)
            run.update(metadata={"patched": True}, tags=["p"], token_usage={"input_tokens": 9})
            run.add_event("after-update", attributes={"k": "v"})
    client.flush()

    events = emitted_events(server)
    assert [e["op"] for e in events] == ["create", "update", "update", "update", "end"]
    assert events[1]["patch"] == {"outputs": {"v": 1}, "status": "failed"}
    assert events[3]["patch"]["events"][0]["name"] == "after-update"
    end = events[-1]["end"]
    assert end["status"] == "failed"  # pending terminal status from update()
    assert end["outputs"] == {"v": 1}
    assert end["metadata"] == {"patched": True}
    assert end["tags"] == ["p"]
    assert end["token_usage"]["input_tokens"] == 9
    assert [e["name"] for e in end["events"]] == ["after-update"]


def test_run_update_validation(make_client):
    client = make_client()
    with client.trace("bad-update") as trace:
        with trace.run("job", run_type="custom") as run:
            with pytest.raises(OpenSmithConfigError):
                run.update()
            with pytest.raises(OpenSmithConfigError):
                run.update(bogus=1)
            with pytest.raises(OpenSmithConfigError):
                run.update(status="not-a-status")
    client.flush()


def test_explicit_create_update_end_lower_level(make_client, server):
    client = make_client()
    ref = client.create_run("manual", "chain", inputs={"x": 1}, metadata={"k": "v"})
    assert HEX32.match(ref["id"])
    assert HEX32.match(ref["trace_id"])
    assert UUID_RE.match(ref["thread_id"])
    assert UUID_RE.match(ref["event_id"])

    atomic = client.create_run(
        "atomic",
        "tool",
        status="succeeded",
        start_time="2026-01-01T00:00:00.000Z",
        end_time="2026-01-01T00:00:01.500Z",
        outputs={"ok": True},
        thread_id=None,
    )
    assert atomic["thread_id"] is None

    upd = client.update_run(ref["id"], outputs={"partial": True}, token_usage={"input_tokens": 3})
    assert upd["run_id"] == ref["id"] and UUID_RE.match(upd["event_id"])
    end = client.end_run(
        ref["id"],
        "succeeded",
        outputs={"done": True},
        token_usage={"output_tokens": 4},
        events=[{"name": "final"}],
    )
    assert end["status"] == "succeeded"
    client.flush()

    events = emitted_events(server)
    assert [e["op"] for e in events] == ["create", "create", "update", "end"]
    manual_create = events[0]["run"]
    assert manual_create["id"] == ref["id"]
    assert manual_create["trace_id"] == ref["trace_id"]
    assert manual_create["thread_id"] == ref["thread_id"]
    assert manual_create["parent_run_id"] is None
    assert manual_create["inputs"] == {"x": 1}
    assert manual_create["metadata"] == {"k": "v"}
    assert manual_create["status"] == "running"

    atomic_create = events[1]["run"]
    assert atomic_create["status"] == "succeeded"
    assert atomic_create["start_time"] == "2026-01-01T00:00:00.000Z"
    assert atomic_create["end_time"] == "2026-01-01T00:00:01.500Z"
    assert atomic_create["thread_id"] is None
    assert atomic_create["outputs"] == {"ok": True}

    assert events[2]["patch"] == {"outputs": {"partial": True}, "token_usage": {"input_tokens": 3}}
    end_payload = events[3]["end"]
    assert end_payload["status"] == "succeeded"
    assert end_payload["outputs"] == {"done": True}
    # end_run sends partial token usage so the server can shallow-merge it.
    assert end_payload["token_usage"] == {"output_tokens": 4}
    assert end_payload["events"][0]["name"] == "final"
    assert "input_tokens" not in end_payload["token_usage"]
    assert client.metrics["accepted"] == 4


def test_explicit_lifecycle_validation(make_client):
    client = make_client()
    with pytest.raises(OpenSmithConfigError):
        client.create_run("x", "not-a-run-type")
    with pytest.raises(OpenSmithConfigError):
        client.create_run("x", status="done")
    with pytest.raises(OpenSmithConfigError):
        client.update_run("run-12345678")
    with pytest.raises(OpenSmithConfigError):
        client.update_run("run-12345678", bogus="x")
    with pytest.raises(OpenSmithConfigError):
        client.end_run("run-12345678", status="running")
    with pytest.raises(OpenSmithConfigError):
        client.end_run("bad id", status="succeeded")


def test_initial_events_in_create(make_client, server):
    client = make_client()
    ref = client.create_run(
        "with-events",
        "tool",
        events=[{"name": "started", "attributes": {"a": 1}}, {"event_id": "fixed-event-id", "name": "fixed"}],
    )
    client.flush()
    create = emitted_events(server)[0]["run"]
    assert [e["name"] for e in create["events"]] == ["started", "fixed"]
    assert create["events"][1]["event_id"] == "fixed-event-id"
    assert create["events"][0]["event_id"]
    assert ref["id"] == create["id"]


def test_auto_generated_event_ids_unique(make_client, server):
    client = make_client()
    with client.trace("ids") as trace:
        with trace.run("job", run_type="custom") as run:
            ids = {run.add_event("e", {"i": i}) for i in range(5)}
    client.flush()
    assert len(ids) == 5
    assert len(set(all_event_ids(server))) == len(all_event_ids(server))
