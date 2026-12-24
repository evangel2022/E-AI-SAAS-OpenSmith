import { describe, expect, it } from "vitest";

import {
  OpenSmithBufferFullError,
  OpenSmithSerializationError,
  type Run,
} from "../src/index.js";
import {
  allEventIds,
  batchRequests,
  emittedEvents,
  feedbackRequests,
  useHarness,
} from "./harness.js";

const h = useHarness();

describe("batching, flush/shutdown and bounded buffer", () => {
  it("splits events into batches of batchSize, preserving order", async () => {
    const client = h.makeClient({ batchSize: 2, maxBufferSize: 50 });
    const refs = Array.from({ length: 5 }, (_, i) => client.createRun({ name: `manual-${i}` }));
    expect(client.pendingEvents).toBe(5);
    await client.flush();

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(3);
    expect(requests.map((r) => r.body.events.length)).toEqual([2, 2, 1]);
    expect(requests.every((r) => r.body.events.length <= 2)).toBe(true);
    expect(new Set(requests.map((r) => r.body.batch_id)).size).toBe(3);
    expect(requests.every((r) => r.body.data_format_version === "1")).toBe(true);

    const flat = emittedEvents(h.server);
    expect(flat.map((e) => e.run.id)).toEqual(refs.map((r) => r.id));
    expect(new Set(allEventIds(h.server)).size).toBe(5);
    expect(client.metrics.accepted).toBe(5);
    expect(client.metrics.rejected).toBe(0);
    expect(client.metrics.batchesSent).toBe(3);
    expect(client.pendingEvents).toBe(0);
  });

  it("keeps create -> update -> end ordering per run across batches", async () => {
    const client = h.makeClient({ batchSize: 2 });
    const a = client.createRun({ name: "run-a", runType: "agent" });
    const b = client.createRun({ name: "run-b", runType: "tool" });
    client.updateRun(a.id, { outputs: { step: 1 } });
    client.endRun(a.id, { outputs: { done: true } });
    client.endRun(b.id, "failed", { error: { message: "nope" } });
    await client.flush();

    const flat = emittedEvents(h.server);
    expect(flat.map((e) => [e.op, e.op === "create" ? e.run.id : e.run_id])).toEqual([
      ["create", a.id],
      ["create", b.id],
      ["update", a.id],
      ["end", a.id],
      ["end", b.id],
    ]);
    expect(batchRequests(h.server)).toHaveLength(3);
  });

  it("auto-flushes on the background interval without an explicit flush", async () => {
    const client = h.makeClient({ flushIntervalMs: 20, batchSize: 100 });
    await client.trace({ name: "auto" }, async (trace) => {
      await trace.run({ name: "auto-run" }, async (run) => {
        run.setOutputs({ ok: true });
      });
    });
    expect(await h.server.waitFor(() => client.metrics.accepted === 2)).toBe(true);
    expect(client.pendingEvents).toBe(0);
    const events = emittedEvents(h.server);
    expect(events.map((e) => e.op)).toEqual(["create", "end"]);
    expect(events[1].end.outputs).toEqual({ ok: true });
  });

  it("auto-flushes immediately when batchSize is reached", async () => {
    const client = h.makeClient({ flushIntervalMs: 60_000, batchSize: 2 });
    await client.trace({ name: "trigger" }, async (trace) => {
      await trace.run({ name: "trigger-run" }, async () => {
        // create + end = batchSize -> background drain scheduled without flush()
      });
    });
    expect(await h.server.waitFor(() => client.metrics.accepted === 2)).toBe(true);
    expect(client.pendingEvents).toBe(0);
    expect(batchRequests(h.server)).toHaveLength(1);
  });

  it("flush() awaits draining every buffered event and can be called repeatedly", async () => {
    const client = h.makeClient({ batchSize: 2 });
    for (let i = 0; i < 5; i += 1) client.createRun({ name: `r${i}` });
    expect(client.pendingEvents).toBe(5);
    expect(batchRequests(h.server)).toHaveLength(0);
    await client.flush();
    expect(client.pendingEvents).toBe(0);
    expect(client.metrics.accepted).toBe(5);
    expect(batchRequests(h.server)).toHaveLength(3);
    await client.flush();
    expect(batchRequests(h.server)).toHaveLength(3);
  });

  it("shutdown() flushes, stops the timer and is idempotent", async () => {
    const client = h.makeClient();
    await client.trace({ name: "shutdown" }, async (trace) => {
      await trace.run({ name: "shutdown-run" }, async () => {});
    });
    expect(batchRequests(h.server)).toHaveLength(0);
    await client.shutdown();
    expect(client.metrics.accepted).toBe(2);
    expect(client.pendingEvents).toBe(0);
    expect(client.closed).toBe(true);
    const count = h.server.requests.length;
    expect(count).toBe(1);

    await client.shutdown();
    await client.shutdown();
    await client.flush();
    expect(h.server.requests).toHaveLength(count);
    expect(client.metrics.accepted).toBe(2);

    // Events produced after shutdown are dropped and counted, never sent.
    client.createRun({ name: "after-shutdown" });
    expect(client.droppedEvents).toBe(1);
    await client.shutdown();
    expect(h.server.requests).toHaveLength(count);
  });

  it("shutdown without events sends nothing and is safe", async () => {
    const client = h.makeClient();
    await client.shutdown();
    expect(h.server.requests).toHaveLength(0);
    expect(client.closed).toBe(true);
    await client.shutdown();
    expect(h.server.requests).toHaveLength(0);
  });

  it("concurrent shutdown calls share one flush and send the batch once", async () => {
    const client = h.makeClient();
    for (let i = 0; i < 6; i += 1) client.createRun({ name: `r${i}` });
    await Promise.all(Array.from({ length: 5 }, () => client.shutdown()));
    expect(batchRequests(h.server)).toHaveLength(1);
    expect(client.metrics.accepted).toBe(6);
    expect(new Set(allEventIds(h.server)).size).toBe(6);
  });

  it("background timer and manual flush never duplicate or lose events", async () => {
    const client = h.makeClient({ flushIntervalMs: 5, batchSize: 3, maxBufferSize: 500 });
    const eventIds: string[] = [];
    for (let i = 0; i < 24; i += 1) {
      const ref = client.createRun({ name: `bg-${i}` });
      eventIds.push(ref.eventId);
      if (i % 4 === 0) await new Promise((resolve) => setTimeout(resolve, 3));
    }
    const flushers = Promise.all(
      Array.from({ length: 3 }, async () => {
        for (let i = 0; i < 4; i += 1) {
          await client.flush();
          await new Promise((resolve) => setTimeout(resolve, 2));
        }
      }),
    );
    await flushers;
    await client.flush();

    const sent = allEventIds(h.server);
    expect(sent.slice().sort()).toEqual(eventIds.slice().sort());
    expect(new Set(sent).size).toBe(24);
    expect(batchRequests(h.server).every((r) => r.body.events.length <= 3)).toBe(true);
    expect(client.metrics.accepted).toBe(24);
    expect(client.metrics.rejected).toBe(0);
    expect(client.pendingEvents).toBe(0);
  });

  it("parallel producers + concurrent flushes lose no events and create no duplicates", async () => {
    const client = h.makeClient({ batchSize: 4, maxBufferSize: 500 });
    const expected: string[] = [];
    const producers = Array.from({ length: 4 }, async (_, worker) => {
      for (let i = 0; i < 6; i += 1) {
        const ref = client.createRun({ name: `w${worker}-${i}` });
        expected.push(ref.eventId);
        if (i % 2 === 0) await client.flush();
      }
    });
    await Promise.all(producers);
    await client.flush();

    const sent = allEventIds(h.server);
    expect(sent.slice().sort()).toEqual(expected.slice().sort());
    expect(new Set(sent).size).toBe(24);
    expect(client.metrics.accepted).toBe(24);
    expect(client.metrics.rejected).toBe(0);
    expect(client.pendingEvents).toBe(0);
  });

  it("drops new events when the buffer is full and counts them", async () => {
    const errors: unknown[] = [];
    const client = h.makeClient({
      maxBufferSize: 2,
      batchSize: 10,
      onError: (err) => errors.push(err),
    });
    const refs = Array.from({ length: 4 }, (_, i) => client.createRun({ name: `overflow-${i}` }));
    expect(client.pendingEvents).toBe(2);
    expect(client.droppedEvents).toBe(2);
    expect(client.metrics.droppedEvents).toBe(2);
    expect(client.metrics.accepted).toBe(0);
    expect(errors).toHaveLength(2);
    expect(errors.every((err) => err instanceof OpenSmithBufferFullError)).toBe(true);
    expect(client.lastError).toBe(errors[errors.length - 1]);
    expect((errors[0] as OpenSmithBufferFullError).op).toBe("create");
    expect((errors[0] as OpenSmithBufferFullError).capacity).toBe(2);

    await client.flush();
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.droppedEvents).toBe(2);
    expect(client.metrics.rejected).toBe(0);
    expect(emittedEvents(h.server).map((e) => e.run.id)).toEqual([refs[0].id, refs[1].id]);
    expect(client.pendingEvents).toBe(0);
  });

  it("keeps memory bounded when a run lifecycle overflows the buffer", async () => {
    const client = h.makeClient({ maxBufferSize: 2, batchSize: 10 });
    await client.trace({ name: "tiny" }, async (trace) => {
      await trace.run({ name: "a" }, async (a) => {
        a.addEvent("evt"); // dropped while full
      });
      await trace.run({ name: "b" }, async (b) => {
        b.addEvent("evt");
      });
    });
    expect(client.pendingEvents).toBeLessThanOrEqual(2);
    expect(client.droppedEvents).toBeGreaterThanOrEqual(1);
    await client.flush();
    expect(client.pendingEvents).toBe(0);
    expect(client.metrics.accepted + client.droppedEvents).toBeGreaterThanOrEqual(4);
  });

  it("treats a serialization failure as terminal for that batch (no retry, no request sent)", async () => {
    const errors: unknown[] = [];
    const client = h.makeClient({ onError: (err) => errors.push(err), maxRetries: 2 });
    const ok = client.createRun({ name: "serializable" });
    await client.flush();
    expect(client.metrics.accepted).toBe(1);
    expect(batchRequests(h.server)).toHaveLength(1);

    const bad = client.createRun({ name: "bad" });
    await client.flush();
    expect(client.metrics.accepted).toBe(2);
    expect(batchRequests(h.server)).toHaveLength(2);

    const circular: Record<string, unknown> = {};
    circular.self = circular;
    client.updateRun(bad.id, { outputs: { bad: circular } });
    await client.flush(); // must not throw, must not retry, must not send a broken request
    expect(batchRequests(h.server)).toHaveLength(2);
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(1);
    expect(client.metrics.retries).toBe(0);
    expect(client.pendingEvents).toBe(0);
    expect(errors).toHaveLength(1);
    expect(errors[0]).toBeInstanceOf(OpenSmithSerializationError);
    expect((errors[0] as OpenSmithSerializationError).eventIds.length).toBe(1);
    expect(client.lastError).toBe(errors[0]);
    expect(ok.id).not.toBe(bad.id);
  });

  it("keeps feedback out of the batch queue and flushes run events first", async () => {
    const client = h.makeClient();
    let run!: Run;
    await client.trace({ name: "fb" }, async (trace) => {
      await trace.run({ name: "fb-run" }, async (r) => {
        run = r;
      });
    });
    await client.feedback(run.id, { key: "quality", score: 1, comment: "helpful" });
    expect(batchRequests(h.server)).toHaveLength(1);
    expect(feedbackRequests(h.server)).toHaveLength(1);
    expect(h.server.requests.map((r) => r.path)).toEqual(["/api/v1/runs/batch", "/api/v1/feedback"]);
    expect(client.metrics.accepted).toBe(2);
  });
});
