/**
 * Real-backend end-to-end check for the OpenSmith TypeScript SDK.
 *
 * Uses the BUILT SDK (`../dist/index.js`; run `npm run build` first or `npm run e2e`).
 *
 * Gated by environment variables:
 *   OPENSMITH_BASE_URL   web origin (e.g. http://127.0.0.1:18080) or .../api/v1 URL
 *   OPENSMITH_API_KEY    project-scoped ingest API key (osm_live_...)
 *   OPENSMITH_THREAD_ID  optional fixed thread id
 *   OPENSMITH_PROJECT_ID + OPENSMITH_SESSION_COOKIE
 *                        optional: also verify the uploaded trace via the read API
 *                        (session cookie auth; GET is CSRF-exempt). Without them
 *                        the script prints trace/run/thread/batch/job/feedback IDs
 *                        for manual verification and exits 0.
 *
 * The script wraps global fetch with a pass-through recorder to capture batch IDs,
 * accepted job IDs, event IDs and feedback IDs for the summary. It never prints
 * the API key or session cookie.
 *
 * Run:
 *   cd sdks/typescript && npm install && npm run build && cd ../..
 *   $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'; $env:OPENSMITH_API_KEY='osm_live_...'
 *   cd sdks/typescript && npm run e2e
 *
 * Exit codes: 0 = uploaded (and verified if read env provided); 2 = missing env
 * (printed as SKIPPED, not an upload); 1 = failure.
 */

import { randomUUID } from "node:crypto";
import process from "node:process";

import {
  OpenSmith,
  OpenSmithAPIError,
  SDK_VERSION,
  type FeedbackResponse,
  type Run,
  type Trace,
} from "../dist/index.js";

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

interface BatchRecord {
  method: string;
  path: string;
  httpStatus: number;
  batchId?: string;
  eventCount: number;
  ops: string[];
  eventIds: string[];
  replayed?: boolean;
  accepted?: Array<{ event_id?: string; op?: string; run_id?: string; job_id?: string }>;
  rejected?: unknown[];
}

interface FeedbackRecord {
  method: string;
  path: string;
  httpStatus: number;
  runId?: string;
  idempotencyKey?: string;
  idempotencyHeader?: string | null;
  feedbackId?: string;
  deduplicated?: boolean;
}

const recorded: { batches: BatchRecord[]; feedbacks: FeedbackRecord[] } = { batches: [], feedbacks: [] };

/** Pass-through fetch recorder: captures batch/job/feedback IDs without altering requests. */
function installRecorder(): () => void {
  const realFetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    let reqBody: any = null;
    if (init && typeof init.body === "string") {
      try {
        reqBody = JSON.parse(init.body);
      } catch {
        reqBody = null;
      }
    }
    const res = await realFetch(input, init);
    try {
      const clone = res.clone();
      let data: any = null;
      try {
        data = await clone.json();
      } catch {
        data = null;
      }
      if (url.endsWith("/runs/batch")) {
        const record: BatchRecord = {
          method: init?.method ?? "GET",
          path: new URL(url).pathname,
          httpStatus: res.status,
          batchId: reqBody?.batch_id,
          eventCount: Array.isArray(reqBody?.events) ? reqBody.events.length : 0,
          ops: Array.isArray(reqBody?.events) ? reqBody.events.map((e: any) => e.op) : [],
          eventIds: Array.isArray(reqBody?.events) ? reqBody.events.map((e: any) => e.event_id) : [],
        };
        if (res.status === 202 && data && typeof data === "object") {
          record.replayed = data.replayed;
          record.accepted = data.accepted ?? [];
          record.rejected = data.rejected ?? [];
        }
        recorded.batches.push(record);
      } else if (url.endsWith("/feedback")) {
        const record: FeedbackRecord = {
          method: init?.method ?? "GET",
          path: new URL(url).pathname,
          httpStatus: res.status,
          runId: reqBody?.run_id,
          idempotencyKey: reqBody?.idempotency_key,
          idempotencyHeader: new Headers(init?.headers).get("idempotency-key"),
        };
        if (data && typeof data === "object" && data.feedback && typeof data.feedback === "object") {
          record.feedbackId = data.feedback.id;
          record.deduplicated = data.deduplicated;
        }
        recorded.feedbacks.push(record);
      }
    } catch {
      // recording is best-effort and must never break the SDK request
    }
    return res;
  };
  return () => {
    globalThis.fetch = realFetch;
  };
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Submit feedback after flushing; tolerate worker persistence lag (404 run_not_found).
 * The same idempotency key is reused across retries.
 */
async function submitFeedback(
  client: OpenSmith,
  runId: string,
  opts: { key?: string; score?: number; comment?: string; idempotencyKey?: string },
): Promise<FeedbackResponse | null> {
  const idempotencyKey = opts.idempotencyKey ?? randomUUID();
  const deadline = Date.now() + 25_000;
  let delay = 250;
  for (;;) {
    try {
      return await client.feedback(runId, {
        key: opts.key ?? "quality",
        score: opts.score ?? 1,
        comment: opts.comment ?? "E2E typescript feedback",
        createdByLabel: "sdks/typescript/scripts/e2e-real.ts",
        metadata: { e2e: true, sdk: "typescript" },
        idempotencyKey,
      });
    } catch (err) {
      if (
        err instanceof OpenSmithAPIError &&
        err.statusCode === 404 &&
        err.code === "run_not_found" &&
        Date.now() < deadline
      ) {
        await sleep(delay);
        delay = Math.min(delay * 1.5, 2000);
        continue;
      }
      throw err;
    }
  }
}

function originOf(baseUrl: string): string {
  const u = new URL(baseUrl);
  return `${u.protocol}//${u.host}`;
}

function cookieHeader(value: string): string {
  let v = value.trim();
  if (v.toLowerCase().startsWith("cookie:")) v = v.slice(v.indexOf(":") + 1).trim();
  if (!v.includes("opensmith_session=")) v = `opensmith_session=${v}`;
  return v;
}

interface TraceDetail {
  runs: Array<Record<string, any>>;
  feedback: Array<Record<string, any>>;
  trace: Record<string, any>;
}

async function readTrace(
  origin: string,
  traceId: string,
  projectId: string,
  cookie: string,
  expectedNames: string[],
  timeoutMs = 30_000,
): Promise<TraceDetail> {
  const deadline = Date.now() + timeoutMs;
  const url = `${origin}/api/v1/traces/${traceId}?project_id=${encodeURIComponent(projectId)}`;
  let last = "no response";
  while (Date.now() < deadline) {
    try {
      const res = await fetch(url, {
        headers: { Cookie: cookie, Accept: "application/json" },
        signal: AbortSignal.timeout(8_000),
      });
      if (res.status === 200) {
        const data = (await res.json()) as TraceDetail;
        const runs = Array.isArray(data.runs) ? data.runs : [];
        const names = new Set(runs.map((r) => r.name));
        if (runs.length > 0 && expectedNames.every((n) => names.has(n)) && runs.every((r) => TERMINAL.has(r.status))) {
          return data;
        }
        last = `runs=${JSON.stringify([...names])} statuses=${JSON.stringify(runs.map((r) => r.status))}`;
      } else {
        last = `HTTP ${res.status}`;
      }
    } catch (err) {
      last = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    }
    await sleep(350);
  }
  throw new Error(`trace ${traceId} not fully visible within ${timeoutMs}ms (last: ${last})`);
}

interface VerifyInput {
  baseUrl: string;
  projectId: string;
  cookie: string;
  trace1Id: string;
  trace2Id: string;
  explicitTraceId: string;
  root1Id: string;
  root2Id: string;
  threadId: string;
}

async function verifyReadApi(input: VerifyInput): Promise<Record<string, unknown>> {
  const origin = originOf(input.baseUrl);
  const cookie = cookieHeader(input.cookie);

  const t1 = await readTrace(origin, input.trace1Id, input.projectId, cookie, [
    "support-agent",
    "retrieve.return_policy",
    "llm.draft_reply",
    "lookup_ticket_history",
  ]);
  const runs1 = new Map(t1.runs.map((r) => [r.name, r]));
  const agent1 = runs1.get("support-agent")!;
  const llm1 = runs1.get("llm.draft_reply")!;
  const failedTool = runs1.get("lookup_ticket_history")!;
  if (agent1.status !== "succeeded") throw new Error(`agent1 status: ${agent1.status}`);
  if (failedTool.status !== "failed") throw new Error(`failing tool status: ${failedTool.status}`);
  if (failedTool.error?.type !== "Error") throw new Error(`failing tool error type: ${failedTool.error?.type}`);
  if (llm1.token_usage?.input_tokens !== 120) throw new Error(`llm1 input tokens: ${llm1.token_usage?.input_tokens}`);
  if (llm1.model !== "mock-llm-v1" || llm1.provider !== "mock") throw new Error("llm1 model/provider mismatch");
  if (llm1.parent_run_id !== input.root1Id) throw new Error("llm1 parent mismatch");
  if (!t1.runs.every((r) => r.thread_id === input.threadId)) throw new Error("trace1 thread_id mismatch");
  if (!t1.feedback.some((f) => f.run_id === input.root1Id)) throw new Error("trace1 feedback missing");
  if (t1.trace?.status !== "failed") throw new Error(`trace1 status expected failed: ${t1.trace?.status}`);

  const t2 = await readTrace(origin, input.trace2Id, input.projectId, cookie, ["support-agent", "llm.draft_reply"]);
  if (!t2.runs.every((r) => r.status === "succeeded")) throw new Error("trace2 not all succeeded");
  if (!t2.runs.every((r) => r.thread_id === input.threadId)) throw new Error("trace2 thread_id mismatch");
  if (!t2.feedback.some((f) => f.run_id === input.root2Id)) throw new Error("trace2 feedback missing");
  if (t2.trace?.status !== "succeeded") throw new Error(`trace2 status expected succeeded: ${t2.trace?.status}`);

  const te = await readTrace(origin, input.explicitTraceId, input.projectId, cookie, ["manual.explicit"]);
  const explicitRun = te.runs.find((r) => r.name === "manual.explicit")!;
  if (explicitRun.status !== "succeeded") throw new Error(`explicit run status: ${explicitRun.status}`);
  if (explicitRun.outputs?.final !== true) throw new Error("explicit run outputs mismatch");
  if (explicitRun.token_usage?.input_tokens !== 7 || explicitRun.token_usage?.output_tokens !== 3) {
    throw new Error(`explicit token usage mismatch: ${JSON.stringify(explicitRun.token_usage)}`);
  }
  if (explicitRun.token_usage?.total_tokens !== 10) throw new Error("explicit total_tokens mismatch");

  return {
    enabled: true,
    trace1: {
      traceId: input.trace1Id,
      status: t1.trace?.status,
      runCount: t1.runs.length,
      failedRuns: t1.runs.filter((r) => r.status === "failed").map((r) => r.name),
      feedbackIds: t1.feedback.map((f) => f.id),
    },
    trace2: {
      traceId: input.trace2Id,
      status: t2.trace?.status,
      runCount: t2.runs.length,
      feedbackIds: t2.feedback.map((f) => f.id),
    },
    explicit: { traceId: input.explicitTraceId, runId: explicitRun.id, status: explicitRun.status },
  };
}

interface Summary {
  ok: boolean;
  sdk: string;
  sdkVersion: string;
  baseUrl: string;
  threadId: string;
  runs: Record<string, string>;
  traces: Record<string, string>;
  feedback: Record<string, unknown>;
  metrics: Record<string, number>;
  batches: BatchRecord[];
  feedbacks: FeedbackRecord[];
  verification: Record<string, unknown>;
}

async function main(): Promise<number> {
  const argv = process.argv.slice(2);
  const baseUrl = process.env.OPENSMITH_BASE_URL;
  const apiKey = process.env.OPENSMITH_API_KEY;
  if (!baseUrl || !apiKey) {
    console.log("SKIPPED: OPENSMITH_BASE_URL and OPENSMITH_API_KEY are required for the real TypeScript SDK E2E.");
    console.log("Example (PowerShell): $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'; $env:OPENSMITH_API_KEY='osm_live_...'");
    return 2;
  }
  const projectId = process.env.OPENSMITH_PROJECT_ID;
  const cookie = process.env.OPENSMITH_SESSION_COOKIE;
  let wantVerify = Boolean(projectId && cookie);
  if (argv.includes("--no-verify")) wantVerify = false;
  if (argv.includes("--verify")) wantVerify = true;
  if (wantVerify && (!projectId || !cookie)) {
    console.error("Read-API verification requested (--verify) but OPENSMITH_PROJECT_ID / OPENSMITH_SESSION_COOKIE are missing.");
    return 1;
  }

  const threadId = process.env.OPENSMITH_THREAD_ID || `sdk-e2e-ts-${randomUUID().replace(/-/g, "").slice(0, 12)}`;
  const restoreFetch = installRecorder();
  const client = new OpenSmith({ baseUrl, apiKey, flushIntervalMs: 1000 });
  const summary: Summary = {
    ok: false,
    sdk: "typescript",
    sdkVersion: SDK_VERSION,
    baseUrl,
    threadId,
    runs: {},
    traces: {},
    feedback: {},
    metrics: {},
    batches: recorded.batches,
    feedbacks: recorded.feedbacks,
    verification: { enabled: false },
  };

  try {
    // ---- Trace 1: nested agent -> retriever / llm / tool, with a handled tool error.
    let agent1!: Run;
    await client.trace({ name: "sdk-e2e-ts-turn-1", threadId }, async (trace1: Trace) => {
      summary.traces.turn1 = trace1.traceId;
      await trace1.run(
        {
          name: "support-agent",
          runType: "agent",
          inputs: { question: "Where is order A-1001?" },
          metadata: { e2e: true, sdk: "typescript", simulated: true },
          tags: ["e2e", "typescript", "simulated"],
        },
        async (agent) => {
          agent1 = agent;
          summary.runs.agent = agent.id;
          agent.addEvent("agent.started", { turn: 1 });

          await trace1.run(
            {
              name: "retrieve.return_policy",
              runType: "retriever",
              inputs: { query: "return policy" },
              metadata: { simulated: true },
            },
            async (retriever) => {
              retriever.setOutputs({ documents: [{ id: "policy-returns", text: "30 days unopened." }] });
              retriever.addEvent("retriever.hits", { count: 1 });
            },
          );

          await trace1.run(
            {
              name: "llm.draft_reply",
              runType: "llm",
              model: "mock-llm-v1",
              provider: "mock",
              inputs: { prompt: "Where is order A-1001?" },
              metadata: { simulated: true, note: "no external model call" },
              tags: ["simulated", "llm"],
            },
            async (llm) => {
              summary.runs.llm1 = llm.id;
              llm.addEvent("llm.request", { model: "mock-llm-v1", provider: "mock" });
              llm.setOutputs({ text: "It ships today." });
              llm.setTokenUsage({ inputTokens: 120, outputTokens: 48, cachedTokens: 32 });
              llm.addEvent("llm.response", { finish_reason: "stop", simulated: true });
            },
          );

          // Handled tool error: the child run is marked failed with a captured exception;
          // the parent agent catches it and still succeeds.
          let handled: Record<string, unknown> = {};
          try {
            await trace1.run(
              {
                name: "lookup_ticket_history",
                runType: "tool",
                inputs: { customer_id: "cust-42" },
                metadata: { simulated: true, fault_injection: true },
              },
              async (failingTool) => {
                summary.runs.failingTool = failingTool.id;
                throw new Error("simulated ticket-system outage");
              },
            );
          } catch (err) {
            handled = {
              type: err instanceof Error ? err.name : "Error",
              message: err instanceof Error ? err.message : String(err),
            };
            agent.addEvent("tool.fallback", handled);
          }

          agent.setOutputs({ answer: "It ships today.", degraded: true, simulated: true });
          agent.addMetadata("handled_error", handled);
        },
      );
    });

    // ---- Trace 2: same thread, follow-up turn.
    let agent2!: Run;
    await client.trace({ name: "sdk-e2e-ts-turn-2", threadId }, async (trace2: Trace) => {
      summary.traces.turn2 = trace2.traceId;
      await trace2.run(
        {
          name: "support-agent",
          runType: "agent",
          inputs: { question: "How long do I have to return it?" },
          metadata: { e2e: true, sdk: "typescript", simulated: true, turn: 2 },
          tags: ["e2e", "typescript", "simulated"],
        },
        async (agent) => {
          agent2 = agent;
          summary.runs.agent2 = agent.id;
          await trace2.run(
            {
              name: "llm.draft_reply",
              runType: "llm",
              model: "mock-llm-v1",
              provider: "mock",
              metadata: { simulated: true },
              inputs: { prompt: "How long do I have to return it?" },
            },
            async (llm) => {
              summary.runs.llm2 = llm.id;
              llm.setOutputs({ text: "30 days for unopened items." });
              llm.setTokenUsage({ inputTokens: 80, outputTokens: 32 });
              llm.addEvent("llm.response", { simulated: true });
            },
          );
          agent.setOutputs({ answer: "30 days for unopened items.", simulated: true });
        },
      );
    });

    // ---- Explicit lower-level lifecycle on its own trace (create/update/end in order).
    const manual = client.createRun({
      name: "manual.explicit",
      runType: "chain",
      inputs: { source: "explicit-create" },
      metadata: { e2e: true, sdk: "typescript" },
    });
    summary.traces.explicit = manual.traceId;
    summary.runs.explicit = manual.id;
    // Per-run ordering probe: update sets a PARTIAL outputs snapshot, then end sends a
    // DIFFERENT final outputs snapshot in the same batch. The backend serializes jobs per
    // run by ingestion seq (last_job_seq), so the stored outputs must deterministically be
    // {"final": true} even though worker jobs may be processed out of order.
    client.updateRun(manual.id, {
      outputs: { partial: true },
      metadata: { stage: "draft" },
      token_usage: { input_tokens: 7 },
    });
    client.endRun(manual.id, "succeeded", {
      outputs: { final: true },
      tokenUsage: { outputTokens: 3 },
      events: [{ name: "manual.finished" }],
    });

    await client.flush();

    // ---- Feedback (flushes first; bounded wait for worker persistence).
    const idem1 = randomUUID();
    const fb1 = await submitFeedback(client, agent1.id, {
      key: "quality",
      score: 1,
      comment: "E2E typescript: grounded answer, handled fallback.",
      idempotencyKey: idem1,
    });
    const fb1Replay = await submitFeedback(client, agent1.id, {
      key: "quality",
      score: 1,
      comment: "E2E typescript: grounded answer, handled fallback.",
      idempotencyKey: idem1,
    });
    const fb2 = await submitFeedback(client, agent2.id, {
      key: "quality",
      score: 1,
      comment: "E2E typescript: follow-up answered.",
    });

    if (!fb1 || !fb1Replay || !fb2) throw new Error("feedback unexpectedly returned null");
    if (fb1.deduplicated !== false) throw new Error(`first feedback unexpectedly deduplicated: ${fb1.deduplicated}`);
    if (fb1Replay.deduplicated !== true) throw new Error(`feedback replay not marked deduplicated: ${fb1Replay.deduplicated}`);
    if (fb1.feedback?.id !== fb1Replay.feedback?.id) throw new Error("feedback replay returned a different feedback id");

    summary.feedback = {
      first: { id: fb1.feedback?.id, deduplicated: fb1.deduplicated },
      replay: { id: fb1Replay.feedback?.id, deduplicated: fb1Replay.deduplicated },
      second: { id: fb2.feedback?.id, deduplicated: fb2.deduplicated },
    };

    await client.shutdown();
    summary.metrics = { ...client.metrics };
    summary.ok = true;

    restoreFetch();

    if (wantVerify) {
      summary.verification = await verifyReadApi({
        baseUrl,
        projectId: projectId!,
        cookie: cookie!,
        trace1Id: summary.traces.turn1,
        trace2Id: summary.traces.turn2,
        explicitTraceId: summary.traces.explicit,
        root1Id: summary.runs.agent,
        root2Id: summary.runs.agent2,
        threadId,
      });
    } else {
      summary.verification = {
        enabled: false,
        note: "No OPENSMITH_PROJECT_ID/OPENSMITH_SESSION_COOKIE (or --no-verify); IDs printed for manual verification.",
      };
    }

    // Fail loudly if the recording captured rejected events or non-202 batches.
    for (const batch of summary.batches) {
      if (batch.httpStatus !== 202) throw new Error(`batch ${batch.batchId} returned HTTP ${batch.httpStatus}`);
      if (batch.rejected && batch.rejected.length > 0) throw new Error(`batch ${batch.batchId} has rejected events`);
    }
    if (summary.feedbacks.length < 3) throw new Error(`expected >= 3 feedback requests, captured ${summary.feedbacks.length}`);

    console.log(JSON.stringify(summary, null, 2));
    return 0;
  } catch (err) {
    summary.ok = false;
    (summary as any).error = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
    console.log(JSON.stringify(summary, null, 2));
    console.error(`E2E FAILED: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`);
    return 1;
  } finally {
    restoreFetch();
    try {
      await client.shutdown();
    } catch {
      // best effort
    }
  }
}

process.exitCode = await main();
