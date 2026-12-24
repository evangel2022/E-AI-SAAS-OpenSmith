/** Protocol constants kept in sync with sdks/python/opensmith/client.py. */

export const SDK_VERSION = "0.1.1";
export const SDK_NAME = "opensmith-typescript";
export const DATA_FORMAT_VERSION = "1";

export const RUN_TYPES = [
  "llm",
  "tool",
  "agent",
  "chain",
  "retriever",
  "embedding",
  "reranker",
  "custom",
] as const;

export const TERMINAL_STATUSES = ["succeeded", "failed", "cancelled", "interrupted"] as const;

export const ALL_STATUSES = ["pending", "running", ...TERMINAL_STATUSES] as const;

export const TOKEN_FIELDS = [
  "input_tokens",
  "output_tokens",
  "total_tokens",
  "cached_tokens",
  "reasoning_tokens",
] as const;

export const FEEDBACK_SOURCES = ["user", "human", "programmatic"] as const;
export const FEEDBACK_KEY_DEFAULT = "quality";

/**
 * Per-event `error.code` values inside a 202 batch response that the SDK treats
 * as retryable (bounded by maxRetries). Identical list in the Python SDK.
 */
export const RETRYABLE_EVENT_CODES = new Set<string>([
  "retryable",
  "retry_later",
  "internal_error",
  "server_error",
  "service_unavailable",
  "unavailable",
  "temporarily_unavailable",
  "database_unavailable",
  "not_ready",
  "rate_limited",
  "too_many_requests",
  "timeout",
  "request_timeout",
  "429",
  "500",
  "502",
  "503",
  "504",
]);

export const TRACE_ID_RE = /^[0-9a-f]{32}$/;
export const RUN_ID_RE = /^[A-Za-z0-9_-]{8,64}$/;
export const THREAD_ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/;

export const DEFAULTS = {
  timeoutMs: 10_000,
  batchSize: 100,
  maxBatchSize: 500,
  flushIntervalMs: 1_000,
  maxBufferSize: 2_000,
  maxRetries: 5,
  retryBaseDelayMs: 250,
  feedbackNotFoundRetries: 4,
  maxBackoffMs: 60_000,
  maxRetryAfterMs: 60_000,
} as const;

export const DEFAULT_BASE_URL = "http://localhost:18080";
