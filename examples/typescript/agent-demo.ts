/**
 * OpenSmith TypeScript SDK demo — a simulated support-agent workflow.
 *
 * What this demonstrates
 * ----------------------
 * - A realistic two-turn support conversation sharing one `threadId`.
 * - Nested runs: agent -> retriever / tool / llm, with automatic parent linking.
 * - Inputs / outputs / metadata / tags / events / token usage / model + provider.
 * - One handled tool error: the failing tool run is marked `failed` with a captured
 *   exception (type/message/stack), while the parent agent recovers and succeeds.
 * - Feedback submitted for a run (idempotency + bounded wait for worker persistence).
 *
 * IMPORTANT — simulated model, no external AI call
 * ------------------------------------------------
 * The "LLM" here is a deterministic local mock (`MockLLM`). It performs NO
 * network call and needs no vendor API key. Every simulated run is marked with
 * `metadata.simulated = true`, model `mock-llm-v1`, provider `mock`. Token counts
 * are simulated values, not measured usage. OpenSmith only receives the run data
 * reported by this script.
 *
 * Swapping in a real model
 * ------------------------
 * Replace `MockLLM.complete` with a call to your model provider (or the DeepSeek
 * Harness engine used by OpenSmith), pass the real model/provider to `setModel`,
 * pass the provider's reported usage to `setTokenUsage`, and drop the `simulated`
 * / `mock` labels. The tracing structure stays the same. No vendor SDK is a
 * dependency of this example.
 *
 * Run (from the repository root)
 * ------------------------------
 *   cd sdks/typescript && npm install && npm run build && cd ../..
 *   cd examples/typescript && npm install && npm run demo
 *
 * Simulated latency
 * -----------------
 * To make run durations and the Dashboard latency histogram meaningful, each
 * simulated step sleeps briefly (retriever ~30 ms, tool ~40 ms, mock LLM
 * ~100-180 ms by default). These are explicitly simulated delays, not network or
 * model time; they are recorded as `metadata.simulated_latency_ms` and
 * `metadata.simulated = true`. Set OPENSMITH_DEMO_DELAY_MS (milliseconds,
 * default 80, 0 disables the sleeps) to speed up or slow down the demo.
 *
 * Environment:
 *   OPENSMITH_BASE_URL   web origin (or an .../api/v1 URL)
 *   OPENSMITH_API_KEY    project-scoped API key (osm_live_...)
 *   OPENSMITH_THREAD_ID  optional fixed thread id (default: generated per run)
 *   OPENSMITH_DEMO_DELAY_MS  base simulated delay in ms (default 80; 0 = no sleeps)
 */

import { randomUUID } from "node:crypto";
import process from "node:process";

import {
  OpenSmith,
  OpenSmithAPIError,
  type Run,
  type Trace,
} from "opensmith-sdk";

const MODEL = "mock-llm-v1";
const PROVIDER = "mock";
const SIMULATED_METADATA = {
  simulated: true,
  note: "Deterministic local mock; no external model call occurred. Token usage is simulated.",
} as const;

const ORDER = {
  order_id: "A-1001",
  status: "shipped",
  carrier: "Demo Express",
  eta: "2 business days",
  item: "Blue widget",
  price_usd: 24.0,
};

const RETURN_POLICY =
  "Unopened items can be returned within 30 days of delivery. " +
  "Opened items are eligible for exchange within 14 days.";

/**
 * Base simulated delay in ms (default 80). Used ONLY to make demo durations
 * realistic; it is a local sleep, not network or model latency.
 */
function demoDelayMs(): number {
  const raw = process.env.OPENSMITH_DEMO_DELAY_MS;
  let value = 80;
  if (raw !== undefined && raw.trim() !== "") {
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) value = Math.trunc(parsed);
  }
  return Math.max(0, Math.min(value, 2000));
}
const DEMO_DELAY_MS = demoDelayMs();

/** Sleep for a clearly-simulated delay; returns the number of ms slept. */
async function simulatedSleep(factor: number, extraMs = 0): Promise<number> {
  const ms = Math.round(DEMO_DELAY_MS * factor) + Math.max(0, extraMs);
  if (ms > 0) await sleep(ms);
  return ms;
}

function latencyMetadata(ms: number): Record<string, unknown> {
  return {
    simulated: true,
    simulated_latency_ms: ms,
    latency_note: "Explicit simulated sleep for demo realism; no external call or network latency.",
  };
}

class ToolExecutionError extends Error {
  code: string;
  constructor(message: string, code = "E_TOOL_UNAVAILABLE") {
    super(message);
    this.name = "ToolExecutionError";
    this.code = code;
  }
}

interface LlmResult {
  text: string;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
}

/** Deterministic offline stand-in for a chat model. Makes NO network calls. */
class MockLLM {
  complete(prompt: string, draft: string): LlmResult {
    const text = draft.trim();
    return {
      text,
      inputTokens: 96 + Math.floor(prompt.length / 4),
      outputTokens: 24 + Math.floor(text.length / 4),
      cachedTokens: 32,
    };
  }
}

/** Simulated order-system lookup (local object, no network). */
function lookupOrder(orderId: string): Record<string, unknown> {
  if (orderId !== ORDER.order_id) {
    throw new ToolExecutionError(`order ${orderId} was not found in the mock order store`, "E_ORDER_NOT_FOUND");
  }
  return { ...ORDER };
}

/** Simulated ticketing-system lookup that always fails (to show handled errors). */
function lookupTicketHistory(customerId: string): never {
  throw new ToolExecutionError(
    `ticket history service unavailable for customer ${customerId} (simulated outage)`,
  );
}

/** Simulated retriever over a tiny in-memory knowledge base (no network). */
function searchPolicy(query: string): Array<Record<string, string>> {
  const words = new Set(query.toLowerCase().split(/\s+/));
  if (["return", "refund", "exchange", "policy"].some((word) => words.has(word))) {
    return [{ id: "policy-returns", title: "Return policy", text: RETURN_POLICY }];
  }
  return [];
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Run a clearly-marked *simulated* LLM call as an `llm` run. */
async function mockLlmCall(trace: Trace, prompt: string, draft: string): Promise<LlmResult> {
  let result!: LlmResult;
  await trace.run(
    {
      name: "llm.draft_reply",
      runType: "llm",
      model: MODEL,
      provider: PROVIDER,
      metadata: { ...SIMULATED_METADATA },
      inputs: { prompt, temperature: 0.0 },
      tags: ["simulated", "llm"],
    },
    async (llmRun: Run) => {
      llmRun.addEvent("llm.request", { model: MODEL, provider: PROVIDER, simulated: true });
      // Clearly-simulated "generation" latency (~100-180 ms at the default base delay).
      const latencyMs = await simulatedSleep(1.5, (prompt.length % 4) * 8);
      result = new MockLLM().complete(prompt, draft);
      llmRun.addEvent("llm.response", {
        finish_reason: "stop",
        simulated: true,
        output_chars: result.text.length,
        simulated_latency_ms: latencyMs,
      });
      llmRun.setOutputs({ text: result.text });
      // Simulated token usage (not measured by any provider).
      llmRun.setTokenUsage({
        inputTokens: result.inputTokens,
        outputTokens: result.outputTokens,
        totalTokens: result.inputTokens + result.outputTokens,
        cachedTokens: result.cachedTokens,
      });
      llmRun.setMetadata(latencyMetadata(latencyMs));
    },
  );
  return result;
}

/**
 * Submit feedback, tolerating the Worker's eventual persistence of the run.
 * `client.feedback()` flushes pending events and retries 404 `run_not_found` a
 * few times; this helper adds a bounded outer wait. The same idempotency key is
 * reused, so retries can never create duplicate feedback rows.
 */
async function submitFeedback(
  client: OpenSmith,
  runId: string,
  options: { key?: string; score?: number | null; comment?: string | null } = {},
): Promise<{ feedback?: { id?: string }; deduplicated?: boolean } | null> {
  const idempotencyKey = randomUUID();
  const deadline = Date.now() + 20_000;
  let delay = 250;
  for (;;) {
    try {
      return await client.feedback(runId, {
        key: options.key ?? "quality",
        score: options.score ?? null,
        comment: options.comment ?? null,
        createdByLabel: "examples/typescript/agent-demo.ts",
        metadata: { simulated: true, demo: "support-agent" },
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

interface TurnSummary {
  turn: number;
  question: string;
  traceId: string;
  runId: string;
  answer: string;
  handledError?: { type: string; message: string; code?: string };
}

async function runTurnOne(client: OpenSmith, threadId: string): Promise<TurnSummary> {
  const question = "Where is my order A-1001, and can I return the blue widget?";
  const summary: Partial<TurnSummary> = { turn: 1, question };
  await client.trace({ name: "support-turn-1", threadId }, async (trace) => {
    summary.traceId = trace.traceId;
    await trace.run(
      {
        name: "support-agent",
        runType: "agent",
        inputs: { question, customer_id: "cust-42" },
        metadata: { simulated: true, demo: "support-agent", turn: 1 },
        tags: ["demo", "support", "simulated"],
      },
      async (agent) => {
        summary.runId = agent.id;
        agent.addEvent("agent.started", { turn: 1 });

        // 1) Retrieve the return policy (retriever).
        await trace.run(
          {
            name: "retrieve.return_policy",
            runType: "retriever",
            inputs: { query: "return policy", top_k: 3 },
            metadata: { simulated: true, source: "in-memory mock knowledge base" },
            tags: ["simulated", "retriever"],
          },
          async (retriever) => {
            const latencyMs = await simulatedSleep(0.375); // ~30 ms at the default base delay
            const docs = searchPolicy("return policy");
            retriever.setOutputs({ documents: docs, count: docs.length });
            retriever.addEvent("retriever.hits", {
              count: docs.length,
              doc_ids: docs.map((d) => d.id),
              simulated_latency_ms: latencyMs,
            });
            retriever.setMetadata(latencyMetadata(latencyMs));
          },
        );

        // 2) Look up the order (tool) — succeeds.
        let order: Record<string, unknown> = {};
        await trace.run(
          {
            name: "lookup_order",
            runType: "tool",
            inputs: { order_id: "A-1001" },
            metadata: { simulated: true, system: "mock-order-store" },
            tags: ["simulated", "tool"],
          },
          async (orderTool) => {
            const latencyMs = await simulatedSleep(0.5); // ~40 ms at the default base delay
            order = lookupOrder("A-1001");
            orderTool.setOutputs(order);
            orderTool.setMetadata(latencyMetadata(latencyMs));
          },
        );

        // 3) Try the ticket-history tool; it fails with a simulated outage. The
        //    exception is captured on the tool run (status=failed, error with
        //    type/message/stack); the agent handles it and keeps going.
        let handledError: { type: string; message: string; code?: string } | undefined;
        try {
          await trace.run(
            {
              name: "lookup_ticket_history",
              runType: "tool",
              inputs: { customer_id: "cust-42" },
              metadata: { simulated: true, system: "mock-ticketing" },
              tags: ["simulated", "tool", "fault-injection"],
            },
            async (historyTool) => {
              historyTool.setMetadata(latencyMetadata(await simulatedSleep(0.5))); // ~40 ms, then fail
              lookupTicketHistory("cust-42");
            },
          );
        } catch (err) {
          handledError = {
            type: err instanceof Error ? err.name : "Error",
            message: err instanceof Error ? err.message : String(err),
            code: err instanceof ToolExecutionError ? err.code : undefined,
          };
          agent.addEvent("tool.fallback", { tool: "lookup_ticket_history", ...handledError });
          agent.addMetadata("degraded", true);
        }
        summary.handledError = handledError;

        // 4) Simulated LLM call producing the answer.
        const prompt =
          `Customer question: ${question}\n` +
          `Order: ${JSON.stringify(order)}\nPolicy: ${RETURN_POLICY}\n` +
          "Answer concisely and cite the order + policy.";
        const draft =
          "Your order A-1001 (Blue widget) has shipped and should arrive in about 2 business days. " +
          "Unopened items can be returned within 30 days of delivery; opened items can be exchanged within 14 days.";
        const llm = await mockLlmCall(trace, prompt, draft);

        agent.setOutputs({
          answer: llm.text,
          order: { order_id: order.order_id, status: order.status, eta: order.eta },
          policy_doc_ids: ["policy-returns"],
          degraded: true,
          simulated: true,
        });
        agent.addMetadata("model", MODEL);
        agent.addMetadata("provider", PROVIDER);
        agent.addEvent("agent.completed", { answered: true, degraded: true, simulated: true });
        summary.answer = llm.text;
      },
    );
  });
  return summary as TurnSummary;
}

async function runTurnTwo(client: OpenSmith, threadId: string): Promise<TurnSummary> {
  const question = "Great — how long do I have to return it?";
  const summary: Partial<TurnSummary> = { turn: 2, question };
  await client.trace({ name: "support-turn-2", threadId }, async (trace) => {
    summary.traceId = trace.traceId;
    await trace.run(
      {
        name: "support-agent",
        runType: "agent",
        inputs: { question, customer_id: "cust-42" },
        metadata: { simulated: true, demo: "support-agent", turn: 2 },
        tags: ["demo", "support", "simulated"],
      },
      async (agent) => {
        summary.runId = agent.id;
        agent.addEvent("agent.started", { turn: 2 });
        await trace.run(
          {
            name: "retrieve.return_policy",
            runType: "retriever",
            inputs: { query: "how long do I have to return it" },
            metadata: { simulated: true, source: "in-memory mock knowledge base" },
            tags: ["simulated", "retriever"],
          },
          async (retriever) => {
            const latencyMs = await simulatedSleep(0.375); // ~30 ms at the default base delay
            const docs = searchPolicy("return policy");
            retriever.setOutputs({ documents: docs, count: docs.length });
            retriever.setMetadata(latencyMetadata(latencyMs));
          },
        );
        const prompt = `Customer question: ${question}\nPolicy: ${RETURN_POLICY}\nAnswer concisely.`;
        const draft =
          "You have 30 days from delivery to return unopened items; opened items can be exchanged within 14 days.";
        const llm = await mockLlmCall(trace, prompt, draft);
        agent.setOutputs({ answer: llm.text, policy_doc_ids: ["policy-returns"], simulated: true });
        agent.addMetadata("model", MODEL);
        agent.addMetadata("provider", PROVIDER);
        agent.addEvent("agent.completed", { answered: true, simulated: true });
        summary.answer = llm.text;
      },
    );
  });
  return summary as TurnSummary;
}

async function main(): Promise<number> {
  const baseUrl = process.env.OPENSMITH_BASE_URL;
  const apiKey = process.env.OPENSMITH_API_KEY;
  if (!baseUrl || !apiKey) {
    console.error(
      "Missing OPENSMITH_BASE_URL and/or OPENSMITH_API_KEY.\n" +
        "Example (PowerShell):\n" +
        "  $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'; $env:OPENSMITH_API_KEY='osm_live_...'\n" +
        "  npm run demo",
    );
    return 2;
  }

  const threadId = process.env.OPENSMITH_THREAD_ID || `demo-support-thread-${randomUUID().replace(/-/g, "").slice(0, 12)}`;
  console.log("OpenSmith TypeScript SDK — simulated support-agent demo");
  console.log(`  baseUrl : ${baseUrl}`);
  console.log(`  threadId: ${threadId}`);
  console.log(`  model   : ${MODEL} (provider=${PROVIDER}) — SIMULATED; no external model call occurred`);
  console.log(`  latency : simulated local sleeps, base ${DEMO_DELAY_MS} ms (OPENSMITH_DEMO_DELAY_MS; 0 disables)`);
  console.log("");

  const client = new OpenSmith({ baseUrl, apiKey, flushIntervalMs: 1000 });
  try {
    const turn1 = await runTurnOne(client, threadId);
    await client.flush();
    const fb1 = await submitFeedback(client, turn1.runId, {
      key: "quality",
      score: 1,
      comment: "Simulated demo: helpful, grounded answer.",
    });
    const turn2 = await runTurnTwo(client, threadId);
    await client.flush();
    const fb2 = await submitFeedback(client, turn2.runId, {
      key: "quality",
      score: 1,
      comment: "Simulated demo: follow-up answered clearly.",
    });
    await client.shutdown();

    console.log(`Turn 1 — ${turn1.question}`);
    console.log(`  answer : ${turn1.answer}`);
    console.log(`  trace  : ${turn1.traceId}`);
    console.log(`  run    : ${turn1.runId}`);
    console.log(`  handled tool error: ${JSON.stringify(turn1.handledError)}`);
    console.log(`  feedback: ${fb1?.feedback?.id} deduplicated=${fb1?.deduplicated}`);
    console.log("");
    console.log(`Turn 2 — ${turn2.question}`);
    console.log(`  answer : ${turn2.answer}`);
    console.log(`  trace  : ${turn2.traceId}`);
    console.log(`  run    : ${turn2.runId}`);
    console.log(`  feedback: ${fb2?.feedback?.id} deduplicated=${fb2?.deduplicated}`);
    console.log("");
    console.log("SDK metrics:", JSON.stringify(client.metrics));
    console.log(`Thread id (both turns): ${threadId}`);
    console.log("");
    console.log("NOTE: The LLM and all tools in this demo are simulated locally; no external model call occurred.");
    console.log("      Run durations include explicitly simulated sleeps (metadata.simulated_latency_ms),");
    console.log("      not network or model time. Trace/run data was reported to OpenSmith over HTTP");
    console.log("      with data_format_version='1'.");
    return 0;
  } catch (err) {
    // Concise error; the SDK never includes the API key in errors.
    console.error(`Demo failed: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`);
    return 1;
  } finally {
    try {
      await client.shutdown();
    } catch {
      // best effort
    }
  }
}

const code = await main();
process.exitCode = code;
