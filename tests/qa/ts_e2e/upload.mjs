// Independent QA TypeScript SDK real upload (no mocks, no direct DB writes).
// Run by tests/qa/e2e_typescript_sdk.py with env:
//   OPENSMITH_BASE_URL, OPENSMITH_API_KEY, QA_TS_TRACE1, QA_TS_TRACE2, QA_TS_THREAD, QA_TS_TAG
// Prints one JSON line with the IDs generated/used by the SDK.
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const sdkPath = process.env.QA_TS_SDK_ENTRY || path.resolve(process.cwd(), 'sdks', 'typescript', 'dist', 'index.js');
const { OpenSmith } = await import(pathToFileURL(sdkPath).href);

const baseUrl = process.env.OPENSMITH_BASE_URL;
const apiKey = process.env.OPENSMITH_API_KEY;
const trace1 = process.env.QA_TS_TRACE1;
const trace2 = process.env.QA_TS_TRACE2;
const thread = process.env.QA_TS_THREAD;
const tag = process.env.QA_TS_TAG || 'qa-ts';

if (!baseUrl || !apiKey || !trace1 || !trace2 || !thread) {
  console.error('missing env: OPENSMITH_BASE_URL, OPENSMITH_API_KEY, QA_TS_TRACE1, QA_TS_TRACE2, QA_TS_THREAD');
  process.exit(2);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const errors = [];
const client = new OpenSmith({
  baseUrl,
  apiKey,
  flushIntervalMs: 150,
  batchSize: 10,
  maxRetries: 4,
  onError: (e) => errors.push(String(e && e.message ? e.message : e)),
});

const ids = { trace1: {}, trace2: {} };
const feedbackIds = {};

const randomRunId = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('');

// ---- trace 1: nested success, 4 runs, thread, tokens, cost inputs
await client.trace({ name: 'qa.ts.support_agent', traceId: trace1, threadId: thread }, async (trace) => {
  await trace.run(
    {
      name: 'qa.ts.agent',
      runId: randomRunId(),
      runType: 'agent',
      inputs: { question: 'What was Q3 revenue?', password: 'ts-super-secret-password', customer: { email: 'ts-buyer@example.test' } },
      tags: ['qa-e2e', 'typescript-sdk', 'success', tag],
      metadata: { suite: 'qa-typescript-sdk', api_key: 'sk-ts-metadata-secret', attempt: 1 },
    },
    async (root) => {
      ids.trace1.root = root.id;
      root.addEvent('plan.created', { step: 1, note: 'decompose question' });
      await sleep(120);
      await trace.run(
        {
          name: 'qa.ts.llm.plan',
          runId: randomRunId(),
          runType: 'llm',
          model: 'gpt-4o-mini',
          provider: 'openai',
          inputs: { messages: [{ role: 'user', content: 'Plan how to answer' }] },
          tags: ['qa-e2e', 'llm'],
        },
        async (llm) => {
          ids.trace1.llm1 = llm.id;
          await sleep(150);
          llm.setOutputs({ text: 'Search finance docs, then summarize.' });
          llm.setTokenUsage({ inputTokens: 1200, outputTokens: 300, cachedTokens: 200 });
          llm.addEvent('llm.response', { finish_reason: 'stop', latency_ms: 150 });
        },
      );
      await trace.run(
        {
          name: 'qa.ts.tool.search',
          runId: randomRunId(),
          runType: 'tool',
          inputs: { query: 'Q3 revenue', top_k: 3 },
          outputs: { hits: 3, sources: ['10-Q'] },
          metadata: { tool: 'search', authorization: 'Bearer ts-tool-token-secret' },
          tags: ['qa-e2e', 'tool'],
        },
        async (tool) => {
          ids.trace1.tool = tool.id;
          await sleep(80);
          tool.addEvent('tool.result', { hits: 3 });
        },
      );
      await trace.run(
        {
          name: 'qa.ts.llm.synthesize',
          runId: randomRunId(),
          runType: 'llm',
          model: 'gpt-4o',
          provider: 'openai',
          inputs: { prompt: 'Summarize the Q3 revenue findings' },
        },
        async (llm) => {
          ids.trace1.llm2 = llm.id;
          await sleep(100);
          llm.setOutputs({ text: 'Q3 revenue was $12.4M, up 18% YoY.' });
          llm.setTokenUsage({ inputTokens: 900, outputTokens: 200, reasoningTokens: 50 });
        },
      );
      root.setOutputs({ answer: 'Q3 revenue was $12.4M, up 18% YoY.' });
      root.addMetadata({ qa: 'typescript-e2e' });
    },
  );
});

// ---- trace 2: failure in the same thread
await client.trace({ name: 'qa.ts.support_retry', traceId: trace2, threadId: thread }, async (trace) => {
  await trace.run(
    {
      name: 'qa.ts.agent.retry',
      runId: randomRunId(),
      runType: 'agent',
      inputs: { question: 'Please retry the revenue lookup' },
      tags: ['qa-e2e', 'failure', tag],
    },
    async (root) => {
      ids.trace2.root = root.id;
      await trace.run(
        {
          name: 'qa.ts.llm.retry',
          runId: randomRunId(),
          runType: 'llm',
          model: 'gpt-4o-mini',
          provider: 'openai',
          inputs: { prompt: 'Retry query' },
        },
        async (llm) => {
          ids.trace2.llm = llm.id;
          await sleep(80);
          llm.setTokenUsage({ inputTokens: 500, outputTokens: 40 });
        },
      );
      root.addEvent('retry.scheduled', { attempt: 2 });
      root.end('failed', { error: { message: 'Upstream timeout after 30s (TS)', type: 'TimeoutError', code: 'upstream_timeout' } });
    },
  );
});

// feedback through the TS SDK (real POST /feedback, waits for run persistence)
const f1 = await client.feedback(ids.trace1.llm1, {
  key: 'quality',
  score: 1,
  comment: 'TS SDK: grounded and accurate; cites the 10-Q.',
  source: 'programmatic',
  createdByLabel: 'qa-typescript-sdk',
  idempotencyKey: `qa-ts-${tag}-fb1`,
});
const f2 = await client.feedback(ids.trace2.llm, {
  key: 'quality',
  score: -1,
  comment: 'TS SDK: failed with an upstream timeout; no answer returned.',
  source: 'programmatic',
  createdByLabel: 'qa-typescript-sdk',
  idempotencyKey: `qa-ts-${tag}-fb2`,
});
feedbackIds.positive = f1 && f1.feedback && f1.feedback.id;
feedbackIds.negative = f2 && f2.feedback && f2.feedback.id;

await client.flush();
await client.shutdown();

process.stdout.write(JSON.stringify({ ids, feedbackIds, errors, closed: client.closed, droppedEvents: client.droppedEvents }) + '\n');
