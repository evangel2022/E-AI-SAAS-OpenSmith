/**
 * Test-only fixtures shaped exactly like real OpenSmith API payloads.
 * Nothing here is imported by production code (`src/test/**` is excluded from
 * the production bundle by Vite's entry graph).
 */
import type {
  ApiKey,
  DashboardData,
  Feedback,
  Membership,
  OrganizationMember,
  Project,
  Run,
  ThreadSummary,
  TraceSummary,
  User,
} from '@/lib/types';

export const TEST_CSRF_TOKEN = 'test-csrf-token';
export const TEST_EMAIL = 'ada@acme.test';
export const TEST_PASSWORD = 'correct-horse-battery';
export const ORG_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
export const USER_ID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
export const PROJECT_IDS = {
  support: '11111111-1111-4111-8111-111111111111',
  evals: '22222222-2222-4222-8222-222222222222',
  research: '33333333-3333-4333-8333-333333333333',
} as const;
export const TRACE_IDS = {
  support: '11111111111111111111111111111111',
  refund: '22222222222222222222222222222222',
  eval: '33333333333333333333333333333333',
  report: '44444444444444444444444444444444',
} as const;
export const THREAD_ID = 'thread-support-001';
export const RUN_IDS = {
  root: 'run-t1-root',
  plan: 'run-t1-plan',
  tool: 'run-t1-tool',
  draft: 'run-t1-draft',
  refundRoot: 'run-t2-root',
  refundChild: 'run-t2-child',
  refundOrphan: 'run-t2-orphan',
} as const;

const COST_PRICING = {
  input_price_per_million: 0.15,
  output_price_per_million: 0.6,
  cached_input_price_per_million: 0.075,
};

const BASE_COST = {
  currency: 'USD',
  price_version: 'opensmith-reference-2025-05-v1',
  price_source: 'OpenSmith bundled reference rates — not a vendor bill',
  source_url: 'https://openai.com/api/pricing/',
  estimated_at: '2026-12-23T10:00:02.100Z',
  basis: 'reported tokens × bundled reference unit prices; estimate only',
};

function estimated(cost: number, billable?: Record<string, number>) {
  return {
    ...BASE_COST,
    status: 'estimated' as const,
    estimated_cost: cost,
    reason: null,
    pricing: COST_PRICING,
    billable: billable ?? { uncached_input_tokens: 700, cached_input_tokens: 100, output_tokens: 120 },
  };
}

export function makeUser(): User {
  return {
    id: USER_ID,
    email: TEST_EMAIL,
    name: 'Ada Lovelace',
    is_instance_admin: true,
    created_at: '2026-12-01T09:00:00Z',
    updated_at: '2026-12-20T09:00:00Z',
  };
}

export function makeMemberships(): Membership[] {
  return [
    {
      organization_id: ORG_ID,
      organization_name: 'Acme Labs',
      organization_slug: 'acme-labs',
      role: 'owner',
      user_id: USER_ID,
    },
  ];
}

export function makeMembers(): OrganizationMember[] {
  return [
    { user_id: USER_ID, email: TEST_EMAIL, name: 'Ada Lovelace', role: 'owner', joined_at: '2026-12-01T09:00:00Z' },
    { user_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc', email: 'grace@acme.test', name: 'Grace Hopper', role: 'admin', joined_at: '2026-12-02T10:00:00Z' },
    { user_id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd', email: 'linus@acme.test', name: 'Linus Torvalds', role: 'member', joined_at: '2026-12-03T11:00:00Z' },
  ];
}

export function makeProjects(): Project[] {
  return [
    {
      id: PROJECT_IDS.support,
      workspace_id: 'ws-default-0001',
      name: 'Support Copilot',
      slug: 'support-copilot',
      description: 'Production support agent tracing customer order conversations.',
      status: 'active',
      retention_days: 30,
      created_at: '2026-12-01T09:00:00Z',
      updated_at: '2026-12-20T09:00:00Z',
    },
    {
      id: PROJECT_IDS.evals,
      workspace_id: 'ws-default-0001',
      name: 'Eval Lab',
      slug: 'eval-lab',
      description: 'Offline evaluation harness for prompt and model comparisons.',
      status: 'active',
      retention_days: null,
      created_at: '2026-12-02T09:00:00Z',
      updated_at: '2026-12-02T09:00:00Z',
    },
    {
      id: PROJECT_IDS.research,
      workspace_id: 'ws-default-0001',
      name: 'Research Sandbox',
      slug: 'research-sandbox',
      description: '',
      status: 'archived',
      retention_days: 90,
      created_at: '2026-11-15T09:00:00Z',
      updated_at: '2026-12-10T09:00:00Z',
    },
  ];
}

export function makeTraces(): TraceSummary[] {
  const traces: TraceSummary[] = [];

  traces.push({
    trace_id: TRACE_IDS.support,
    id: TRACE_IDS.support,
    project_id: PROJECT_IDS.support,
    name: 'support-agent.run',
    status: 'succeeded',
    root_run_id: RUN_IDS.root,
    thread_id: THREAD_ID,
    start_time: '2026-12-23T10:00:00.000Z',
    end_time: '2026-12-23T10:00:04.200Z',
    duration_ms: 4200,
    tags: ['prod', 'support'],
    metadata: { root_run_name: 'support-agent.run', models: ['gpt-4o-mini'], sources: ['sdk'], run_types: ['agent', 'llm', 'tool'] },
    run_count: 4,
    models: ['gpt-4o-mini'],
    run_types: ['agent', 'llm', 'tool'],
    token_usage: { input_tokens: 1200, output_tokens: 300, total_tokens: 1500, cached_tokens: 200, reasoning_tokens: 0 },
    cost_estimate: estimated(0.00042),
    created_at: '2026-12-23T10:00:04.200Z',
    updated_at: '2026-12-23T10:00:04.200Z',
  });

  traces.push({
    trace_id: TRACE_IDS.refund,
    id: TRACE_IDS.refund,
    project_id: PROJECT_IDS.support,
    name: 'refund-check',
    status: 'failed',
    root_run_id: RUN_IDS.refundRoot,
    thread_id: THREAD_ID,
    start_time: '2026-12-23T10:05:00.000Z',
    end_time: '2026-12-23T10:05:02.000Z',
    duration_ms: 2000,
    tags: ['prod', 'refund'],
    metadata: { root_run_name: 'refund-check', models: ['gpt-4o-mini'], sources: ['sdk'], run_types: ['agent', 'llm', 'tool'] },
    run_count: 3,
    models: ['gpt-4o-mini'],
    run_types: ['agent', 'llm', 'tool'],
    token_usage: { input_tokens: 450, output_tokens: 150, total_tokens: 600, cached_tokens: 0, reasoning_tokens: 0 },
    cost_estimate: {
      ...BASE_COST,
      status: 'estimated',
      estimated_cost: 0.00006,
      reason: null,
      pricing: COST_PRICING,
      billable: { uncached_input_tokens: 450, cached_input_tokens: 0, output_tokens: 150 },
    },
    created_at: '2026-12-23T10:05:02.000Z',
    updated_at: '2026-12-23T10:05:02.000Z',
  });

  traces.push({
    trace_id: TRACE_IDS.eval,
    id: TRACE_IDS.eval,
    project_id: PROJECT_IDS.evals,
    name: 'nightly.eval',
    status: 'succeeded',
    root_run_id: 'run-t3-root',
    thread_id: null,
    start_time: '2026-12-22T09:00:00.000Z',
    end_time: '2026-12-22T09:00:01.200Z',
    duration_ms: 1200,
    tags: ['eval'],
    metadata: { root_run_name: 'nightly.eval', models: ['claude-3-5-sonnet'], sources: ['sdk'], run_types: ['llm'] },
    run_count: 1,
    models: ['claude-3-5-sonnet'],
    run_types: ['llm'],
    token_usage: { input_tokens: 400, output_tokens: 100, total_tokens: 500, cached_tokens: 0, reasoning_tokens: 0 },
    cost_estimate: { status: 'unpriced', estimated_cost: null, reason: 'No bundled reference price for model claude-3-5-sonnet', currency: 'USD' },
    created_at: '2026-12-22T09:00:01.200Z',
    updated_at: '2026-12-22T09:00:01.200Z',
  });

  traces.push({
    trace_id: TRACE_IDS.report,
    id: TRACE_IDS.report,
    project_id: PROJECT_IDS.evals,
    name: 'nightly.eval.report',
    status: 'succeeded',
    root_run_id: 'run-t4-root',
    thread_id: null,
    start_time: '2026-12-21T08:00:00.000Z',
    end_time: '2026-12-21T08:00:00.800Z',
    duration_ms: 800,
    tags: ['eval', 'report'],
    metadata: { root_run_name: 'nightly.eval.report', models: ['gpt-4o-mini'], sources: ['sdk'], run_types: ['llm'] },
    run_count: 1,
    models: ['gpt-4o-mini'],
    run_types: ['llm'],
    token_usage: { input_tokens: 80, output_tokens: 20, total_tokens: 100, cached_tokens: 0, reasoning_tokens: 0 },
    cost_estimate: estimated(0.00001, { uncached_input_tokens: 80, cached_input_tokens: 0, output_tokens: 20 }),
    created_at: '2026-12-21T08:00:00.800Z',
    updated_at: '2026-12-21T08:00:00.800Z',
  });

  // 26 generated traces keep the explorer pagination realistic (30 total → 2 pages of 25).
  for (let i = 1; i <= 26; i += 1) {
    const n = String(i).padStart(2, '0');
    const id = `aaaaaaaaaaaaaaaaaaaaaaaaaaaa${String(i).padStart(4, '0')}`;
    const start = new Date(Date.parse('2026-12-18T06:00:00.000Z') + i * 60_000).toISOString();
    const end = new Date(Date.parse(start) + 600 + i * 5).toISOString();
    traces.push({
      trace_id: id,
      id,
      project_id: PROJECT_IDS.support,
      name: `eval.run.${n}`,
      status: 'succeeded',
      root_run_id: `run-eval-${n}`,
      thread_id: null,
      start_time: start,
      end_time: end,
      duration_ms: 600 + i * 5,
      tags: ['batch'],
      metadata: { root_run_name: `eval.run.${n}`, models: ['gpt-4o-mini'], sources: ['sdk'], run_types: ['llm'] },
      run_count: 1,
      models: ['gpt-4o-mini'],
      run_types: ['llm'],
      token_usage: { input_tokens: 80, output_tokens: 20, total_tokens: 100, cached_tokens: 0, reasoning_tokens: 0 },
      cost_estimate: estimated(0.00001, { uncached_input_tokens: 80, cached_input_tokens: 0, output_tokens: 20 }),
      created_at: end,
      updated_at: end,
    });
  }

  return traces;
}

export function makeRuns(): Run[] {
  const runs: Run[] = [
    {
      id: RUN_IDS.root,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.support,
      parent_run_id: null,
      thread_id: THREAD_ID,
      name: 'support-agent.run',
      run_type: 'agent',
      status: 'succeeded',
      start_time: '2026-12-23T10:00:00.000Z',
      end_time: '2026-12-23T10:00:04.200Z',
      duration_ms: 4200,
      inputs: {
        question: 'Where is my order #4821?',
        customer_id: 'C-1042',
        messages: [{ role: 'user', content: 'Where is my order #4821?' }],
      },
      outputs: { answer: 'Your order #4821 is out for delivery and should arrive today.', confidence: 0.94 },
      error: null,
      metadata: { env: 'prod', channel: 'chat', model_config: { temperature: 0.2 } },
      tags: ['prod'],
      events: [
        { event_id: 'evt-t1-1', name: 'agent.start', time: '2026-12-23T10:00:00.000Z', attributes: { step: 1 } },
        { event_id: 'evt-t1-2', name: 'tool.call', time: '2026-12-23T10:00:02.200Z', attributes: { tool: 'lookup_order', order_id: '4821' } },
        { event_id: 'evt-t1-3', name: 'agent.finish', time: '2026-12-23T10:00:04.150Z', attributes: { steps: 3 } },
      ],
      model: null,
      provider: null,
      token_usage: null,
      cost_estimate: { status: 'unpriced', estimated_cost: null, reason: 'No token usage reported for this run', currency: 'USD' },
      source: 'sdk',
      created_at: '2026-12-23T10:00:00.000Z',
      updated_at: '2026-12-23T10:00:04.200Z',
    },
    {
      id: RUN_IDS.plan,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.support,
      parent_run_id: RUN_IDS.root,
      thread_id: THREAD_ID,
      name: 'plan_response',
      run_type: 'llm',
      status: 'succeeded',
      start_time: '2026-12-23T10:00:00.400Z',
      end_time: '2026-12-23T10:00:02.100Z',
      duration_ms: 1700,
      inputs: {
        messages: [
          { role: 'system', content: 'You are a helpful support agent.' },
          { role: 'user', content: 'Where is my order #4821?' },
        ],
        tools: ['lookup_order'],
      },
      outputs: { content: 'I should look up order 4821 before answering.', tool_calls: [{ name: 'lookup_order', arguments: { order_id: '4821' } }] },
      error: null,
      metadata: { temperature: 0.2, request_id: 'req_abc123' },
      tags: ['prod'],
      events: [{ event_id: 'evt-t1-4', name: 'stream.first_token', time: '2026-12-23T10:00:00.900Z', attributes: { latency_ms: 500 } }],
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 800, output_tokens: 120, total_tokens: 920, cached_tokens: 100, reasoning_tokens: 0 },
      cost_estimate: estimated(0.00018),
      source: 'sdk',
      created_at: '2026-12-23T10:00:00.400Z',
      updated_at: '2026-12-23T10:00:02.100Z',
    },
    {
      id: RUN_IDS.tool,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.support,
      parent_run_id: RUN_IDS.root,
      thread_id: THREAD_ID,
      name: 'lookup_order',
      run_type: 'tool',
      status: 'succeeded',
      start_time: '2026-12-23T10:00:02.200Z',
      end_time: '2026-12-23T10:00:02.700Z',
      duration_ms: 500,
      inputs: { order_id: '4821' },
      outputs: { status: 'out_for_delivery', eta_minutes: 180, carrier: 'AcmePost' },
      error: null,
      metadata: { tool: 'lookup_order', attempt: 1 },
      tags: ['prod'],
      events: [{ event_id: 'evt-t1-5', name: 'tool.end', time: '2026-12-23T10:00:02.700Z', attributes: { status: 200 } }],
      model: null,
      provider: null,
      token_usage: null,
      cost_estimate: { status: 'not_applicable', estimated_cost: null, reason: 'No model usage for this tool run' },
      source: 'sdk',
      created_at: '2026-12-23T10:00:02.200Z',
      updated_at: '2026-12-23T10:00:02.700Z',
    },
    {
      id: RUN_IDS.draft,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.support,
      parent_run_id: RUN_IDS.root,
      thread_id: THREAD_ID,
      name: 'draft_reply',
      run_type: 'llm',
      status: 'succeeded',
      start_time: '2026-12-23T10:00:02.800Z',
      end_time: '2026-12-23T10:00:04.100Z',
      duration_ms: 1300,
      inputs: {
        messages: [
          { role: 'system', content: 'Write a concise answer.' },
          { role: 'user', content: 'Order status: out_for_delivery, ETA 180 min' },
        ],
        max_tokens: 200,
      },
      outputs: { content: 'Your order #4821 is out for delivery and should arrive within 3 hours.' },
      error: null,
      metadata: { temperature: 0.3, finish_reason: 'stop' },
      tags: ['prod'],
      events: [],
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 400, output_tokens: 180, total_tokens: 580, cached_tokens: 100, reasoning_tokens: 0 },
      cost_estimate: estimated(0.00024),
      source: 'sdk',
      created_at: '2026-12-23T10:00:02.800Z',
      updated_at: '2026-12-23T10:00:04.100Z',
    },
    {
      id: RUN_IDS.refundRoot,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.refund,
      parent_run_id: null,
      thread_id: THREAD_ID,
      name: 'refund-check',
      run_type: 'agent',
      status: 'failed',
      start_time: '2026-12-23T10:05:00.000Z',
      end_time: '2026-12-23T10:05:02.000Z',
      duration_ms: 2000,
      inputs: { order_id: '4821', reason: 'damaged item' },
      outputs: null,
      error: {
        message: 'Upstream provider timed out after 2 retries',
        type: 'ProviderTimeoutError',
        code: 'ETIMEDOUT',
        stack: 'Error: Upstream provider timed out after 2 retries\n    at OpenAIProvider.complete (provider.ts:118:13)\n    at AgentRunner.run (runner.ts:67:22)',
      },
      metadata: { env: 'prod', retry_count: 2 },
      tags: ['prod'],
      events: [
        { event_id: 'evt-t2-1', name: 'agent.start', time: '2026-12-23T10:05:00.000Z', attributes: { step: 1 } },
        { event_id: 'evt-t2-2', name: 'provider.timeout', time: '2026-12-23T10:05:02.000Z', attributes: { attempt: 2, timeout_ms: 1000 } },
      ],
      model: null,
      provider: null,
      token_usage: null,
      cost_estimate: { status: 'unpriced', estimated_cost: null, reason: 'No model usage reported for this run', currency: 'USD' },
      source: 'sdk',
      created_at: '2026-12-23T10:05:00.000Z',
      updated_at: '2026-12-23T10:05:02.000Z',
    },
    {
      id: RUN_IDS.refundChild,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.refund,
      parent_run_id: RUN_IDS.refundRoot,
      thread_id: THREAD_ID,
      name: 'fallback_completion',
      run_type: 'llm',
      status: 'succeeded',
      start_time: '2026-12-23T10:05:01.000Z',
      end_time: '2026-12-23T10:05:01.900Z',
      duration_ms: 900,
      inputs: { messages: [{ role: 'user', content: 'Draft a refund reply' }] },
      outputs: { content: 'We are sorry about the damaged item and will arrange a replacement.' },
      error: null,
      metadata: { temperature: 0.2 },
      tags: [],
      events: [{ event_id: 'evt-t2-3', name: 'stream.first_token', time: '2026-12-23T10:05:01.300Z', attributes: { latency_ms: 300 } }],
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 450, output_tokens: 150, total_tokens: 600, cached_tokens: 0, reasoning_tokens: 0 },
      cost_estimate: {
        ...BASE_COST,
        status: 'estimated',
        estimated_cost: 0.00006,
        reason: null,
        pricing: COST_PRICING,
        billable: { uncached_input_tokens: 450, cached_input_tokens: 0, output_tokens: 150 },
      },
      source: 'sdk',
      created_at: '2026-12-23T10:05:01.000Z',
      updated_at: '2026-12-23T10:05:01.900Z',
    },
    {
      id: RUN_IDS.refundOrphan,
      project_id: PROJECT_IDS.support,
      trace_id: TRACE_IDS.refund,
      parent_run_id: 'run-missing-parent-0001',
      thread_id: THREAD_ID,
      name: 'retry_worker',
      run_type: 'tool',
      status: 'succeeded',
      start_time: '2026-12-23T10:05:00.500Z',
      end_time: '2026-12-23T10:05:00.800Z',
      duration_ms: 300,
      inputs: { job: 'refund-4821' },
      outputs: { scheduled: true },
      error: null,
      metadata: { retry: true },
      tags: ['retry'],
      events: [],
      model: null,
      provider: null,
      token_usage: null,
      cost_estimate: { status: 'not_applicable', estimated_cost: null, reason: 'No model usage for this tool run' },
      source: 'otlp',
      created_at: '2026-12-23T10:05:00.500Z',
      updated_at: '2026-12-23T10:05:00.800Z',
    },
    {
      id: 'run-t3-root',
      project_id: PROJECT_IDS.evals,
      trace_id: TRACE_IDS.eval,
      parent_run_id: null,
      thread_id: null,
      name: 'nightly.eval',
      run_type: 'llm',
      status: 'succeeded',
      start_time: '2026-12-22T09:00:00.000Z',
      end_time: '2026-12-22T09:00:01.200Z',
      duration_ms: 1200,
      inputs: { prompt: 'Summarize the release notes.' },
      outputs: { text: 'Release 0.1.0 adds trace explorer and feedback.' },
      error: null,
      metadata: { suite: 'nightly' },
      tags: ['eval'],
      events: [],
      model: 'claude-3-5-sonnet',
      provider: 'anthropic',
      token_usage: { input_tokens: 400, output_tokens: 100, total_tokens: 500, cached_tokens: 0, reasoning_tokens: 0 },
      cost_estimate: { status: 'unpriced', estimated_cost: null, reason: 'No bundled reference price for model claude-3-5-sonnet', currency: 'USD' },
      source: 'sdk',
      created_at: '2026-12-22T09:00:00.000Z',
      updated_at: '2026-12-22T09:00:01.200Z',
    },
    {
      id: 'run-t4-root',
      project_id: PROJECT_IDS.evals,
      trace_id: TRACE_IDS.report,
      parent_run_id: null,
      thread_id: null,
      name: 'nightly.eval.report',
      run_type: 'llm',
      status: 'succeeded',
      start_time: '2026-12-21T08:00:00.000Z',
      end_time: '2026-12-21T08:00:00.800Z',
      duration_ms: 800,
      inputs: { prompt: 'Write the weekly report.' },
      outputs: { text: 'All evals passed.' },
      error: null,
      metadata: { suite: 'nightly' },
      tags: ['eval'],
      events: [],
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 80, output_tokens: 20, total_tokens: 100, cached_tokens: 0, reasoning_tokens: 0 },
      cost_estimate: estimated(0.00001, { uncached_input_tokens: 80, cached_input_tokens: 0, output_tokens: 20 }),
      source: 'sdk',
      created_at: '2026-12-21T08:00:00.000Z',
      updated_at: '2026-12-21T08:00:00.800Z',
    },
  ];

  for (let i = 1; i <= 26; i += 1) {
    const n = String(i).padStart(2, '0');
    const traceId = `aaaaaaaaaaaaaaaaaaaaaaaaaaaa${String(i).padStart(4, '0')}`;
    const start = new Date(Date.parse('2026-12-18T06:00:00.000Z') + i * 60_000).toISOString();
    const end = new Date(Date.parse(start) + 600 + i * 5).toISOString();
    runs.push({
      id: `run-eval-${n}`,
      project_id: PROJECT_IDS.support,
      trace_id: traceId,
      parent_run_id: null,
      thread_id: null,
      name: `eval.run.${n}`,
      run_type: 'llm',
      status: 'succeeded',
      start_time: start,
      end_time: end,
      duration_ms: 600 + i * 5,
      inputs: { prompt: `Evaluate sample ${n}` },
      outputs: { text: `Sample ${n} passed.` },
      error: null,
      metadata: { batch: 'nightly-eval' },
      tags: ['batch'],
      events: [],
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 80, output_tokens: 20, total_tokens: 100, cached_tokens: 0, reasoning_tokens: 0 },
      cost_estimate: estimated(0.00001, { uncached_input_tokens: 80, cached_input_tokens: 0, output_tokens: 20 }),
      source: 'sdk',
      created_at: start,
      updated_at: end,
    });
  }

  return runs;
}

export function makeFeedback(): Feedback[] {
  return [
    {
      id: 'fb-1',
      project_id: PROJECT_IDS.support,
      run_id: RUN_IDS.plan,
      trace_id: TRACE_IDS.support,
      key: 'quality',
      score: 1,
      comment: 'Accurate and concise — exactly what the customer needed.',
      source: 'user',
      created_by_user_id: USER_ID,
      created_by_label: 'Ada Lovelace',
      metadata: {},
      created_at: '2026-12-23T10:06:00.000Z',
    },
    {
      id: 'fb-2',
      project_id: PROJECT_IDS.support,
      run_id: RUN_IDS.refundChild,
      trace_id: TRACE_IDS.refund,
      key: 'accuracy',
      score: -1,
      comment: 'Fallback answer missed the delivery ETA.',
      source: 'human',
      created_by_user_id: null,
      created_by_label: 'Grace Hopper',
      metadata: { review: 'qa' },
      created_at: '2026-12-23T10:10:00.000Z',
    },
  ];
}

export function makeThreads(): ThreadSummary[] {
  return [
    {
      id: THREAD_ID,
      project_id: PROJECT_IDS.support,
      title: 'Order status conversation',
      metadata: { channel: 'web', customer_tier: 'gold', locale: 'en-US' },
      trace_count: 2,
      run_count: 7,
      last_activity_at: '2026-12-23T10:05:02.000Z',
      created_at: '2026-12-23T10:00:00.000Z',
      updated_at: '2026-12-23T10:05:02.000Z',
    },
  ];
}

export function makeApiKeys(): ApiKey[] {
  return [
    {
      id: 'key-1',
      project_id: PROJECT_IDS.support,
      name: 'Production agent',
      prefix: 'osm_live_ab12cd34',
      last4: '9f2a',
      scopes: ['ingest'],
      status: 'active',
      rotated_from_id: null,
      created_at: '2026-12-20T09:00:00.000Z',
      last_used_at: '2026-12-23T10:00:05.000Z',
      revoked_at: null,
    },
    {
      id: 'key-2',
      project_id: PROJECT_IDS.support,
      name: 'Legacy batch importer',
      prefix: 'osm_live_77c0ffee',
      last4: '1b2c',
      scopes: ['ingest'],
      status: 'revoked',
      rotated_from_id: null,
      created_at: '2026-12-01T08:00:00.000Z',
      last_used_at: '2026-12-10T08:00:00.000Z',
      revoked_at: '2026-12-15T12:00:00.000Z',
    },
    {
      id: 'key-3',
      project_id: PROJECT_IDS.evals,
      name: 'Eval runner',
      prefix: 'osm_live_eval0001',
      last4: 'beef',
      scopes: ['ingest'],
      status: 'active',
      rotated_from_id: null,
      created_at: '2026-12-21T08:00:00.000Z',
      last_used_at: null,
      revoked_at: null,
    },
  ];
}

export function makeDashboard(): DashboardData {
  return {
    generated_at: '2026-12-23T10:30:00.000Z',
    project_id: null,
    range: { preset: '24h', from: '2026-12-22T10:30:00.000Z', to: '2026-12-23T10:30:00.000Z', bucket: 'hour' },
    metrics: {
      trace_count: 30,
      run_count: 40,
      terminal_run_count: 36,
      success_rate: 0.75,
      error_rate: 0.25,
      running_run_count: 4,
      avg_latency_ms: 1234.5,
      p50_latency_ms: 900,
      p95_latency_ms: 3100,
      input_tokens: 12000,
      output_tokens: 3400,
      total_tokens: 15400,
      cached_tokens: 1200,
      reasoning_tokens: 300,
      estimated_cost_usd: 0.4821,
      priced_run_count: 33,
      unpriced_run_count: 7,
    },
    trends: [
      { bucket_start: '2026-12-23T06:00:00.000Z', trace_count: 4, run_count: 6, terminal_run_count: 6, error_rate: 0, avg_latency_ms: 800, total_tokens: 1800, estimated_cost_usd: 0.042 },
      { bucket_start: '2026-12-23T07:00:00.000Z', trace_count: 5, run_count: 8, terminal_run_count: 8, error_rate: 0.125, avg_latency_ms: 1100, total_tokens: 2600, estimated_cost_usd: 0.088 },
      { bucket_start: '2026-12-23T08:00:00.000Z', trace_count: 6, run_count: 9, terminal_run_count: 9, error_rate: 0.2222, avg_latency_ms: 1400, total_tokens: 3100, estimated_cost_usd: 0.12 },
      { bucket_start: '2026-12-23T09:00:00.000Z', trace_count: 7, run_count: 9, terminal_run_count: 8, error_rate: 0.25, avg_latency_ms: 1600, total_tokens: 3600, estimated_cost_usd: 0.142 },
      { bucket_start: '2026-12-23T10:00:00.000Z', trace_count: 8, run_count: 8, terminal_run_count: 5, error_rate: 0.4, avg_latency_ms: 1500, total_tokens: 4300, estimated_cost_usd: 0.0901 },
    ],
    models: [
      { model: 'gpt-4o-mini', provider: 'openai', run_count: 33, total_tokens: 14000, estimated_cost_usd: 0.4821, unpriced_run_count: 0 },
      { model: 'claude-3-5-sonnet', provider: 'anthropic', run_count: 5, total_tokens: 900, estimated_cost_usd: null, unpriced_run_count: 5 },
      { model: 'unknown-model', provider: null, run_count: 2, total_tokens: 500, estimated_cost_usd: null, unpriced_run_count: 2 },
    ],
    run_types: [
      { run_type: 'llm', run_count: 28 },
      { run_type: 'agent', run_count: 2 },
      { run_type: 'tool', run_count: 6 },
      { run_type: 'chain', run_count: 4 },
    ],
    latency_histogram: [
      { le_ms: 50, count: 2 },
      { le_ms: 100, count: 5 },
      { le_ms: 250, count: 9 },
      { le_ms: 500, count: 14 },
      { le_ms: 1000, count: 22 },
      { le_ms: 2500, count: 31 },
      { le_ms: 5000, count: 35 },
      { le_ms: 10000, count: 36 },
      { le_ms: 30000, count: 36 },
      // Overflow bucket (> 30s) is NON-cumulative: 0 runs exceeded 30s.
      { le_ms: null, count: 0 },
    ],
    recent_runs: [],
    data_quality: {
      rates_basis: 'succeeded and failed / terminal runs in range',
      latency_basis: 'terminal runs in range with start_time/end_time',
      cost_basis: 'sum of estimated_cost for priced runs; unpriced runs excluded and counted',
      notes: [
        'Latency percentiles are computed over terminal runs that have both start and end times.',
        'Cost is an estimate from bundled reference prices, not a vendor bill.',
      ],
    },
  };
}

/** Builds the full dashboard fixture with recent runs drawn from the run fixture. */
export function makeDashboardFixture(): DashboardData {
  const data = makeDashboard();
  data.recent_runs = [
    makeRuns().find((r) => r.id === RUN_IDS.refundRoot)!,
    makeRuns().find((r) => r.id === RUN_IDS.refundChild)!,
    makeRuns().find((r) => r.id === RUN_IDS.draft)!,
    makeRuns().find((r) => r.id === RUN_IDS.root)!,
  ];
  return data;
}
