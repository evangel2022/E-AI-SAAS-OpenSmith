/** Wire types for the OpenSmith API (data format version 1). See docs/API.md. */

export type Role = 'owner' | 'admin' | 'member';

export interface User {
  id: string;
  email: string;
  name: string;
  is_instance_admin?: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface Membership {
  organization_id: string;
  organization_name: string;
  organization_slug?: string;
  role: Role;
  user_id?: string;
}

export interface MeResponse {
  user: User;
  memberships: Membership[];
}

export interface OtlpMeta {
  transport?: string;
  protocols?: string[];
  endpoint?: string;
  endpoint_base?: string;
}

export interface Meta {
  version: string;
  data_format_version: string;
  bootstrap_required: boolean;
  otlp?: OtlpMeta;
  limits?: Record<string, unknown>;
}

export interface BootstrapPayload {
  email: string;
  name: string;
  password: string;
  organization_name: string;
}

export interface BootstrapResponse {
  user?: User;
  organization?: Organization;
  workspace?: { id: string; name?: string };
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  created_at?: string;
  updated_at?: string;
}

export interface OrganizationMember {
  user_id: string;
  email: string;
  name: string;
  role: Role;
  joined_at?: string;
}

export type ProjectStatus = 'active' | 'archived';

export interface Project {
  id: string;
  workspace_id: string;
  organization_id?: string;
  name: string;
  slug: string;
  description: string;
  status: ProjectStatus;
  retention_days: number | null;
  created_at: string;
  updated_at: string;
}

export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
}

export interface CostPricing {
  input_price_per_million?: number;
  output_price_per_million?: number;
  cached_input_price_per_million?: number;
  [key: string]: unknown;
}

export interface CostBillable {
  uncached_input_tokens?: number;
  cached_input_tokens?: number;
  output_tokens?: number;
  [key: string]: unknown;
}

export type CostStatus = 'estimated' | 'unpriced' | 'not_applicable';

export interface CostEstimate {
  status: CostStatus;
  estimated_cost: number | null;
  currency?: string;
  price_version?: string;
  price_source?: string;
  source_url?: string;
  estimated_at?: string;
  basis?: string;
  reason?: string | null;
  pricing?: CostPricing | null;
  billable?: CostBillable | null;
  [key: string]: unknown;
}

export type RunStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';
export type TraceStatus = 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';

export const RUN_TYPES = [
  'llm',
  'tool',
  'agent',
  'chain',
  'retriever',
  'embedding',
  'reranker',
  'custom',
] as const;
export type RunType = (typeof RUN_TYPES)[number];

export interface RunEvent {
  event_id?: string;
  name: string;
  time?: string;
  attributes?: unknown;
}

export interface RunError {
  message?: string;
  type?: string;
  code?: string;
  stack?: string;
  [key: string]: unknown;
}

export interface Run {
  id: string;
  project_id: string;
  trace_id: string;
  parent_run_id: string | null;
  thread_id: string | null;
  name: string;
  run_type: RunType | string;
  status: RunStatus | string;
  start_time: string | null;
  end_time: string | null;
  duration_ms: number | null;
  inputs?: unknown;
  outputs?: unknown;
  error?: RunError | null;
  metadata?: Record<string, unknown> | null;
  tags?: string[];
  events?: RunEvent[];
  model?: string | null;
  provider?: string | null;
  token_usage?: TokenUsage | null;
  cost_estimate?: CostEstimate | null;
  source?: string;
  created_at?: string;
  updated_at?: string;
}

export interface TraceSummary {
  id: string;
  project_id: string;
  name: string;
  status: TraceStatus | string;
  start_time: string | null;
  end_time: string | null;
  duration_ms: number | null;
  root_run_id: string | null;
  thread_id: string | null;
  tags: string[];
  metadata?: Record<string, unknown> | null;
  models: string[];
  run_types: string[];
  run_count: number;
  token_usage?: TokenUsage | null;
  cost_estimate?: CostEstimate | null;
  created_at?: string;
  updated_at?: string;
  // Some API builds may expose these aliases; normalized away in normalizeTrace.
  trace_id?: string;
}

export interface TraceDetailResponse {
  trace: TraceSummary;
  runs: Run[];
  feedback: Feedback[];
  thread: ThreadSummary | null;
}

export interface Feedback {
  id: string;
  project_id: string;
  run_id: string;
  trace_id: string;
  key: string;
  score: number | null;
  comment: string | null;
  source: 'user' | 'human' | 'programmatic' | string;
  created_by_user_id?: string | null;
  created_by_label?: string | null;
  metadata?: Record<string, unknown> | null;
  created_at: string;
}

export interface FeedbackInput {
  project_id: string;
  run_id: string;
  key?: string;
  score?: number | null;
  comment?: string | null;
  source?: 'user' | 'human';
  idempotency_key?: string;
}

export interface ThreadSummary {
  id: string;
  project_id: string;
  title: string | null;
  metadata?: Record<string, unknown> | null;
  trace_count: number;
  run_count: number;
  last_activity_at: string | null;
  created_at: string;
  updated_at?: string;
  thread_count?: number;
}

export interface ThreadDetailResponse {
  thread: ThreadSummary;
  traces: TraceSummary[];
  runs: Run[];
  feedback: Feedback[];
}

export interface ApiKey {
  id: string;
  project_id: string;
  name: string;
  prefix: string;
  last4: string;
  scopes: string[];
  status: 'active' | 'revoked' | string;
  rotated_from_id?: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at?: string | null;
}

export interface ApiKeyCreateResponse {
  api_key: ApiKey;
  key: string;
}

export interface ApiKeyRotateResponse extends ApiKeyCreateResponse {
  revoked_key_id?: string;
}

export interface FeedbackCreateResponse {
  feedback: Feedback;
  deduplicated?: boolean;
}

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface DashboardRange {
  preset: string;
  from: string;
  to: string;
  bucket: string;
}

export interface DashboardMetrics {
  trace_count: number;
  run_count: number;
  terminal_run_count: number;
  success_rate: number | null;
  error_rate: number | null;
  running_run_count: number;
  avg_latency_ms: number | null;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
  estimated_cost_usd: number | null;
  priced_run_count: number;
  unpriced_run_count: number;
}

export interface TrendPoint {
  bucket_start: string;
  trace_count: number;
  run_count: number;
  terminal_run_count: number;
  error_rate: number | null;
  avg_latency_ms: number | null;
  total_tokens: number;
  estimated_cost_usd: number | null;
}

export interface ModelBreakdown {
  model: string;
  provider?: string | null;
  run_count: number;
  total_tokens: number;
  estimated_cost_usd: number | null;
  unpriced_run_count: number;
}

export interface LatencyBucket {
  le_ms: number | null;
  count: number;
}

export interface DashboardData {
  generated_at: string;
  project_id: string | null;
  range: DashboardRange;
  metrics: DashboardMetrics;
  trends: TrendPoint[];
  models: ModelBreakdown[];
  run_types: { run_type: string; run_count: number }[];
  latency_histogram: LatencyBucket[];
  recent_runs: Run[];
  data_quality: {
    rates_basis?: string;
    latency_basis?: string;
    cost_basis?: string;
    notes?: string[];
  };
}

export interface DeleteProjectDataResponse {
  deleted: {
    traces?: number;
    runs?: number;
    threads?: number;
    feedback?: number;
    jobs?: number;
    batches?: number;
    [key: string]: number | undefined;
  };
  project_id?: string;
  deleted_at?: string;
}

export const EMPTY_TOKEN_USAGE: TokenUsage = {
  input_tokens: 0,
  output_tokens: 0,
  total_tokens: 0,
  cached_tokens: 0,
  reasoning_tokens: 0,
};
