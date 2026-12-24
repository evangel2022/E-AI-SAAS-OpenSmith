import { describe, expect, it } from "vitest";

import {
  OpenSmithAPIError,
  OpenSmithConfigError,
  OpenSmithError,
  OpenSmithNetworkError,
  OpenSmithRetryExhaustedError,
  OpenSmithSerializationError,
  type Run,
} from "../src/index.js";
import {
  API_KEY,
  batchRequests,
  errorReply,
  feedbackRequests,
  useHarness,
} from "./harness.js";

const h = useHarness();
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

async function endedRun(client: ReturnType<typeof h.makeClient>, flush = true): Promise<Run> {
  let run!: Run;
  await client.trace({ name: "fb-trace", threadId: "fb-thread" }, async (trace) => {
    await trace.run({ name: "fb-run", runType: "agent" }, async (r) => {
      run = r;
      r.setOutputs({ answer: "42" });
    });
  });
  if (flush) await client.flush();
  return run;
}

describe("feedback", () => {
  it("POSTs the documented payload with idempotency headers and returns the envelope", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    const result = await client.feedback(run.id, "quality", 1, "helpful", {
      createdByLabel: "demo-script",
      metadata: { channel: "test" },
    });
    expect(result).not.toBeNull();
    expect(result!.deduplicated).toBe(false);
    expect(result!.feedback.id).toBe("fb-0001");
    expect(result!.feedback.run_id).toBe(run.id);

    expect(batchRequests(h.server)).toHaveLength(1);
    const feedbacks = feedbackRequests(h.server);
    expect(feedbacks).toHaveLength(1);
    const request = feedbacks[0];
    expect(request.method).toBe("POST");
    expect(request.path).toBe("/api/v1/feedback");
    expect(request.headers.authorization).toBe(`Bearer ${API_KEY}`);
    expect(request.headers["content-type"]).toBe("application/json");
    expect(String(request.headers["user-agent"])).toMatch(/^opensmith-typescript\//);

    const body = request.body;
    expect(body.run_id).toBe(run.id);
    expect(body.key).toBe("quality");
    expect(body.score).toBe(1);
    expect(body.comment).toBe("helpful");
    expect(body.source).toBe("programmatic");
    expect(body.created_by_label).toBe("demo-script");
    expect(body.metadata).toEqual({ channel: "test" });
    expect(body.idempotency_key).toMatch(UUID_RE);
    expect(request.headers["idempotency-key"]).toBe(body.idempotency_key);
    expect("project_id" in body).toBe(false);
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.retries).toBe(0);
  });

  it("defaults key to quality and supports comment-only feedback", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    await client.feedback(run.id, { comment: "only a comment" });
    const body = feedbackRequests(h.server)[0].body;
    expect(body.key).toBe("quality");
    expect("score" in body).toBe(false);
    expect(body.comment).toBe("only a comment");
    expect(body.source).toBe("programmatic");
    expect("created_by_label" in body).toBe(false);
    expect("metadata" in body).toBe(false);
  });

  it("accepts a score of 0", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    await client.feedback(run.id, { key: "quality", score: 0 });
    const body = feedbackRequests(h.server)[0].body;
    expect(body.score).toBe(0);
    expect("comment" in body).toBe(false);
  });

  it("replays the same idempotency key and reports deduplicated=true", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    const first = await client.feedback(run.id, "quality", 1, "first", { idempotencyKey: "idem-key-1" });
    expect(first!.deduplicated).toBe(false);
    h.server.queueFeedback({
      status: 200,
      body: { feedback: { id: "fb-original", run_id: "placeholder", key: "quality" }, deduplicated: true },
    });
    const second = await client.feedback(run.id, "quality", 1, "first", { idempotencyKey: "idem-key-1" });
    expect(second!.deduplicated).toBe(true);
    expect(second!.feedback.id).toBe("fb-original");

    const feedbacks = feedbackRequests(h.server);
    expect(feedbacks).toHaveLength(2);
    expect(feedbacks.map((r) => r.body.idempotency_key)).toEqual(["idem-key-1", "idem-key-1"]);
    expect(feedbacks.map((r) => r.headers["idempotency-key"])).toEqual(["idem-key-1", "idem-key-1"]);
    expect(feedbacks[0].body).toEqual(feedbacks[1].body);
  });

  it("generates unique idempotency keys when omitted", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    await client.feedback(run.id, { score: 1 });
    await client.feedback(run.id, { score: 1 });
    const keys = feedbackRequests(h.server).map((r) => r.body.idempotency_key);
    expect(keys).toHaveLength(2);
    expect(keys[0]).not.toBe(keys[1]);
    expect(keys.every((k) => UUID_RE.test(k))).toBe(true);
  });

  it("flushes pending run events before posting feedback", async () => {
    const client = h.makeClient();
    const run = await endedRun(client, false);
    expect(batchRequests(h.server)).toHaveLength(0);
    await client.feedback(run.id, { key: "quality", score: 1, comment: "great" });
    expect(h.server.requests.map((r) => r.path)).toEqual(["/api/v1/runs/batch", "/api/v1/feedback"]);
  });

  it("run.feedback() delegates and flushes pending events", async () => {
    const client = h.makeClient();
    const run = await endedRun(client, false);
    const result = await run.feedback("quality", 1, "great");
    expect(result!.feedback.run_id).toBe(run.id);
    expect(h.server.requests.map((r) => r.path)).toEqual(["/api/v1/runs/batch", "/api/v1/feedback"]);
  });

  it("retries 404 run_not_found with bounded backoff and succeeds", async () => {
    const sleeps: number[] = [];
    const client = h.makeClient({ retryBaseDelayMs: 1 });
    client.sleep = async (ms: number) => {
      sleeps.push(ms);
    };
    h.server.queueFeedback(errorReply(404, "run_not_found", "not visible yet"), errorReply(404, "run_not_found", "not visible yet"));
    const run = await endedRun(client);
    const result = await client.feedback(run.id, { key: "quality", score: 1, comment: "eventually visible" });
    expect(result!.feedback.run_id).toBe(run.id);

    const feedbacks = feedbackRequests(h.server);
    expect(feedbacks).toHaveLength(3);
    expect(new Set(feedbacks.map((r) => r.body.idempotency_key)).size).toBe(1);
    expect(new Set(feedbacks.map((r) => r.body.run_id))).toEqual(new Set([run.id]));
    expect(sleeps).toHaveLength(2);
    expect(sleeps.every((s) => s > 0)).toBe(true);
    expect(client.metrics.retries).toBe(2);
    expect(client.lastError).toBeNull();
  });

  it("raises the 404 run_not_found API error after bounded retries", async () => {
    const client = h.makeClient({ feedbackNotFoundRetries: 4 });
    client.sleep = async () => {};
    h.server.queueFeedback(
      errorReply(404, "run_not_found", "not persisted"),
      errorReply(404, "run_not_found", "not persisted"),
      errorReply(404, "run_not_found", "not persisted"),
      errorReply(404, "run_not_found", "not persisted"),
      errorReply(404, "run_not_found", "not persisted"),
    );
    const run = await endedRun(client);
    const rejection = await client.feedback(run.id, { score: 1 }).catch((err) => err);
    expect(rejection).toBeInstanceOf(OpenSmithAPIError);
    expect(rejection).not.toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect(rejection.statusCode).toBe(404);
    expect(rejection.code).toBe("run_not_found");
    expect(feedbackRequests(h.server)).toHaveLength(5);
    expect(client.metrics.retries).toBe(4);
  });

  it("can disable run_not_found retries", async () => {
    const client = h.makeClient({ feedbackNotFoundRetries: 0 });
    h.server.queueFeedback(errorReply(404, "run_not_found", "not persisted"));
    const run = await endedRun(client);
    await expect(client.feedback(run.id, { score: 1 })).rejects.toMatchObject({ statusCode: 404 });
    expect(feedbackRequests(h.server)).toHaveLength(1);
    expect(client.metrics.retries).toBe(0);
  });

  it("does not retry other 404 codes", async () => {
    const client = h.makeClient({ feedbackNotFoundRetries: 4 });
    h.server.queueFeedback(errorReply(404, "project_not_found", "nope"));
    const run = await endedRun(client);
    await expect(client.feedback(run.id, { score: 1 })).rejects.toMatchObject({ code: "project_not_found" });
    expect(feedbackRequests(h.server)).toHaveLength(1);
    expect(client.metrics.retries).toBe(0);
  });

  it("retries 429 (honoring Retry-After: 0) and 503 with the same idempotency key", async () => {
    const sleeps: number[] = [];
    const client = h.makeClient();
    client.sleep = async (ms: number) => {
      sleeps.push(ms);
    };
    h.server.queueFeedback(
      { status: 429, body: { error: { code: "rate_limited", message: "slow down" } }, headers: { "Retry-After": "0" } },
      errorReply(503, "not_ready", "db unavailable"),
    );
    const run = await endedRun(client);
    const result = await client.feedback(run.id, { key: "quality", score: 1, comment: "ok" });
    expect(result).not.toBeNull();
    const feedbacks = feedbackRequests(h.server);
    expect(feedbacks).toHaveLength(3);
    expect(new Set(feedbacks.map((r) => r.body.idempotency_key)).size).toBe(1);
    expect(sleeps[0]).toBe(0);
    expect(sleeps[1]).toBeGreaterThan(0);
    expect(client.metrics.retries).toBe(2);
  });

  it("retries network errors then succeeds", async () => {
    const client = h.makeClient();
    client.sleep = async () => {};
    h.server.queueFeedback("destroy");
    const run = await endedRun(client);
    const result = await client.feedback(run.id, { score: 1 });
    expect(result).not.toBeNull();
    expect(feedbackRequests(h.server)).toHaveLength(2);
    expect(client.metrics.retries).toBe(1);
  });

  it("retries timeouts then succeeds", async () => {
    const client = h.makeClient({ timeoutMs: 40 });
    client.sleep = async () => {};
    h.server.queueFeedback({ status: 201, body: { feedback: { id: "slow" }, deduplicated: false }, delayMs: 250 });
    const run = await endedRun(client);
    const result = await client.feedback(run.id, { score: 1 });
    expect(result).not.toBeNull();
    expect(feedbackRequests(h.server)).toHaveLength(2);
    expect(client.metrics.retries).toBe(1);
  });

  it.each([
    [401, "invalid_api_key"],
    [403, "forbidden"],
    [422, "validation_error"],
    [413, "payload_too_large"],
    [409, "project_archived"],
  ])("does not retry terminal HTTP %i (%s)", async (status, code) => {
    const client = h.makeClient();
    client.sleep = async () => {
      throw new Error("sleep must not be called for terminal errors");
    };
    h.server.queueFeedback(errorReply(status, code, `bad ${code}`));
    const run = await endedRun(client);
    const rejection = await client.feedback(run.id, { score: 1 }).catch((err) => err);
    expect(rejection).toBeInstanceOf(OpenSmithAPIError);
    expect(rejection.statusCode).toBe(status);
    expect(rejection.code).toBe(code);
    expect(feedbackRequests(h.server)).toHaveLength(1);
    expect(client.metrics.retries).toBe(0);
    expect(`${rejection}`).not.toContain(API_KEY);
  });

  it("throws RetryExhaustedError after feedback retry exhaustion", async () => {
    const client = h.makeClient({ maxRetries: 1 });
    client.sleep = async () => {};
    h.server.queueFeedback(errorReply(503, "not_ready", "db unavailable"), errorReply(503, "not_ready", "db unavailable"));
    const run = await endedRun(client);
    const rejection = await client.feedback(run.id, { score: 1 }).catch((err) => err);
    expect(rejection).toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect(rejection.attempts).toBe(2);
    expect(rejection.cause).toBeInstanceOf(OpenSmithAPIError);
    expect(rejection.cause.statusCode).toBe(503);
    expect(feedbackRequests(h.server)).toHaveLength(2);
    expect(client.metrics.retries).toBe(1);
  });

  it("throws RetryExhaustedError after feedback network exhaustion", async () => {
    const client = h.makeClient({ maxRetries: 1 });
    client.sleep = async () => {};
    h.server.queueFeedback("destroy", "destroy");
    const run = await endedRun(client);
    const rejection = await client.feedback(run.id, { score: 1 }).catch((err) => err);
    expect(rejection).toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect(rejection.attempts).toBe(2);
    expect(rejection.cause).toBeInstanceOf(OpenSmithNetworkError);
  });

  it("raises a serialization error for non-JSON metadata (after flushing run events)", async () => {
    const client = h.makeClient();
    const run = await endedRun(client, false);
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    await expect(client.feedback(run.id, { score: 1, metadata: circular })).rejects.toBeInstanceOf(
      OpenSmithSerializationError,
    );
    expect(feedbackRequests(h.server)).toHaveLength(0);
    expect(batchRequests(h.server)).toHaveLength(1);
    expect(client.metrics.accepted).toBe(2);
  });

  it("validates feedback arguments before any network call", async () => {
    const client = h.makeClient();
    await expect(client.feedback("", { score: 1 })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", "quality")).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { comment: "   " })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { comment: "" })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { key: "", score: 1 })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: Number.NaN })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: Number.POSITIVE_INFINITY })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: "1" as any })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: 1, source: "bot" as any })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: 1, createdByLabel: 123 as any })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: 1, metadata: ["nope"] as any })).rejects.toBeInstanceOf(OpenSmithConfigError);
    await expect(client.feedback("run-1", { score: 1, idempotencyKey: "" })).rejects.toBeInstanceOf(OpenSmithConfigError);
    expect(h.server.requests).toHaveLength(0);
  });

  it("rejects feedback after shutdown without sending", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    await client.shutdown();
    await expect(client.feedback(run.id, { score: 1 })).rejects.toBeInstanceOf(OpenSmithError);
    expect(feedbackRequests(h.server)).toHaveLength(0);
  });

  it("normalizes a raw feedback body into the envelope", async () => {
    const client = h.makeClient();
    h.server.queueFeedback({ status: 201, body: { id: "fb-raw", run_id: "r", key: "quality" } });
    const run = await endedRun(client);
    const result = await client.feedback(run.id, { score: 1 });
    expect(result).toEqual({ feedback: { id: "fb-raw", run_id: "r", key: "quality" }, deduplicated: false });
  });

  it("sends nested metadata and null values unchanged", async () => {
    const client = h.makeClient();
    const run = await endedRun(client);
    await client.feedback(run.id, { score: 1, metadata: { nested: { a: [1, 2] }, n: null } });
    expect(feedbackRequests(h.server)[0].body.metadata).toEqual({ nested: { a: [1, 2] }, n: null });
  });
});
