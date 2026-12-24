import { describe, expect, it } from "vitest";

import {
  OpenSmithConfigError,
  OpenSmithError,
  type Run,
  type Trace,
} from "../src/index.js";
import {
  API_KEY,
  allEventIds,
  batchRequests,
  emittedEvents,
  useHarness,
} from "./harness.js";

const HEX32 = /^[0-9a-f]{32}$/;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const h = useHarness();

describe("run/trace lifecycle", () => {
  it("records a normal run lifecycle in exact wire format", async () => {
    const client = h.makeClient();
    let trace!: Trace;
    let run!: Run;
    let eventId = "";

    await client.trace({ name: "support-turn", threadId: "support-thread-1" }, async (t) => {
      trace = t;
      expect(t.name).toBe("support-turn");
      expect(t.id).toBe(t.traceId);
      await t.run(
        {
          name: "support-agent",
          runType: "agent",
          inputs: { question: "Where is my order?" },
          metadata: { simulated: true },
          tags: ["demo"],
          model: "mock-llm-v1",
          provider: "mock",
        },
        async (r) => {
          run = r;
          r.addMetadata("turn", 1);
          r.setInputs({ question: "Where is my order?" });
          r.setOutputs({ answer: "It ships today." });
          eventId = r.addEvent("tool.call", { tool: "lookup_order", order_id: "A-1" });
          r.setTokenUsage({ inputTokens: 12, outputTokens: 8, cachedTokens: 2 });
          r.setTags(["demo", "turn-1"]);
          expect(r.id).toMatch(HEX32);
          expect(r.status).toBe("running");
          expect(r.durationMs).not.toBeNull();
          expect(r.durationMs!).toBeGreaterThanOrEqual(0);
          expect(r.threadId).toBe("support-thread-1");
        },
      );
    });

    await client.flush();
    expect(run.status).toBe("succeeded");
    expect(run.durationMs).not.toBeNull();
    expect(run.durationMs!).toBeGreaterThanOrEqual(0);
    expect(run.startedAt).toBeTruthy();
    expect(run.endedAt).toBeTruthy();
    expect(run.traceId).toBe(trace.traceId);
    expect(run.parentRunId).toBeNull();
    expect(run.threadId).toBe("support-thread-1");

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(1);
    const request = requests[0];
    expect(request.method).toBe("POST");
    expect(request.path).toBe("/api/v1/runs/batch");
    expect(request.url).toBe("/api/v1/runs/batch");
    expect(request.headers.authorization).toBe(`Bearer ${API_KEY}`);
    expect(request.headers["content-type"]).toBe("application/json");
    expect(request.headers.accept).toBe("application/json");
    expect(String(request.headers["user-agent"])).toMatch(/^opensmith-typescript\//);

    const body = request.body;
    expect(body.data_format_version).toBe("1");
    expect(body.batch_id).toMatch(UUID_RE);
    const events = body.events;
    expect(events.map((e: any) => e.op)).toEqual(["create", "update", "update", "end"]);
    expect(events.every((e: any) => UUID_RE.test(e.event_id))).toBe(true);
    expect(new Set(events.map((e: any) => e.event_id)).size).toBe(4);

    const create = events[0].run;
    expect(create.id).toBe(run.id);
    expect(create.trace_id).toBe(trace.traceId);
    expect(create.parent_run_id).toBeNull();
    expect(create.thread_id).toBe("support-thread-1");
    expect(create.name).toBe("support-agent");
    expect(create.run_type).toBe("agent");
    expect(create.status).toBe("running");
    expect(create.source).toBe("sdk");
    expect(create.start_time).toMatch(/Z$/);
    expect(create.inputs).toEqual({ question: "Where is my order?" });
    expect(create.outputs).toEqual({});
    expect(create.metadata).toEqual({ simulated: true });
    expect(create.tags).toEqual(["demo"]);
    expect(create.events).toEqual([]);
    expect(create.model).toBe("mock-llm-v1");
    expect(create.provider).toBe("mock");
    expect("token_usage" in create).toBe(false);

    const [inputsUpdate, eventUpdate] = [events[1], events[2]];
    expect(inputsUpdate.run_id).toBe(run.id);
    expect(inputsUpdate.patch).toEqual({ inputs: { question: "Where is my order?" } });
    expect(eventUpdate.run_id).toBe(run.id);
    expect(eventUpdate.patch.events[0].event_id).toBe(eventId);
    expect(eventUpdate.patch.events[0].name).toBe("tool.call");
    expect(eventUpdate.patch.events[0].attributes).toEqual({ tool: "lookup_order", order_id: "A-1" });
    expect(eventUpdate.patch.events[0].time).toMatch(/Z$/);

    const end = events[3].end;
    expect(events[3].run_id).toBe(run.id);
    expect(end.status).toBe("succeeded");
    expect(end.end_time).toMatch(/Z$/);
    expect(end.outputs).toEqual({ answer: "It ships today." });
    expect(end.metadata).toEqual({ simulated: true, turn: 1 });
    expect(end.tags).toEqual(["demo", "turn-1"]);
    expect(end.model).toBe("mock-llm-v1");
    expect(end.provider).toBe("mock");
    expect(end.token_usage).toEqual({
      input_tokens: 12,
      output_tokens: 8,
      total_tokens: 20,
      cached_tokens: 2,
      reasoning_tokens: 0,
    });
    expect("inputs" in end).toBe(false);
    expect("error" in end).toBe(false);
    expect(end.events.map((e: any) => e.event_id)).toEqual([eventId]);

    expect(client.metrics).toEqual({
      accepted: 4,
      rejected: 0,
      droppedEvents: 0,
      retries: 0,
      batchesSent: 1,
    });
    expect(client.pendingEvents).toBe(0);
    expect(client.lastError).toBeNull();
    expect(client.droppedEvents).toBe(0);

    await client.flush();
    expect(batchRequests(h.server)).toHaveLength(1);
  });

  it("captures exceptions, marks runs failed and rethrows the original error", async () => {
    class ToolBoom extends Error {
      code = "E_TOOL";
      constructor(message: string) {
        super(message);
        this.name = "ToolBoom";
      }
    }
    const client = h.makeClient();
    let agent!: Run;
    let tool!: Run;
    let trace!: Trace;
    const failing = client.trace({ name: "failing-turn", threadId: "thread-fail" }, async (t) => {
      trace = t;
      await t.run({ name: "agent", runType: "agent" }, async (a) => {
        agent = a;
        await t.run({ name: "tool", runType: "tool" }, async (r) => {
          tool = r;
          throw new ToolBoom("tool exploded");
        });
      });
    });
    await expect(failing).rejects.toThrow("tool exploded");
    await expect(failing).rejects.toBeInstanceOf(ToolBoom);

    expect(tool.status).toBe("failed");
    expect(agent.status).toBe("failed");
    await client.flush();

    const events = emittedEvents(h.server);
    expect(events.map((e) => e.op)).toEqual(["create", "create", "end", "end"]);
    const [agentCreate, toolCreate, toolEnd, agentEnd] = events;
    expect(agentCreate.run.parent_run_id).toBeNull();
    expect(toolCreate.run.parent_run_id).toBe(agent.id);
    expect(toolCreate.run.trace_id).toBe(trace.traceId);
    expect(toolEnd.run_id).toBe(tool.id);
    expect(toolEnd.end.status).toBe("failed");
    expect(toolEnd.end.error.type).toBe("ToolBoom");
    expect(toolEnd.end.error.message).toBe("tool exploded");
    expect(toolEnd.end.error.code).toBe("E_TOOL");
    expect(toolEnd.end.error.stack).toContain("ToolBoom: tool exploded");
    expect(toolEnd.end.error.stack).toContain("lifecycle.test.ts");
    expect(agentEnd.run_id).toBe(agent.id);
    expect(agentEnd.end.status).toBe("failed");
    expect(agentEnd.end.error.type).toBe("ToolBoom");
    expect(client.metrics.accepted).toBe(4);
    expect(client.metrics.rejected).toBe(0);
    expect(tool.error).toMatchObject({ type: "ToolBoom", message: "tool exploded" });
  });

  it("lets a parent succeed when a child exception is caught", async () => {
    const client = h.makeClient();
    let agent!: Run;
    let tool!: Run;
    let llm!: Run;
    await client.trace({ name: "handled-error" }, async (trace) => {
      await trace.run({ name: "agent", runType: "agent" }, async (a) => {
        agent = a;
        try {
          await trace.run({ name: "tool", runType: "tool" }, async (r) => {
            tool = r;
            throw new Error("bad tool output");
          });
        } catch {
          // handled
        }
        await trace.run({ name: "llm", runType: "llm" }, async (r) => {
          llm = r;
          r.setOutputs({ text: "recovered" });
        });
      });
    });
    await client.flush();
    expect(tool.status).toBe("failed");
    expect(llm.status).toBe("succeeded");
    expect(agent.status).toBe("succeeded");
    const ends = new Map(emittedEvents(h.server).filter((e) => e.op === "end").map((e) => [e.run_id, e.end]));
    expect(ends.get(tool.id).status).toBe("failed");
    expect(ends.get(tool.id).error.message).toBe("bad tool output");
    expect(ends.get(agent.id).status).toBe("succeeded");
    expect("error" in ends.get(agent.id)).toBe(false);
    expect(ends.get(llm.id).outputs).toEqual({ text: "recovered" });
  });

  it("auto-links nested parents and propagates trace/thread ids", async () => {
    const client = h.makeClient();
    let trace!: Trace;
    let agent!: Run;
    let llm!: Run;
    let tool!: Run;
    let retriever!: Run;

    await client.trace({ name: "nested-turn", threadId: "thread-xyz" }, async (t) => {
      trace = t;
      await t.run({ name: "agent", runType: "agent" }, async (a) => {
        agent = a;
        await t.run({ name: "llm", runType: "llm", model: "m1", provider: "p1" }, async (r) => {
          llm = r;
          r.setTokenUsage({ input_tokens: 5, output_tokens: 7 });
        });
        // client.run() inside an active trace joins that trace and auto-links parent.
        await client.run({ name: "tool", runType: "tool" }, async (r) => {
          tool = r;
          await t.run({ name: "retriever", runType: "retriever" }, async (rr) => {
            retriever = rr;
          });
        });
      });
    });
    await client.flush();

    for (const r of [agent, llm, tool, retriever]) {
      expect(r.traceId).toBe(trace.traceId);
      expect(r.threadId).toBe("thread-xyz");
    }
    expect(trace.traceId).toMatch(HEX32);
    expect(agent.parentRunId).toBeNull();
    expect(llm.parentRunId).toBe(agent.id);
    expect(tool.parentRunId).toBe(agent.id);
    expect(retriever.parentRunId).toBe(tool.id);

    const events = emittedEvents(h.server);
    const creates = new Map(events.filter((e) => e.op === "create").map((e) => [e.run.name, e.run]));
    expect(creates.get("agent").parent_run_id).toBeNull();
    expect(creates.get("llm").parent_run_id).toBe(agent.id);
    expect(creates.get("tool").parent_run_id).toBe(agent.id);
    expect(creates.get("retriever").parent_run_id).toBe(tool.id);
    const ends = events.filter((e) => e.op === "end");
    expect(ends.map((e) => e.run_id)).toEqual([llm.id, retriever.id, tool.id, agent.id]);
    const llmEnd = ends.find((e) => e.run_id === llm.id)!.end;
    expect(llmEnd.token_usage.total_tokens).toBe(12);
  });

  it("isolates nested traces and restores the outer run context afterwards", async () => {
    const client = h.makeClient();
    let outer!: Trace;
    let inner!: Trace;
    let outerAgent!: Run;
    let innerAgent!: Run;
    let outerChild!: Run;

    await client.trace({ name: "outer", threadId: "outer-thread" }, async (o) => {
      outer = o;
      await o.run({ name: "outer-agent", runType: "agent" }, async (oa) => {
        outerAgent = oa;
        await client.trace({ name: "inner", threadId: "inner-thread" }, async (i) => {
          inner = i;
          await i.run({ name: "inner-agent", runType: "agent" }, async (ia) => {
            innerAgent = ia;
          });
        });
        await o.run({ name: "outer-child", runType: "tool" }, async (oc) => {
          outerChild = oc;
        });
      });
    });
    await client.flush();

    expect(innerAgent.traceId).toBe(inner.traceId);
    expect(innerAgent.traceId).not.toBe(outer.traceId);
    expect(innerAgent.threadId).toBe("inner-thread");
    expect(innerAgent.parentRunId).toBeNull();
    expect(outerChild.traceId).toBe(outer.traceId);
    expect(outerChild.threadId).toBe("outer-thread");
    expect(outerChild.parentRunId).toBe(outerAgent.id);
    expect(outerAgent.parentRunId).toBeNull();
  });

  it("supports default thread UUIDs, explicit threads, overrides and runs outside a trace", async () => {
    const client = h.makeClient();
    let t1!: Trace;
    let a1!: Run;
    let t2!: Trace;
    let a2!: Run;
    let a3!: Run;
    let a4!: Run;
    let solo!: Run;

    await client.trace({ name: "default-thread" }, async (t) => {
      t1 = t;
      await t.run({ name: "a" }, async (r) => {
        a1 = r;
      });
    });
    await client.trace({ name: "explicit-thread", threadId: "conversation:42" }, async (t) => {
      t2 = t;
      await t.run({ name: "a" }, async (r) => {
        a2 = r;
      });
      await t.run({ name: "override", threadId: "other-thread-7" }, async (r) => {
        a3 = r;
      });
      await t.run({ name: "no-thread", threadId: null }, async (r) => {
        a4 = r;
      });
    });
    expect(t1.threadId).toMatch(UUID_RE);
    expect(a1.threadId).toBe(t1.threadId);
    expect(a2.threadId).toBe("conversation:42");
    expect(a3.threadId).toBe("other-thread-7");
    expect(a3.traceId).toBe(t2.traceId);
    expect(a4.threadId).toBeNull();

    // Outside any trace: fresh trace + generated thread UUID, no parent.
    await client.run({ name: "solo" }, async (r) => {
      solo = r;
    });
    expect(solo.traceId).toMatch(HEX32);
    expect(solo.threadId).toMatch(UUID_RE);
    expect(solo.parentRunId).toBeNull();
    expect(solo.traceId).not.toBe(t1.traceId);
    expect(solo.traceId).not.toBe(t2.traceId);

    // Explicit parent/trace outside a trace is respected.
    let explicitChild!: Run;
    await client.run({ name: "explicit-child", traceId: solo.traceId, parentRunId: solo.id }, async (r) => {
      explicitChild = r;
    });
    expect(explicitChild.traceId).toBe(solo.traceId);
    expect(explicitChild.parentRunId).toBe(solo.id);

    await client.flush();
    const creates = new Map(
      emittedEvents(h.server)
        .filter((e) => e.op === "create")
        .map((e) => [e.run.name, e.run]),
    );
    expect(creates.get("solo").parent_run_id).toBeNull();
    expect(creates.get("solo").thread_id).toMatch(UUID_RE);
    expect(creates.get("no-thread").thread_id).toBeNull();
    expect(creates.get("explicit-child").parent_run_id).toBe(solo.id);
  });

  it("supports token usage, model/provider and metadata helpers", async () => {
    const client = h.makeClient();
    let run!: Run;
    let run2!: Run;
    await client.trace({ name: "meta", threadId: "meta-thread" }, async (t) => {
      await t.run(
        { name: "run", runType: "llm", metadata: { initial: "yes" }, tags: ["a"] },
        async (r) => {
          run = r;
          r.setMetadata({ m1: 1 });
          r.addMetadata("m2", 2);
          r.addMetadata({ m3: 3 });
          r.setTokenUsage({ input_tokens: 100, output_tokens: 50, cached_tokens: 20, reasoning_tokens: 5 });
          r.setModel("gpt-x", "openai");
          r.setTags(["x", "y"]);
          r.addTags("z", "x");
        },
      );
    });
    await client.flush();
    let end = emittedEvents(h.server).find((e) => e.op === "end" && e.run_id === run.id)!.end;
    expect(end.token_usage).toEqual({
      input_tokens: 100,
      output_tokens: 50,
      total_tokens: 150,
      cached_tokens: 20,
      reasoning_tokens: 5,
    });
    expect(end.metadata).toEqual({ initial: "yes", m1: 1, m2: 2, m3: 3 });
    expect(end.tags).toEqual(["x", "y", "z"]);
    expect(end.model).toBe("gpt-x");
    expect(end.provider).toBe("openai");

    // Explicit total_tokens is preserved; a later partial set merges.
    await client.run({ name: "second", runType: "llm" }, async (r) => {
      run2 = r;
      r.setTokenUsage({ inputTokens: 10, outputTokens: 5, totalTokens: 99 });
      r.setTokenUsage({ outputTokens: 6 });
    });
    await client.flush();
    end = emittedEvents(h.server).find((e) => e.op === "end" && e.run_id === run2.id)!.end;
    expect(end.token_usage).toEqual({
      input_tokens: 10,
      output_tokens: 6,
      total_tokens: 99,
      cached_tokens: 0,
      reasoning_tokens: 0,
    });
  });

  it("supports explicit run.end() and is idempotent", async () => {
    const client = h.makeClient();
    let run!: Run;
    let first: string | null = null;
    let second: string | null = "sentinel";
    await client.trace({ name: "explicit-end" }, async (trace) => {
      await trace.run({ name: "job", runType: "chain" }, async (r) => {
        run = r;
        r.setOutputs({ partial: true });
        first = r.end("failed", { error: { message: "bad input", type: "ValidationError" } });
        expect(typeof first).toBe("string");
        expect(r.status).toBe("failed");
        expect(r.durationMs).not.toBeNull();
        second = r.end("succeeded");
      });
    });
    await client.flush();
    expect(second).toBeNull();
    const events = emittedEvents(h.server);
    expect(events.map((e) => e.op)).toEqual(["create", "end"]);
    const end = events[1].end;
    expect(end.status).toBe("failed");
    expect(end.outputs).toEqual({ partial: true });
    expect(end.error).toEqual({ message: "bad input", type: "ValidationError" });
    expect(client.metrics.accepted).toBe(2);
    expect(run.status).toBe("failed");
  });

  it("rejects mutators after the run has ended", async () => {
    const client = h.makeClient();
    let run!: Run;
    await client.trace({ name: "guards" }, async (trace) => {
      await trace.run({ name: "job" }, async (r) => {
        run = r;
        r.end();
      });
    });
    expect(() => run.setOutputs({})).toThrow(OpenSmithError);
    expect(() => run.addEvent("late")).toThrow(OpenSmithError);
    expect(() => run.setInputs({})).toThrow(OpenSmithError);
    expect(run.end()).toBeNull();
  });

  it("run.update() mirrors fields into the end snapshot", async () => {
    const client = h.makeClient();
    let run!: Run;
    await client.trace({ name: "update" }, async (trace) => {
      await trace.run({ name: "job", runType: "chain", outputs: { v: 0 } }, async (r) => {
        run = r;
        expect(typeof r.update({ outputs: { v: 1 }, status: "failed" })).toBe("string");
        r.update({ metadata: { patched: true }, tags: ["p"], token_usage: { input_tokens: 9 } });
        r.addEvent("after-update", { k: "v" });
      });
    });
    await client.flush();
    const events = emittedEvents(h.server);
    expect(events.map((e) => e.op)).toEqual(["create", "update", "update", "update", "end"]);
    expect(events[1].patch).toEqual({ outputs: { v: 1 }, status: "failed" });
    expect(events[3].patch.events[0].name).toBe("after-update");
    const end = events[4].end;
    expect(end.status).toBe("failed"); // pending terminal status from update()
    expect(end.outputs).toEqual({ v: 1 });
    expect(end.metadata).toEqual({ patched: true });
    expect(end.tags).toEqual(["p"]);
    expect(end.token_usage.input_tokens).toBe(9);
    expect(end.events.map((e: any) => e.name)).toEqual(["after-update"]);
    expect(run.status).toBe("failed");
  });

  it("validates run.update() input", async () => {
    const client = h.makeClient();
    await client.trace({ name: "bad-update" }, async (trace) => {
      await trace.run({ name: "job" }, async (r) => {
        expect(() => r.update({})).toThrow(OpenSmithConfigError);
        expect(() => r.update({ bogus: 1 } as any)).toThrow(OpenSmithConfigError);
        expect(() => r.update({ status: "not-a-status" as any })).toThrow(OpenSmithConfigError);
      });
    });
    await client.flush();
  });

  it("supports explicit lower-level createRun/updateRun/endRun", async () => {
    const client = h.makeClient();
    const ref = client.createRun({ name: "manual", runType: "chain", inputs: { x: 1 }, metadata: { k: "v" } });
    expect(ref.id).toMatch(HEX32);
    expect(ref.traceId).toMatch(HEX32);
    expect(ref.threadId).toMatch(UUID_RE);
    expect(ref.eventId).toMatch(UUID_RE);

    const atomic = client.createRun({
      name: "atomic",
      runType: "tool",
      status: "succeeded",
      startTime: "2026-01-01T00:00:00.000Z",
      endTime: "2026-01-01T00:00:01.500Z",
      outputs: { ok: true },
      threadId: null,
    });
    expect(atomic.threadId).toBeNull();

    const upd = client.updateRun(ref.id, { outputs: { partial: true }, token_usage: { input_tokens: 3 } });
    expect(upd.runId).toBe(ref.id);
    expect(upd.eventId).toMatch(UUID_RE);
    const end = client.endRun(ref.id, "succeeded", {
      outputs: { done: true },
      tokenUsage: { output_tokens: 4 },
      events: [{ name: "final" }],
    });
    expect(end.status).toBe("succeeded");
    await client.flush();

    const events = emittedEvents(h.server);
    expect(events.map((e) => e.op)).toEqual(["create", "create", "update", "end"]);
    const manualCreate = events[0].run;
    expect(manualCreate.id).toBe(ref.id);
    expect(manualCreate.trace_id).toBe(ref.traceId);
    expect(manualCreate.thread_id).toBe(ref.threadId);
    expect(manualCreate.parent_run_id).toBeNull();
    expect(manualCreate.inputs).toEqual({ x: 1 });
    expect(manualCreate.metadata).toEqual({ k: "v" });
    expect(manualCreate.status).toBe("running");

    const atomicCreate = events[1].run;
    expect(atomicCreate.status).toBe("succeeded");
    expect(atomicCreate.start_time).toBe("2026-01-01T00:00:00.000Z");
    expect(atomicCreate.end_time).toBe("2026-01-01T00:00:01.500Z");
    expect(atomicCreate.thread_id).toBeNull();
    expect(atomicCreate.outputs).toEqual({ ok: true });

    expect(events[2].patch).toEqual({ outputs: { partial: true }, token_usage: { input_tokens: 3 } });
    const endPayload = events[3].end;
    expect(endPayload.status).toBe("succeeded");
    expect(endPayload.outputs).toEqual({ done: true });
    // endRun sends only the provided token keys so the server can shallow-merge.
    expect(endPayload.token_usage).toEqual({ output_tokens: 4 });
    expect(endPayload.events[0].name).toBe("final");
    expect(client.metrics.accepted).toBe(4);
  });

  it("supports endRun(runId, optionsObject) and validates explicit lifecycle inputs", async () => {
    const client = h.makeClient();
    const ref = client.createRun({ name: "manual2" });
    const end = client.endRun(ref.id, { status: "failed", error: { message: "nope" } });
    expect(end.status).toBe("failed");
    await client.flush();
    const endEvent = emittedEvents(h.server).find((e) => e.op === "end")!;
    expect(endEvent.end.status).toBe("failed");
    expect(endEvent.end.error).toEqual({ message: "nope" });

    expect(() => client.createRun({ name: "x", runType: "nope" as any })).toThrow(OpenSmithConfigError);
    expect(() => client.createRun({ name: "x", status: "done" as any })).toThrow(OpenSmithConfigError);
    expect(() => client.updateRun("run-12345678", {})).toThrow(OpenSmithConfigError);
    expect(() => client.updateRun("run-12345678", { bogus: "x" })).toThrow(OpenSmithConfigError);
    expect(() => client.endRun("run-12345678", "running" as any)).toThrow(OpenSmithConfigError);
    expect(() => client.endRun("bad id", "succeeded")).toThrow(OpenSmithConfigError);
  });

  it("includes initial events in the create event and keeps event ids unique", async () => {
    const client = h.makeClient();
    const ref = client.createRun({
      name: "with-events",
      runType: "tool",
      events: [{ name: "started", attributes: { a: 1 } }, { eventId: "fixed-event-id", name: "fixed" }],
    });
    await client.flush();
    const create = emittedEvents(h.server)[0].run;
    expect(create.events.map((e: any) => e.name)).toEqual(["started", "fixed"]);
    expect(create.events[1].event_id).toBe("fixed-event-id");
    expect(create.events[0].event_id).toBeTruthy();
    expect(ref.id).toBe(create.id);

    let run!: Run;
    const ids = new Set<string>();
    await client.trace({ name: "ids" }, async (trace) => {
      await trace.run({ name: "job" }, async (r) => {
        run = r;
        for (let i = 0; i < 5; i += 1) ids.add(r.addEvent("e", { i }));
      });
    });
    await client.flush();
    expect(ids.size).toBe(5);
    const all = allEventIds(h.server);
    expect(new Set(all).size).toBe(all.length);
    expect(run.id).toBeTruthy();
  });

  it("returns callback values and propagates a sync throw from the callback", async () => {
    const client = h.makeClient();
    const value = await client.trace({ name: "return" }, async (trace) => {
      return trace.run({ name: "inner" }, async (run) => {
        run.setOutputs({ n: 1 });
        return 41 + 1;
      });
    });
    expect(value).toBe(42);

    let run!: Run;
    await expect(
      client.run({ name: "sync-throw" }, async (r) => {
        run = r;
        throw new Error("sync boom");
      }),
    ).rejects.toThrow("sync boom");
    expect(run.status).toBe("failed");
    await client.flush();
    const end = emittedEvents(h.server).find((e) => e.op === "end" && e.run_id === run.id)!.end;
    expect(end.error.message).toBe("sync boom");
  });
});
