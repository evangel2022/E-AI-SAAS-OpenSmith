import { inspect } from "node:util";

import { describe, expect, it } from "vitest";

import { OpenSmith, OpenSmithConfigError, OpenSmithError } from "../src/index.js";
import { API_KEY, errorReply, useHarness } from "./harness.js";

const h = useHarness();

function withEnv<T>(updates: Record<string, string | undefined>, fn: () => T): T {
  const previous: Record<string, string | undefined> = {};
  for (const key of Object.keys(updates)) previous[key] = process.env[key];
  try {
    for (const [key, value] of Object.entries(updates)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    return fn();
  } finally {
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  }
}

describe("disabled mode, configuration and env fallback", () => {
  it("disabled client is a safe no-op that still runs callbacks", async () => {
    const client = h.makeClient({
      enabled: false,
      onError: () => {
        throw new Error("onError must not fire in disabled mode");
      },
    });
    expect(client.enabled).toBe(false);
    let run!: any;
    const value = await client.trace({ name: "disabled-turn", threadId: "disabled-thread" }, async (trace) => {
      return trace.run({ name: "disabled-agent", runType: "agent", inputs: { q: "hi" } }, async (r) => {
        run = r;
        r.setInputs({ q: "updated" });
        r.setOutputs({ answer: "none" });
        r.setMetadata({ simulated: true });
        r.addMetadata("k", "v");
        r.setTags(["t"]);
        r.addTags("u");
        r.setTokenUsage({ inputTokens: 1, outputTokens: 2 });
        r.setModel("mock-llm-v1", "mock");
        const eventId = r.addEvent("step", { a: 1 });
        expect(eventId).toMatch(/^[0-9a-f-]{36}$/);
        const fb = await r.feedback("quality", 1, "no-op");
        expect(fb).toBeNull();
        return "done";
      });
    });
    expect(value).toBe("done");
    expect(run.status).toBe("succeeded");
    expect(run.durationMs).not.toBeNull();
    expect(run.traceId).toBeTruthy();
    expect(await client.feedback(run.id, { key: "quality", score: 1, comment: "comment" })).toBeNull();
    await client.flush();
    expect(client.metrics).toEqual({
      accepted: 0,
      rejected: 0,
      droppedEvents: 0,
      retries: 0,
      batchesSent: 0,
    });
    expect(client.pendingEvents).toBe(0);
    expect(client.lastError).toBeNull();
    await client.shutdown();
    await client.shutdown();
    await client.flush();
    expect(client.closed).toBe(true);
    expect(h.server.requests).toHaveLength(0);
  });

  it("disabled client without baseUrl/apiKey works and still validates args", async () => {
    const client = withEnv({ OPENSMITH_BASE_URL: undefined, OPENSMITH_API_KEY: undefined }, () => new OpenSmith({ enabled: false }));
    expect(client.baseUrl).toBe("http://localhost:18080/api/v1");
    await client.trace({ name: "t" }, async () => {});
    await expect(client.feedback("run-1", { key: "quality" })).rejects.toBeInstanceOf(OpenSmithConfigError);
    expect(() => client.createRun({ name: "x", runType: "bogus" as any })).toThrow(OpenSmithConfigError);
    await client.shutdown();
    expect(client.metrics.accepted).toBe(0);
  });

  it("requires credentials when enabled (unless env provides them)", () => {
    withEnv({ OPENSMITH_BASE_URL: undefined, OPENSMITH_API_KEY: undefined }, () => {
      expect(() => new OpenSmith({})).toThrow(OpenSmithConfigError);
      expect(() => new OpenSmith({ baseUrl: "http://localhost:18080" })).toThrow(OpenSmithConfigError);
      expect(() => new OpenSmith({ apiKey: "osm_live_x" })).toThrow(OpenSmithConfigError);
      expect(() => new OpenSmith({ baseUrl: "http://localhost:18080", apiKey: "" })).toThrow(OpenSmithConfigError);
    });
  });

  it("falls back to OPENSMITH_BASE_URL / OPENSMITH_API_KEY", async () => {
    const client = withEnv(
      { OPENSMITH_BASE_URL: "http://env-host.test:18080", OPENSMITH_API_KEY: "osm_live_env_key_secret" },
      () => new OpenSmith({ enabled: false }),
    );
    expect(client.baseUrl).toBe("http://env-host.test:18080/api/v1");
    await client.shutdown();
  });

  it.each([
    ["http://localhost:18080", "http://localhost:18080/api/v1"],
    ["http://localhost:18080/", "http://localhost:18080/api/v1"],
    ["http://localhost:18080/api/v1", "http://localhost:18080/api/v1"],
    ["http://localhost:18080/api/v1/", "http://localhost:18080/api/v1"],
    ["https://example.test/prefix", "https://example.test/prefix/api/v1"],
    ["https://example.test/prefix/", "https://example.test/prefix/api/v1"],
  ])("normalizes base URL %s -> %s (no /api/v1 doubling)", async (input, expected) => {
    const client = new OpenSmith({ enabled: false, baseUrl: input });
    expect(client.baseUrl).toBe(expected);
    await client.shutdown();
  });

  it("validates configuration", () => {
    const base = { baseUrl: "http://localhost:18080", apiKey: "osm_live_x", enabled: false };
    const bad: Record<string, unknown>[] = [
      { baseUrl: "ftp://localhost" },
      { baseUrl: "not-a-url" },
      { timeoutMs: 0 },
      { timeoutMs: -1 },
      { timeoutMs: Number.NaN },
      { batchSize: 0 },
      { batchSize: 1.5 },
      { flushIntervalMs: 0 },
      { flushIntervalMs: -0.1 },
      { maxBufferSize: 0 },
      { maxBufferSize: 2.5 },
      { maxRetries: -1 },
      { maxRetries: 1.5 },
      { retryBaseDelayMs: -0.1 },
      { enabled: "yes" as any },
      { onError: "nope" as any },
      { feedbackNotFoundRetries: -1 },
      { feedbackNotFoundRetries: 1.5 },
    ];
    for (const overrides of bad) {
      expect(() => new OpenSmith({ ...base, ...overrides }), JSON.stringify(overrides)).toThrow(OpenSmithConfigError);
    }
  });

  it("uses protocol defaults and clamps batchSize to 500", async () => {
    const client = new OpenSmith({ enabled: false });
    expect(client.timeoutMs).toBe(10_000);
    expect(client.batchSize).toBe(100);
    expect(client.flushIntervalMs).toBe(1_000);
    expect(client.maxBufferSize).toBe(2_000);
    expect(client.maxRetries).toBe(5);
    expect(client.retryBaseDelayMs).toBe(250);
    expect(client.feedbackNotFoundRetries).toBe(4);
    await client.shutdown();

    const clamped = new OpenSmith({ enabled: false, batchSize: 1000 });
    expect(clamped.batchSize).toBe(500);
    const custom = new OpenSmith({ enabled: false, batchSize: 7 });
    expect(custom.batchSize).toBe(7);
    await clamped.shutdown();
    await custom.shutdown();
  });

  it("validates trace/run ids and run types early", async () => {
    const client = h.makeClient();
    expect(() => client.trace({ traceId: "not-32-hex" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.trace({ traceId: "A".repeat(32) }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.trace({ threadId: "has space" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.trace({ threadId: "" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "x", runType: "bad-type" as any }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "x", traceId: "bad" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "x", threadId: "bad thread" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "x", parentRunId: "bad id" }, async () => {})).toThrow(OpenSmithConfigError);
    expect(() => client.run({ name: "x" }, null as any)).toThrow(OpenSmithConfigError);
    expect(() => client.trace({ name: "x" }, null as any)).toThrow(OpenSmithConfigError);
    expect(() => client.createRun({ name: "", runType: "custom" })).toThrow(OpenSmithConfigError);
    expect(() => client.createRun({ name: "x", tokenUsage: { inputTokens: -1 } })).toThrow(OpenSmithConfigError);
    expect(() => client.createRun({ name: "x", tokenUsage: { bogus: 1 } as any })).toThrow(OpenSmithConfigError);
    expect(() => client.createRun({ name: "x", tokenUsage: { inputTokens: 1.5 } })).toThrow(OpenSmithConfigError);
    await client.flush();
  });

  it("never exposes the API key in inspect output, JSON or errors", async () => {
    const errors: unknown[] = [];
    h.server.queue(errorReply(401, "invalid_api_key", "Invalid API key"));
    const client = h.makeClient({ onError: (err) => errors.push(err) });
    const inspected = inspect(client);
    expect(inspected).not.toContain(API_KEY);
    expect(inspected).toContain("apiKey: '***'");
    expect(JSON.stringify(client)).not.toContain(API_KEY);
    expect(Object.keys(client)).not.toContain("apiKey");
    expect("apiKey" in client).toBe(false);
    withEnv({ OPENSMITH_API_KEY: undefined }, () => {
      // nothing else needed; key remains in the closure only
      expect(inspected).not.toContain(API_KEY);
    });

    client.createRun({ name: "secret-check" });
    await client.flush();
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithError;
    expect(`${err}`).not.toContain(API_KEY);
    expect(inspect(err)).not.toContain(API_KEY);
    expect(JSON.stringify(err)).not.toContain(API_KEY);
    expect(`${client.lastError}`).not.toContain(API_KEY);
    expect(err.message).toContain("Invalid API key");
  });

  it("survives an onError callback that throws (reporting continues)", async () => {
    h.server.queue(errorReply(401, "invalid_api_key"));
    const client = h.makeClient({
      onError: () => {
        throw new Error("callback exploded");
      },
    });
    await client.trace({ name: "onerror" }, async (trace) => {
      await trace.run({ name: "x" }, async () => {});
    });
    await expect(client.flush()).resolves.toBeUndefined();
    expect(client.metrics.rejected).toBe(2);
    expect(client.pendingEvents).toBe(0);
    expect(client.lastError).toBeInstanceOf(OpenSmithError);
    expect(client.lastError!.message).not.toContain("callback exploded");
  });

  it("does not produce unhandled rejections from timers, onError promises or background retries", async () => {
    const seen: unknown[] = [];
    const listener = (reason: unknown) => {
      seen.push(reason);
    };
    process.on("unhandledRejection", listener);
    try {
      // Async onError returning a rejected promise must be swallowed.
      const overflowClient = h.makeClient({
        maxBufferSize: 1,
        batchSize: 10,
        onError: () => Promise.reject(new Error("async onError rejection")) as any,
      });
      overflowClient.createRun({ name: "a" });
      overflowClient.createRun({ name: "b" });
      expect(overflowClient.droppedEvents).toBe(1);

      // Background timer surfaces a terminal error; no unhandled rejection.
      h.server.queue(errorReply(401, "invalid_api_key"));
      const timerClient = h.makeClient({ flushIntervalMs: 10, batchSize: 100 });
      await timerClient.trace({ name: "bg" }, async (trace) => {
        await trace.run({ name: "bg-run" }, async () => {});
      });
      expect(await h.server.waitFor(() => timerClient.metrics.rejected === 2)).toBe(true);
      await new Promise((resolve) => setTimeout(resolve, 40));
      expect(timerClient.lastError).toBeInstanceOf(OpenSmithError);
      await timerClient.shutdown();
    } finally {
      process.off("unhandledRejection", listener);
    }
    expect(seen).toEqual([]);
  });

  it("ignores unknown server fields and extra run metadata without crashing", async () => {
    h.server.queue((request, body) => ({
      status: 202,
      body: {
        data_format_version: "1",
        batch_id: (body as any).batch_id,
        replayed: false,
        extra_field: "ignored",
        accepted: (body as any).events.map((e: any, i: number) => ({
          index: i,
          event_id: e.event_id,
          op: e.op,
          run_id: e.op === "create" ? e.run.id : e.run_id,
          extra: true,
        })),
        rejected: [],
      },
    }));
    const client = h.makeClient();
    await client.trace({ name: "extra" }, async (trace) => {
      await trace.run({ name: "x" }, async (run) => {
        run.addMetadata({ nested: { any: ["json", 1, null, true] } });
      });
    });
    await client.flush();
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(0);
  });
});
