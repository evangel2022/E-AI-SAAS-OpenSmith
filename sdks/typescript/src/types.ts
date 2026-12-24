import type { ALL_STATUSES, FEEDBACK_SOURCES, RUN_TYPES, TERMINAL_STATUSES } from "./constants.js";
import type { OpenSmithError } from "./errors.js";

export type RunType = (typeof RUN_TYPES)[number];
export type RunStatus = (typeof ALL_STATUSES)[number];
export type TerminalStatus = (typeof TERMINAL_STATUSES)[number];
export type FeedbackSource = (typeof FEEDBACK_SOURCES)[number];

/** Normalized token usage as sent on the wire (all five fields, snake_case). */
export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cached_tokens: number;
  reasoning_tokens: number;
}

/** Helper input for token usage; accepts camelCase or wire (snake_case) keys. */
export interface TokenUsageInput {
  inputTokens?: number;
  outputTokens?: number;
  totalTokens?: number;
  cachedTokens?: number;
  reasoningTokens?: number;
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
  cached_tokens?: number;
  reasoning_tokens?: number;
}

export interface EventInput {
  name: string;
  attributes?: Record<string, unknown>;
  /** ISO-8601 timestamp; defaults to now. */
  time?: string | Date;
  eventId?: string;
  /** Wire alias accepted for convenience. */
  event_id?: string;
}

/** Wire event shape actually sent to the API. */
export interface WireEvent {
  event_id: string;
  name: string;
  time: string;
  attributes: Record<string, unknown>;
}

export interface OpenSmithOptions {
  /** Web origin (e.g. http://localhost:18080) or API base (.../api/v1). */
  baseUrl?: string;
  /** Project-scoped API key (osm_live_...). Falls back to OPENSMITH_API_KEY. */
  apiKey?: string;
  /** Per-request timeout in milliseconds. Default 10000. */
  timeoutMs?: number;
  /** Max events per batch. Default 100; values above 500 are clamped to 500. */
  batchSize?: number;
  /** Background flush interval in milliseconds. Default 1000. */
  flushIntervalMs?: number;
  /** Max buffered events before new events are dropped. Default 2000. */
  maxBufferSize?: number;
  /** Max retries after the first attempt. Default 5 (total attempts = 1 + maxRetries). */
  maxRetries?: number;
  /** Base retry delay in milliseconds; exponential with jitter. Default 250. */
  retryBaseDelayMs?: number;
  /** When false the client is a safe no-op (callbacks still run, nothing is sent). */
  enabled?: boolean;
  /** Receives typed SDK errors from background reporting. Must not throw (errors are swallowed). */
  onError?: (error: OpenSmithError) => void;
  /**
   * Extra attempts when feedback gets 404 run_not_found (worker has not persisted
   * the run yet). Default 4 (total 5 attempts); bounded backoff, same idempotency key.
   */
  feedbackNotFoundRetries?: number;
}

export interface TraceOptions {
  name?: string;
  /** 32 lowercase hex; generated when omitted. */
  traceId?: string;
  /** 1-128 chars of [A-Za-z0-9_.:-]; generated UUID when omitted. */
  threadId?: string;
}

export interface RunOptions {
  name: string;
  /** Default "custom". */
  runType?: RunType;
  /** 8-64 chars of [A-Za-z0-9_-]; generated 32-hex when omitted. */
  runId?: string;
  /** 32 lowercase hex; inherits active trace or is generated. */
  traceId?: string;
  /** undefined = auto-link to the active run; null = force a root run. */
  parentRunId?: string | null;
  /** undefined = inherit trace/active run or generate; null = no thread. */
  threadId?: string | null;
  inputs?: unknown;
  outputs?: unknown;
  metadata?: Record<string, unknown>;
  tags?: string[];
  events?: EventInput[];
  model?: string;
  provider?: string;
  tokenUsage?: TokenUsageInput;
  /** ISO-8601 start time; defaults to now. */
  startTime?: string | Date;
}

export interface CreateRunOptions extends RunOptions {
  /** Default "running". Terminal statuses may be sent on create (atomic spans). */
  status?: RunStatus;
  /** Defaults to start time for terminal creates. */
  endTime?: string | Date;
  error?: unknown;
}

export interface RunRef {
  id: string;
  traceId: string;
  threadId: string | null;
  eventId: string;
}

export interface UpdateRunRef {
  eventId: string;
  runId: string;
}

export interface EndRunRef {
  eventId: string;
  runId: string;
  status: TerminalStatus;
}

export interface EndRunOptions {
  status?: TerminalStatus;
  endTime?: string | Date;
  outputs?: unknown;
  error?: unknown;
  metadata?: Record<string, unknown>;
  tags?: string[];
  events?: EventInput[];
  model?: string | null;
  provider?: string | null;
  tokenUsage?: TokenUsageInput;
}

export interface RunUpdateOptions {
  name?: string;
  status?: RunStatus;
  start_time?: string | Date;
  end_time?: string | Date;
  inputs?: unknown;
  outputs?: unknown;
  error?: unknown;
  metadata?: Record<string, unknown>;
  tags?: string[];
  events?: EventInput[];
  model?: string | null;
  provider?: string | null;
  token_usage?: TokenUsageInput;
}

export interface FeedbackOptions {
  /** Default "quality". */
  key?: string;
  /** Numeric score (any finite number). At least one of score / non-empty comment is required. */
  score?: number | null;
  comment?: string | null;
  /** Default "programmatic" (API keys always submit programmatic feedback). */
  source?: FeedbackSource;
  createdByLabel?: string | null;
  metadata?: Record<string, unknown> | null;
  /** Auto UUID when omitted; retries and replays reuse the same key. */
  idempotencyKey?: string | null;
}

export interface FeedbackRecord {
  id: string;
  project_id: string;
  run_id: string;
  trace_id: string;
  key: string;
  score: number | null;
  comment: string | null;
  source: FeedbackSource;
  created_by_user_id: string | null;
  created_by_label: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
  [key: string]: unknown;
}

export interface FeedbackResponse {
  feedback: FeedbackRecord;
  deduplicated: boolean;
}

export interface Metrics {
  accepted: number;
  rejected: number;
  droppedEvents: number;
  retries: number;
  batchesSent: number;
}

export type RunCallback<T> = (run: Run) => Promise<T> | T;
export type TraceCallback<T> = (trace: Trace) => Promise<T> | T;

// The Run and Trace classes are declared in client.ts; these type-only imports
// avoid a runtime cycle. They are re-exported from index.ts.
import type { Run, Trace } from "./client.js";
