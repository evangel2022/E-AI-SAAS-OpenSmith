import { describe, expect, it } from "vitest";

import {
  OpenSmithAPIError,
  OpenSmithNetworkError,
  OpenSmithRetryExhaustedError,
  OpenSmithTimeoutError,
} from "../src/index.js";
import {
  API_KEY,
  batchRequests,
  emittedEvents,
  errorReply,
  useHarness,
  type Reply,
} from "./harness.js";

const h = useHarness();

function threeEventRun(client: ReturnType<typeof h.makeClient>) {
  const ref = client.createRun({ name: "retry-run", runType: "chain" });
  client.updateRun(ref.id, { outputs: { partial: true } });
  client.endRun(ref.id, { outputs: { final: true } });
  return ref;
}

describe("batch retry policy, terminal errors and partial success", () => {
  it("retries a connection reset and then succeeds (same batch_id + event ids)", async () => {
    h.server.queue("destroy");
    const client = h.makeClient();
    await client.trace({ name: "net" }, async (trace) => {
      await trace.run({ name: "net-run" }, async () => {});
    });
    await client.flush();

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(2);
    expect(requests[0].body.batch_id).toBe(requests[1].body.batch_id);
    expect(requests[0].body.events.map((e: any) => e.event_id)).toEqual(
      requests[1].body.events.map((e: any) => e.event_id),
    );
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(0);
    expect(client.metrics.retries).toBe(1);
    expect(client.metrics.batchesSent).toBe(2);
    expect(client.lastError).toBeNull();
    expect(emittedEvents(h.server)[1].end.status).toBe("succeeded");
  });

  it("retries a request timeout and then succeeds", async () => {
    h.server.queue({ status: 202, body: {}, delayMs: 250 });
    const client = h.makeClient({ timeoutMs: 40 });
    await client.trace({ name: "timeout" }, async (trace) => {
      await trace.run({ name: "timeout-run" }, async () => {});
    });
    await client.flush();
    expect(batchRequests(h.server)).toHaveLength(2);
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.retries).toBe(1);
    expect(client.lastError).toBeNull();
  });

  it("honors Retry-After: 0 and retries 503 with exponential backoff + jitter", async () => {
    const sleeps: number[] = [];
    h.server.queue(
      { status: 429, body: { error: { code: "rate_limited", message: "slow down" } }, headers: { "Retry-After": "0" } },
      errorReply(503, "not_ready", "database unavailable"),
    );
    const client = h.makeClient();
    client.sleep = async (ms: number) => {
      sleeps.push(ms);
    };
    await client.trace({ name: "backoff" }, async (trace) => {
      await trace.run({ name: "backoff-run" }, async () => {});
    });
    await client.flush();

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(3);
    expect(new Set(requests.map((r) => r.body.batch_id)).size).toBe(1);
    expect(sleeps[0]).toBe(0); // Retry-After: 0 honored exactly
    expect(sleeps[1]).toBeGreaterThan(0); // exponential backoff + jitter for the 503
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(0);
    expect(client.metrics.retries).toBe(2);
    expect(client.metrics.batchesSent).toBe(3);
    expect(client.lastError).toBeNull();
  });

  it("exhausts retries on repeated 503 and reports a typed error with event ids", async () => {
    const errors: unknown[] = [];
    h.server.queue(errorReply(503, "not_ready", "db unavailable"), errorReply(503, "not_ready", "db unavailable"), errorReply(503, "not_ready", "db unavailable"));
    const client = h.makeClient({ maxRetries: 2, onError: (err) => errors.push(err), retryBaseDelayMs: 1 });
    client.sleep = async () => {};
    threeEventRun(client);
    await client.flush();

    expect(batchRequests(h.server)).toHaveLength(3); // initial + 2 retries; never a 4th
    expect(client.metrics.accepted).toBe(0);
    expect(client.metrics.rejected).toBe(3);
    expect(client.metrics.retries).toBe(2);
    expect(client.metrics.droppedEvents).toBe(0);
    expect(client.pendingEvents).toBe(0);
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithRetryExhaustedError;
    expect(err).toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect(err.attempts).toBe(3);
    expect(err.code).toBe("retries_exhausted");
    expect(err.cause).toBeInstanceOf(OpenSmithAPIError);
    expect((err.cause as OpenSmithAPIError).statusCode).toBe(503);
    expect((err.cause as OpenSmithAPIError).code).toBe("not_ready");
    expect(err.eventIds).toHaveLength(3);
    expect(client.lastError).toBe(err);
  });

  it("exhausts retries on persistent network failures", async () => {
    const errors: unknown[] = [];
    h.server.queue("destroy", "destroy", "destroy");
    const client = h.makeClient({ maxRetries: 2, onError: (err) => errors.push(err) });
    client.sleep = async () => {};
    await client.trace({ name: "net-exhaust" }, async (trace) => {
      await trace.run({ name: "x" }, async () => {});
    });
    await client.flush();

    expect(batchRequests(h.server)).toHaveLength(3);
    expect(client.metrics.rejected).toBe(2);
    expect(client.metrics.accepted).toBe(0);
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithRetryExhaustedError;
    expect(err).toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect(err.cause).toBeInstanceOf(OpenSmithNetworkError);
    expect(err.attempts).toBe(3);
    expect(client.pendingEvents).toBe(0);
  });

  it("exhausts retries on persistent timeouts (cause is TimeoutError)", async () => {
    const errors: unknown[] = [];
    h.server.queue({ status: 202, body: {}, delayMs: 200 }, { status: 202, body: {}, delayMs: 200 });
    const client = h.makeClient({ maxRetries: 1, timeoutMs: 30, onError: (err) => errors.push(err) });
    client.sleep = async () => {};
    client.createRun({ name: "x" });
    await client.flush();
    expect(batchRequests(h.server)).toHaveLength(2);
    expect(errors[0]).toBeInstanceOf(OpenSmithRetryExhaustedError);
    expect((errors[0] as OpenSmithRetryExhaustedError).cause).toBeInstanceOf(OpenSmithTimeoutError);
    expect(client.metrics.rejected).toBe(1);
  });

  it.each([
    [401, "invalid_api_key"],
    [403, "api_key_scope"],
    [400, "unsupported_data_format_version"],
    [413, "payload_too_large"],
    [422, "validation_error"],
    [409, "project_archived"],
  ])("treats HTTP %i (%s) as terminal for the batch", async (status, code) => {
    const errors: unknown[] = [];
    h.server.queue(errorReply(status, code, `server says ${code}`));
    const client = h.makeClient({ maxRetries: 3, onError: (err) => errors.push(err) });
    client.sleep = async () => {
      throw new Error("sleep must not be called for terminal errors");
    };
    await client.trace({ name: "terminal" }, async (trace) => {
      await trace.run({ name: "terminal-run" }, async (run) => {
        run.setOutputs({ x: 1 });
      });
    });
    await client.flush();

    expect(batchRequests(h.server)).toHaveLength(1);
    expect(client.metrics.accepted).toBe(0);
    expect(client.metrics.rejected).toBe(2);
    expect(client.metrics.retries).toBe(0);
    expect(client.pendingEvents).toBe(0);
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithAPIError;
    expect(err).toBeInstanceOf(OpenSmithAPIError);
    expect(err.statusCode).toBe(status);
    expect(err.code).toBe(code);
    expect(err.eventIds).toEqual(batchRequests(h.server)[0].body.events.map((e: any) => e.event_id));
    expect(client.lastError).toBe(err);
    // The API key must never appear in errors.
    expect(`${err}`).not.toContain(API_KEY);
    expect(JSON.stringify(err)).not.toContain(API_KEY);
  });

  it("retries a 500 once and then treats 401 as terminal", async () => {
    const errors: unknown[] = [];
    h.server.queue(errorReply(500, "internal_error"), errorReply(401, "invalid_api_key"));
    const client = h.makeClient({ maxRetries: 3, onError: (err) => errors.push(err), retryBaseDelayMs: 1 });
    client.sleep = async () => {};
    client.createRun({ name: "x" });
    await client.flush();
    expect(batchRequests(h.server)).toHaveLength(2);
    expect(client.metrics.retries).toBe(1);
    expect(client.metrics.rejected).toBe(1);
    const err = errors[0] as OpenSmithAPIError;
    expect(err).toBeInstanceOf(OpenSmithAPIError);
    expect(err.statusCode).toBe(401);
  });

  it("handles partial success: accepted kept, terminal rejected surfaced and not retried", async () => {
    const errors: unknown[] = [];
    let refId = "";
    h.server.queue((request, body): Reply => {
      const events = (body as any).events;
      expect(events.map((e: any) => e.op)).toEqual(["create", "update", "end"]);
      return {
        status: 202,
        body: {
          data_format_version: "1",
          batch_id: (body as any).batch_id,
          replayed: false,
          accepted: [
            { index: 0, event_id: events[0].event_id, op: "create", run_id: events[0].run.id, job_id: "job-0" },
            { index: 2, event_id: events[2].event_id, op: "end", run_id: events[2].run_id, job_id: "job-2" },
          ],
          rejected: [
            {
              index: 1,
              event_id: events[1].event_id,
              op: "update",
              run_id: events[1].run_id,
              error: { code: "validation_error", message: "outputs exceeds payload limit", field: "outputs" },
            },
          ],
        },
      };
    });
    const client = h.makeClient({ maxRetries: 3, onError: (err) => errors.push(err) });
    const ref = client.createRun({ name: "retry-run", runType: "chain" });
    refId = ref.id;
    client.updateRun(ref.id, { outputs: { partial: true } });
    client.endRun(ref.id, { outputs: { final: true } });
    await client.flush();

    expect(batchRequests(h.server)).toHaveLength(1); // accepted removed, rejected terminal -> no retry
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(1);
    expect(client.metrics.retries).toBe(0);
    expect(client.pendingEvents).toBe(0);
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithAPIError;
    expect(err).toBeInstanceOf(OpenSmithAPIError);
    expect(err.statusCode).toBe(202);
    expect(err.code).toBe("validation_error");
    expect(err.eventId).toBe(batchRequests(h.server)[0].body.events[1].event_id);
    expect(err.op).toBe("update");
    expect(err.runId).toBe(refId);
    expect(err.index).toBe(1);
    expect(err.details?.field).toBe("outputs");
    expect(err.eventIds).toEqual([err.eventId]);
    expect(client.lastError).toBe(err);
  });

  it("surfaces a retryable rejection after bounded attempts", async () => {
    const errors: unknown[] = [];
    const respond = (request: any, body: any): Reply => {
      const events = body.events;
      const accepted: any[] = [];
      const rejected: any[] = [];
      events.forEach((event: any, index: number) => {
        const runId = event.op === "create" ? event.run.id : event.run_id;
        if (event.op === "update") {
          rejected.push({
            index,
            event_id: event.event_id,
            op: "update",
            run_id: runId,
            error: { code: "service_unavailable", message: "still down" },
          });
        } else {
          accepted.push({ index, event_id: event.event_id, op: event.op, run_id: runId });
        }
      });
      return { status: 202, body: { data_format_version: "1", accepted, rejected } };
    };
    h.server.queue(respond, respond, respond);
    const client = h.makeClient({ maxRetries: 2, onError: (err) => errors.push(err) });
    client.sleep = async () => {};
    const ref = client.createRun({ name: "partial", runType: "chain" });
    client.updateRun(ref.id, { outputs: { partial: true } });
    client.endRun(ref.id, { outputs: { final: true } });
    await client.flush();

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(3); // initial + 2 requeues (maxRetries=2); 3rd rejection is terminal
    expect(requests[1].body.events).toHaveLength(1);
    expect(requests[1].body.events[0].op).toBe("update");
    expect(requests[1].body.events[0].event_id).toBe(requests[0].body.events[1].event_id);
    expect(requests[2].body.events[0].event_id).toBe(requests[0].body.events[1].event_id);
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(1);
    expect(client.metrics.retries).toBe(2);
    expect(errors).toHaveLength(1);
    const err = errors[0] as OpenSmithAPIError;
    expect(err).toBeInstanceOf(OpenSmithAPIError);
    expect(err.statusCode).toBe(202);
    expect(err.code).toBe("service_unavailable");
    expect(err.op).toBe("update");
    expect(err.runId).toBe(ref.id);
    expect(client.pendingEvents).toBe(0);
  });

  it("replays only the retryable rejected event when the retry succeeds", async () => {
    const first = (request: any, body: any): Reply => {
      const events = body.events;
      return {
        status: 202,
        body: {
          data_format_version: "1",
          accepted: [
            { index: 0, event_id: events[0].event_id, op: "create", run_id: events[0].run.id },
            { index: 2, event_id: events[2].event_id, op: "end", run_id: events[2].run_id },
          ],
          rejected: [
            {
              index: 1,
              event_id: events[1].event_id,
              op: "update",
              run_id: events[1].run_id,
              error: { code: "service_unavailable", message: "try again" },
            },
          ],
        },
      };
    };
    h.server.queue(first);
    const client = h.makeClient({ maxRetries: 3 });
    client.sleep = async () => {};
    const ref = client.createRun({ name: "partial-ok", runType: "chain" });
    client.updateRun(ref.id, { outputs: { partial: true } });
    client.endRun(ref.id, { outputs: { final: true } });
    await client.flush();

    const requests = batchRequests(h.server);
    expect(requests).toHaveLength(2);
    const firstEvents = requests[0].body.events;
    const secondEvents = requests[1].body.events;
    expect(firstEvents).toHaveLength(3);
    expect(secondEvents).toHaveLength(1);
    expect(secondEvents[0].event_id).toBe(firstEvents[1].event_id);
    expect(secondEvents[0].patch).toEqual({ outputs: { partial: true } });
    expect(requests[0].body.batch_id).not.toBe(requests[1].body.batch_id);
    expect(client.metrics.accepted).toBe(3);
    expect(client.metrics.rejected).toBe(0);
    expect(client.metrics.retries).toBe(1);
    expect(client.lastError).toBeNull();
    expect(client.pendingEvents).toBe(0);
  });

  it("matches rejected items by index when event_id is omitted", async () => {
    const errors: unknown[] = [];
    h.server.queue((request, body): Reply => {
      const events = (body as any).events;
      return {
        status: 202,
        body: {
          data_format_version: "1",
          accepted: [{ index: 0, event_id: events[0].event_id, op: "create" }],
          rejected: [{ index: 1, error: { code: "payload_too_large", message: "too big" } }],
        },
      };
    });
    const client = h.makeClient({ onError: (err) => errors.push(err) });
    const ref = client.createRun({ name: "idx" });
    client.updateRun(ref.id, { outputs: { x: 1 } });
    await client.flush();
    expect(client.metrics.accepted).toBe(1);
    expect(client.metrics.rejected).toBe(1);
    expect((errors[0] as OpenSmithAPIError).eventId).toBe(batchRequests(h.server)[0].body.events[1].event_id);
    expect((errors[0] as OpenSmithAPIError).code).toBe("payload_too_large");
  });

  it("accepts a 2xx response with an empty body", async () => {
    h.server.queue({ status: 202, raw: "" });
    const client = h.makeClient();
    client.createRun({ name: "empty-body" });
    await client.flush();
    expect(client.metrics.accepted).toBe(1);
    expect(client.metrics.rejected).toBe(0);
    expect(client.lastError).toBeNull();
  });

  it("accepts a replayed batch response", async () => {
    h.server.queue((request, body): Reply => {
      const events = (body as any).events;
      return {
        status: 202,
        body: {
          data_format_version: "1",
          batch_id: (body as any).batch_id,
          replayed: true,
          accepted: events.map((e: any, i: number) => ({
            index: i,
            event_id: e.event_id,
            op: e.op,
            run_id: e.op === "create" ? e.run.id : e.run_id,
          })),
          rejected: [],
        },
      };
    });
    const client = h.makeClient();
    await client.trace({ name: "replay" }, async (trace) => {
      await trace.run({ name: "x" }, async () => {});
    });
    await client.flush();
    expect(client.metrics.accepted).toBe(2);
    expect(client.metrics.rejected).toBe(0);
    expect(client.lastError).toBeNull();
  });
});
