"""Batching, background auto-flush, flush/shutdown, bounded buffer, ordering and concurrency."""

from __future__ import annotations

import threading
import time

import pytest

from conftest import API_KEY, all_event_ids, batch_requests, emitted_events, feedback_requests
from opensmith import OpenSmithBufferFullError, OpenSmithSerializationError


def test_batch_splitting_preserves_order(make_client, server):
    client = make_client(batch_size=2, max_buffer_size=50)
    refs = [client.create_run(f"manual-{i}", "custom") for i in range(5)]
    assert client.pending_events == 5
    client.flush()

    requests = batch_requests(server)
    assert len(requests) == 3
    sizes = [len(r["body"]["events"]) for r in requests]
    assert sizes == [2, 2, 1]
    assert all(size <= 2 for size in sizes)
    batch_ids = [r["body"]["batch_id"] for r in requests]
    assert len(set(batch_ids)) == 3
    assert all(r["body"]["data_format_version"] == "1" for r in requests)

    flat = emitted_events(server)
    assert [e["run"]["id"] for e in flat] == [ref["id"] for ref in refs]
    assert len(set(all_event_ids(server))) == 5
    assert client.metrics["accepted"] == 5
    assert client.metrics["rejected"] == 0
    assert client.metrics["batches_sent"] == 3
    assert client.pending_events == 0


def test_ordering_create_update_end_across_batches(make_client, server):
    client = make_client(batch_size=2)
    a = client.create_run("run-a", "agent")
    b = client.create_run("run-b", "tool")
    client.update_run(a["id"], outputs={"step": 1})
    client.end_run(a["id"], outputs={"done": True})
    client.end_run(b["id"], status="failed", error={"message": "nope"})
    client.flush()

    flat = emitted_events(server)
    assert [(e["op"], e["run_id"] if e["op"] != "create" else e["run"]["id"]) for e in flat] == [
        ("create", a["id"]),
        ("create", b["id"]),
        ("update", a["id"]),
        ("end", a["id"]),
        ("end", b["id"]),
    ]
    assert len(batch_requests(server)) == 3


def test_auto_flush_by_interval(make_client, server):
    client = make_client(flush_interval=0.02, batch_size=100)
    with client.trace("auto") as trace:
        with trace.run("auto-run", run_type="custom") as run:
            run.set_outputs({"ok": True})

    # No explicit flush: the background reporter must deliver on its own.
    assert server.wait_for(lambda: client.metrics["accepted"] == 2, timeout=4.0)
    assert client.pending_events == 0
    assert run.status == "succeeded"
    events = emitted_events(server)
    assert [e["op"] for e in events] == ["create", "end"]
    assert events[1]["end"]["outputs"] == {"ok": True}


def test_auto_flush_when_batch_size_reached(make_client, server):
    client = make_client(flush_interval=60.0, batch_size=2)
    with client.trace("trigger") as trace:
        with trace.run("trigger-run", run_type="custom") as run:
            pass
    # create+end == batch_size -> background thread wakes immediately without flush().
    assert server.wait_for(lambda: client.metrics["accepted"] == 2, timeout=4.0)
    assert client.pending_events == 0
    assert len(batch_requests(server)) == 1


def test_flush_is_synchronous_and_drains_everything(make_client, server):
    client = make_client(flush_interval=60.0, batch_size=2)
    for i in range(5):
        client.create_run(f"r{i}", "custom")
    assert client.pending_events == 5
    assert batch_requests(server) == []
    client.flush()
    assert client.pending_events == 0
    assert client.metrics["accepted"] == 5
    assert len(batch_requests(server)) == 3


def test_shutdown_flushes_and_is_idempotent(make_client, server):
    client = make_client(flush_interval=60.0)
    with client.trace("shutdown") as trace:
        with trace.run("shutdown-run", run_type="custom") as run:
            pass
    assert batch_requests(server) == []
    client.shutdown()
    assert client.metrics["accepted"] == 2
    assert client.pending_events == 0
    assert client.closed is True
    assert client._http is not None and client._http.is_closed
    first_requests = list(server.requests)

    client.shutdown()
    client.shutdown()
    client.close()
    client.flush()
    assert server.requests == first_requests
    assert client.metrics["accepted"] == 2

    # Events produced after shutdown are dropped and counted, never sent.
    client.create_run("after-shutdown", "custom")
    assert client.metrics["dropped_events"] == 1
    client.shutdown()
    assert len(server.requests) == len(first_requests)


def test_shutdown_without_events_does_not_start_thread_or_send(make_client, server):
    client = make_client()
    assert client._thread is None
    client.shutdown()
    assert client._thread is None
    assert server.requests == []
    assert client.closed is True


def test_concurrent_shutdown_flushes_once(make_client, server):
    client = make_client(flush_interval=60.0, batch_size=100)
    for i in range(6):
        client.create_run(f"r{i}", "custom")
    barrier = threading.Barrier(5)
    errors: list[BaseException] = []

    def worker():
        try:
            barrier.wait(timeout=3)
            client.shutdown()
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert errors == []
    assert all(not t.is_alive() for t in threads)
    assert len(batch_requests(server)) == 1
    assert client.metrics["accepted"] == 6
    assert len(set(all_event_ids(server))) == 6


def test_background_and_manual_flush_no_duplicates(make_client, server):
    client = make_client(flush_interval=0.005, batch_size=3, max_buffer_size=500)
    event_ids: list[str] = []
    for i in range(24):
        ref = client.create_run(f"bg-{i}", "custom")
        event_ids.append(ref["event_id"])
        if i % 4 == 0:
            time.sleep(0.003)

    flush_errors: list[BaseException] = []

    def flusher():
        try:
            for _ in range(4):
                client.flush()
                time.sleep(0.002)
        except BaseException as exc:  # pragma: no cover
            flush_errors.append(exc)

    threads = [threading.Thread(target=flusher) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    client.flush()
    assert flush_errors == []

    sent = all_event_ids(server)
    # Every event exactly once, no duplicates, and every batch respected batch_size.
    assert sorted(sent) == sorted(event_ids)
    assert len(sent) == len(set(sent)) == 24
    assert all(len(r["body"]["events"]) <= 3 for r in batch_requests(server))
    assert client.metrics["accepted"] == 24
    assert client.metrics["rejected"] == 0
    assert client.pending_events == 0


def test_parallel_producers_flush_no_loss_no_duplicates(make_client, server):
    client = make_client(flush_interval=60.0, batch_size=4, max_buffer_size=500)
    expected: list[str] = []
    lock = threading.Lock()
    errors: list[BaseException] = []

    def producer(worker_id: int):
        try:
            for i in range(6):
                ref = client.create_run(f"w{worker_id}-{i}", "custom")
                with lock:
                    expected.append(ref["event_id"])
                if i % 2 == 0:
                    client.flush()
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=producer, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    client.flush()
    assert errors == []
    sent = all_event_ids(server)
    assert sorted(sent) == sorted(expected)
    assert len(sent) == len(set(sent)) == 24
    assert client.metrics["accepted"] == 24
    assert client.metrics["rejected"] == 0
    assert client.pending_events == 0


def test_buffer_overflow_drops_new_events_and_counts(make_client, server):
    errors: list[object] = []
    client = make_client(max_buffer_size=2, batch_size=10, flush_interval=60.0, on_error=errors.append)
    refs = [client.create_run(f"overflow-{i}", "custom") for i in range(4)]

    assert client.pending_events == 2
    assert len(client._queue) == 2
    assert client.metrics["dropped_events"] == 2
    assert client.metrics["accepted"] == 0
    assert len(errors) == 2
    assert all(isinstance(err, OpenSmithBufferFullError) for err in errors)
    assert client.last_error is errors[-1]
    assert errors[0].op == "create"
    assert errors[0].capacity == 2

    client.flush()
    assert client.metrics["accepted"] == 2
    assert client.metrics["dropped_events"] == 2
    assert client.metrics["rejected"] == 0
    sent = emitted_events(server)
    assert [e["run"]["id"] for e in sent] == [refs[0]["id"], refs[1]["id"]]
    assert client.pending_events == 0


def test_buffer_overflow_on_run_lifecycle_keeps_memory_bounded(make_client, server):
    client = make_client(max_buffer_size=2, batch_size=10, flush_interval=60.0)
    with client.trace("tiny") as trace:
        with trace.run("a", run_type="custom") as a:
            a.add_event("evt")  # update op dropped (queue full after create+update?)
        with trace.run("b", run_type="custom") as b:
            b.add_event("evt")
    # Bounded: never more than 2 events buffered at once.
    assert len(client._queue) <= 2
    assert client.metrics["dropped_events"] >= 1
    client.flush()
    assert client.pending_events == 0
    assert client.metrics["accepted"] + client.metrics["dropped_events"] >= 4


def test_serialization_error_is_terminal_for_batch(make_client, server):
    errors: list[object] = []
    client = make_client(on_error=errors.append, max_retries=2)
    ok = client.create_run("serializable", "custom")
    client.flush()
    assert client.metrics["accepted"] == 1
    assert len(batch_requests(server)) == 1

    bad = client.create_run("bad", "custom")
    client.flush()
    assert client.metrics["accepted"] == 2
    assert len(batch_requests(server)) == 2

    client.update_run(bad["id"], outputs={"bad": object()})
    client.flush()  # must not raise, must not retry, must not send a broken request
    assert len(batch_requests(server)) == 2
    assert client.metrics["accepted"] == 2
    assert client.metrics["rejected"] == 1
    assert client.metrics["retries"] == 0
    assert client.pending_events == 0
    assert len(errors) == 1
    assert isinstance(errors[0], OpenSmithSerializationError)
    assert errors[0].event_ids
    assert client.last_error is errors[0]
    assert ok["id"] != bad["id"]


def test_atexit_callback_flushes(make_client, server):
    client = make_client(flush_interval=60.0)
    with client.trace("atexit") as trace:
        with trace.run("atexit-run", run_type="custom") as run:
            run.set_outputs({"bye": True})
    callback = client._atexit_cb
    assert callback is not None
    assert batch_requests(server) == []
    callback()  # simulate interpreter exit without explicit shutdown()
    assert client.metrics["accepted"] == 2
    assert client.closed is True
    assert len(batch_requests(server)) == 1
    callback()  # safe / idempotent
    assert len(batch_requests(server)) == 1


def test_feedback_not_sent_through_batch_queue(make_client, server):
    client = make_client()
    with client.trace("fb") as trace:
        with trace.run("fb-run", run_type="custom") as run:
            pass
    client.flush()
    client.feedback(run.id, "quality", 1, "helpful")
    assert len(batch_requests(server)) == 1
    assert len(feedback_requests(server)) == 1
    assert client.metrics["accepted"] == 2
