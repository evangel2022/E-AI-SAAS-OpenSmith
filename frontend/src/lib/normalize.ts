/**
 * Defensive wire normalizers. Backend responses follow docs/API.md and the
 * canonical shapes agreed with the API team; these helpers tolerate small
 * envelope variations (bare object vs. `{item}`) without inventing data.
 */
import type {
  ApiKey,
  CostEstimate,
  DashboardData,
  Feedback,
  LatencyBucket,
  MeResponse,
  Membership,
  ModelBreakdown,
  OrganizationMember,
  Project,
  Run,
  ThreadSummary,
  ThreadDetailResponse,
  TokenUsage,
  TraceDetailResponse,
  TraceSummary,
  TrendPoint,
  User,
} from './types';

type Loose = Record<string, unknown>;

function record(value: unknown): Loose {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Loose) : {};
}

function str(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : value === null || value === undefined ? fallback : String(value);
}

function nullableStr(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function num(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

function nullableNum(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function strArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((v): v is string => typeof v === 'string');
}

export function unwrap<T = Loose>(raw: unknown, key: string): T {
  const r = record(raw);
  if (r[key] !== undefined && r[key] !== null) return r[key] as T;
  return raw as T;
}

export function normalizeTokenUsage(raw: unknown): TokenUsage {
  const r = record(raw);
  const input = num(r.input_tokens);
  const output = num(r.output_tokens);
  return {
    input_tokens: input,
    output_tokens: output,
    total_tokens: r.total_tokens === undefined || r.total_tokens === null ? input + output : num(r.total_tokens),
    cached_tokens: num(r.cached_tokens),
    reasoning_tokens: num(r.reasoning_tokens),
  };
}

export function normalizeCostEstimate(raw: unknown): CostEstimate {
  const r = record(raw);
  const status = r.status === 'estimated' || r.status === 'unpriced' || r.status === 'not_applicable' ? r.status : 'unpriced';
  return {
    ...r,
    status,
    estimated_cost: nullableNum(r.estimated_cost),
    currency: typeof r.currency === 'string' ? r.currency : 'USD',
    reason: nullableStr(r.reason),
  };
}

export function normalizeRun(raw: unknown): Run {
  const r = record(raw) as Loose;
  return {
    ...r,
    id: str(r.id),
    project_id: str(r.project_id),
    trace_id: str(r.trace_id),
    parent_run_id: nullableStr(r.parent_run_id),
    thread_id: nullableStr(r.thread_id),
    name: str(r.name, 'Unnamed run'),
    run_type: str(r.run_type, 'custom'),
    status: str(r.status, 'pending'),
    start_time: nullableStr(r.start_time),
    end_time: nullableStr(r.end_time),
    duration_ms: nullableNum(r.duration_ms),
    inputs: r.inputs ?? null,
    outputs: r.outputs ?? null,
    error: (r.error as Run['error']) ?? null,
    metadata: (r.metadata as Run['metadata']) ?? {},
    tags: strArray(r.tags),
    events: Array.isArray(r.events) ? (r.events as Run['events']) : [],
    model: nullableStr(r.model),
    provider: nullableStr(r.provider),
    token_usage: r.token_usage ? normalizeTokenUsage(r.token_usage) : null,
    cost_estimate: r.cost_estimate ? normalizeCostEstimate(r.cost_estimate) : null,
    source: str(r.source, 'sdk'),
    created_at: nullableStr(r.created_at) ?? undefined,
    updated_at: nullableStr(r.updated_at) ?? undefined,
  };
}

export function normalizeTrace(raw: unknown, fallbackProjectId?: string): TraceSummary {
  // Accept either a TraceSummary or a `{trace: TraceSummary}` envelope.
  const outer = record(raw);
  const r = record(outer.trace ?? outer) as Loose;
  return {
    ...r,
    id: str(r.id ?? r.trace_id),
    project_id: str(r.project_id, fallbackProjectId ?? ''),
    name: str(r.name, 'Untitled trace'),
    status: str(r.status, 'succeeded'),
    start_time: nullableStr(r.start_time),
    end_time: nullableStr(r.end_time),
    duration_ms: nullableNum(r.duration_ms),
    root_run_id: nullableStr(r.root_run_id),
    thread_id: nullableStr(r.thread_id),
    tags: strArray(r.tags),
    metadata: (r.metadata as TraceSummary['metadata']) ?? {},
    models: strArray(r.models),
    run_types: strArray(r.run_types),
    run_count: num(r.run_count),
    token_usage: r.token_usage ? normalizeTokenUsage(r.token_usage) : null,
    cost_estimate: r.cost_estimate ? normalizeCostEstimate(r.cost_estimate) : null,
    created_at: nullableStr(r.created_at) ?? undefined,
    updated_at: nullableStr(r.updated_at) ?? undefined,
  };
}

export function normalizeFeedback(raw: unknown): Feedback {
  const r = record(raw) as Loose;
  const numericScore = typeof r.score === 'number' && Number.isFinite(r.score) ? r.score : null;
  return {
    ...r,
    id: str(r.id),
    project_id: str(r.project_id),
    run_id: str(r.run_id),
    trace_id: str(r.trace_id),
    key: str(r.key, 'quality'),
    score: numericScore,
    comment: nullableStr(r.comment),
    source: str(r.source, 'user'),
    created_by_user_id: nullableStr(r.created_by_user_id),
    created_by_label: nullableStr(r.created_by_label),
    metadata: (r.metadata as Feedback['metadata']) ?? {},
    created_at: str(r.created_at),
  };
}

export function normalizeThread(raw: unknown, fallbackProjectId?: string): ThreadSummary {
  const outer = record(raw);
  const r = record(outer.thread ?? outer) as Loose;
  return {
    ...r,
    id: str(r.id ?? r.thread_id),
    project_id: str(r.project_id, fallbackProjectId ?? ''),
    title: nullableStr(r.title),
    metadata: (r.metadata as ThreadSummary['metadata']) ?? {},
    trace_count: num(r.trace_count),
    run_count: num(r.run_count),
    last_activity_at: nullableStr(r.last_activity_at),
    created_at: str(r.created_at),
    updated_at: nullableStr(r.updated_at) ?? undefined,
    thread_count: r.thread_count === undefined ? undefined : num(r.thread_count),
  };
}

export function normalizeProject(raw: unknown): Project {
  const outer = record(raw);
  const r = record(outer.project ?? outer) as Loose;
  return {
    ...r,
    id: str(r.id),
    workspace_id: str(r.workspace_id),
    organization_id: nullableStr(r.organization_id) ?? undefined,
    name: str(r.name, 'Untitled project'),
    slug: str(r.slug),
    description: str(r.description),
    status: r.status === 'archived' ? 'archived' : 'active',
    retention_days: nullableNum(r.retention_days),
    created_at: str(r.created_at),
    updated_at: str(r.updated_at),
  };
}

export function normalizeApiKey(raw: unknown): ApiKey {
  const outer = record(raw);
  const r = record(outer.api_key ?? outer) as Loose;
  return {
    ...r,
    id: str(r.id),
    project_id: str(r.project_id),
    name: str(r.name, 'Untitled key'),
    prefix: str(r.prefix),
    last4: str(r.last4),
    scopes: strArray(r.scopes),
    status: str(r.status, 'active'),
    rotated_from_id: nullableStr(r.rotated_from_id),
    created_at: str(r.created_at),
    last_used_at: nullableStr(r.last_used_at),
    revoked_at: nullableStr(r.revoked_at),
  };
}

export function normalizeMembership(raw: unknown): Membership {
  const r = record(raw) as Loose;
  const org = record(r.organization);
  const role = r.role === 'owner' || r.role === 'admin' ? r.role : 'member';
  return {
    organization_id: str(r.organization_id ?? org.id),
    organization_name: str(r.organization_name ?? org.name, 'Organization'),
    organization_slug: nullableStr(r.organization_slug ?? org.slug) ?? undefined,
    role,
    user_id: nullableStr(r.user_id) ?? undefined,
  };
}

export function normalizeUser(raw: unknown): User {
  const r = record(raw) as Loose;
  return {
    ...r,
    id: str(r.id),
    email: str(r.email),
    name: str(r.name, str(r.email, 'User')),
  };
}

/** Normalize `{user, memberships}` from /auth/me and /auth/login. */
export function normalizeMe(raw: unknown): MeResponse {
  const r = record(raw);
  const userRaw = r.user ?? raw;
  const user = normalizeUser(userRaw);
  const membershipsRaw = Array.isArray(r.memberships)
    ? r.memberships
    : Array.isArray(record(userRaw).memberships)
      ? (record(userRaw).memberships as unknown[])
      : [];
  return { user, memberships: membershipsRaw.map(normalizeMembership) };
}

/** Normalize list envelopes `{items}` | `{projects}` | bare array. */
export function normalizeItems<T>(raw: unknown, key: string, normalize: (item: unknown) => T): T[] {
  let list: unknown = raw;
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const r = raw as Loose;
    if (Array.isArray(r.items)) list = r.items;
    else if (Array.isArray(r[key])) list = r[key];
    else list = [];
  }
  if (!Array.isArray(list)) return [];
  return list.map(normalize);
}

/** Normalize create/rotate key envelopes into `{apiKey, key, revokedKeyId}`. */
export function extractKeyMaterial(raw: unknown): {
  apiKey: ApiKey | null;
  key: string;
  revokedKeyId: string | null;
} {
  const r = record(raw);
  const key = str(r.key ?? r.full_key ?? r.secret ?? r.api_key);
  const meta = r.api_key ?? r.key_metadata ?? null;
  return {
    apiKey: meta && typeof meta === 'object' ? normalizeApiKey(meta) : null,
    key,
    revokedKeyId: nullableStr(r.revoked_key_id),
  };
}

export function normalizePagination<T>(
  raw: unknown,
  normalize: (item: unknown) => T,
  fallbackPage = 1,
  fallbackPageSize = 25,
): { items: T[]; total: number; page: number; page_size: number; pages: number } {
  const r = record(raw);
  const itemsRaw = Array.isArray(r.items) ? r.items : [];
  const page = Math.max(1, num(r.page, fallbackPage));
  const pageSize = Math.max(1, num(r.page_size, fallbackPageSize));
  const total = Math.max(0, num(r.total, itemsRaw.length));
  const pages = Math.max(1, num(r.pages, Math.max(1, Math.ceil(total / pageSize))));
  return { items: itemsRaw.map(normalize), total, page, page_size: pageSize, pages };
}

export function normalizeProjectCreate(raw: unknown): Project {
  return normalizeProject(unwrap(raw, 'project'));
}

export function normalizeFeedbackCreate(raw: unknown): { feedback: Feedback | null; deduplicated: boolean } {
  const r = record(raw);
  const rawFb = r.feedback ?? (r.id ? raw : null);
  return {
    feedback: rawFb ? normalizeFeedback(rawFb) : null,
    deduplicated: Boolean(r.deduplicated),
  };
}

function nullableNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function normalizeDashboard(raw: unknown): DashboardData {
  const root = record(raw);
  const metricsRaw = record(root.metrics);
  const count = (key: string) => Math.max(0, num(metricsRaw[key]));
  const rangeRaw = record(root.range);
  const qualityRaw = record(root.data_quality);

  const trends: TrendPoint[] = (Array.isArray(root.trends) ? root.trends : []).map((item) => {
    const t = record(item);
    return {
      bucket_start: str(t.bucket_start),
      trace_count: Math.max(0, num(t.trace_count)),
      run_count: Math.max(0, num(t.run_count)),
      terminal_run_count: Math.max(0, num(t.terminal_run_count)),
      error_rate: nullableNumber(t.error_rate),
      avg_latency_ms: nullableNumber(t.avg_latency_ms),
      total_tokens: Math.max(0, num(t.total_tokens)),
      estimated_cost_usd: nullableNumber(t.estimated_cost_usd),
    };
  });

  const models: ModelBreakdown[] = (Array.isArray(root.models) ? root.models : []).map((item) => {
    const m = record(item);
    return {
      model: str(m.model, 'unknown'),
      provider: nullableStr(m.provider),
      run_count: Math.max(0, num(m.run_count)),
      total_tokens: Math.max(0, num(m.total_tokens)),
      estimated_cost_usd: nullableNumber(m.estimated_cost_usd),
      unpriced_run_count: Math.max(0, num(m.unpriced_run_count)),
    };
  });

  const latency_histogram: LatencyBucket[] = (Array.isArray(root.latency_histogram) ? root.latency_histogram : []).map((item) => {
    const b = record(item);
    return {
      le_ms: b.le_ms === null || b.le_ms === undefined ? null : nullableNumber(b.le_ms),
      count: Math.max(0, num(b.count)),
    };
  });

  return {
    generated_at: str(root.generated_at),
    project_id: nullableStr(root.project_id),
    range: {
      preset: str(rangeRaw.preset, '24h'),
      from: str(rangeRaw.from),
      to: str(rangeRaw.to),
      bucket: str(rangeRaw.bucket, 'hour'),
    },
    metrics: {
      trace_count: count('trace_count'),
      run_count: count('run_count'),
      terminal_run_count: count('terminal_run_count'),
      success_rate: nullableNumber(metricsRaw.success_rate),
      error_rate: nullableNumber(metricsRaw.error_rate),
      running_run_count: count('running_run_count'),
      avg_latency_ms: nullableNumber(metricsRaw.avg_latency_ms),
      p50_latency_ms: nullableNumber(metricsRaw.p50_latency_ms),
      p95_latency_ms: nullableNumber(metricsRaw.p95_latency_ms),
      input_tokens: count('input_tokens'),
      output_tokens: count('output_tokens'),
      total_tokens: count('total_tokens'),
      cached_tokens: count('cached_tokens'),
      reasoning_tokens: count('reasoning_tokens'),
      estimated_cost_usd: nullableNumber(metricsRaw.estimated_cost_usd),
      priced_run_count: count('priced_run_count'),
      unpriced_run_count: count('unpriced_run_count'),
    },
    trends,
    models,
    run_types: (Array.isArray(root.run_types) ? root.run_types : []).map((item) => {
      const r = record(item);
      return { run_type: str(r.run_type, 'custom'), run_count: Math.max(0, num(r.run_count)) };
    }),
    latency_histogram,
    recent_runs: (Array.isArray(root.recent_runs) ? root.recent_runs : []).map(normalizeRun),
    data_quality: {
      rates_basis: typeof qualityRaw.rates_basis === 'string' ? qualityRaw.rates_basis : undefined,
      latency_basis: typeof qualityRaw.latency_basis === 'string' ? qualityRaw.latency_basis : undefined,
      cost_basis: typeof qualityRaw.cost_basis === 'string' ? qualityRaw.cost_basis : undefined,
      notes: strArray(qualityRaw.notes),
    },
  };
}

export function normalizeTraceDetail(raw: unknown, fallbackProjectId?: string): TraceDetailResponse {
  const r = record(raw);
  const traceRaw = r.trace ?? raw;
  const trace = normalizeTrace(traceRaw, fallbackProjectId);
  const projectId = trace.project_id || fallbackProjectId || '';
  const runs = (Array.isArray(r.runs) ? r.runs : []).map(normalizeRun);
  const feedback = (Array.isArray(r.feedback) ? r.feedback : []).map(normalizeFeedback);
  const thread = r.thread ? normalizeThread(r.thread, projectId) : null;
  return { trace, runs, feedback, thread };
}

export function normalizeThreadDetail(raw: unknown, fallbackProjectId?: string): ThreadDetailResponse {
  const r = record(raw);
  const thread = normalizeThread(r.thread ?? raw, fallbackProjectId);
  const projectId = thread.project_id || fallbackProjectId || '';
  const traces = (Array.isArray(r.traces) ? r.traces : []).map((t) => normalizeTrace(t, projectId));
  const runs = (Array.isArray(r.runs) ? r.runs : []).map(normalizeRun);
  const feedback = (Array.isArray(r.feedback) ? r.feedback : []).map(normalizeFeedback);
  return { thread, traces, runs, feedback };
}

export function normalizeOrganizationMember(raw: unknown): OrganizationMember {
  const r = record(raw) as Loose;
  const role = r.role === 'owner' || r.role === 'admin' ? r.role : 'member';
  return {
    user_id: str(r.user_id),
    email: str(r.email),
    name: str(r.name, str(r.email, 'Member')),
    role,
    joined_at: nullableStr(r.joined_at) ?? undefined,
  };
}
