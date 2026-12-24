/**
 * OpenSmith TypeScript/Node.js SDK client.
 *
 * Wire protocol: data_format_version "1" (docs/API.md). Run events
 * (create / update / end) are buffered in a bounded queue, reported in batches
 * by a background flush timer, and retried with exponential backoff + jitter.
 */

import { AsyncLocalStorage } from "node:async_hooks";
import { randomUUID } from "node:crypto";
import { performance } from "node:perf_hooks";

import {
  ALL_STATUSES,
  DATA_FORMAT_VERSION,
  DEFAULTS,
  DEFAULT_BASE_URL,
  FEEDBACK_KEY_DEFAULT,
  FEEDBACK_SOURCES,
  RETRYABLE_EVENT_CODES,
  RUN_ID_RE,
  RUN_TYPES,
  SDK_NAME,
  SDK_VERSION,
  TERMINAL_STATUSES,
  THREAD_ID_RE,
  TOKEN_FIELDS,
  TRACE_ID_RE,
} from "./constants.js";
import {
  OpenSmithAPIError,
  OpenSmithBufferFullError,
  OpenSmithConfigError,
  OpenSmithError,
  OpenSmithNetworkError,
  OpenSmithRetryExhaustedError,
  OpenSmithSerializationError,
  OpenSmithTimeoutError,
} from "./errors.js";
import type {
  CreateRunOptions,
  EndRunOptions,
  EndRunRef,
  EventInput,
  FeedbackOptions,
  FeedbackResponse,
  Metrics,
  OpenSmithOptions,
  RunCallback,
  RunOptions,
  RunRef,
  RunStatus,
  RunType,
  RunUpdateOptions,
  TerminalStatus,
  TokenUsage,
  TokenUsageInput,
  TraceCallback,
  TraceOptions,
  UpdateRunRef,
  WireEvent,
} from "./types.js";

// ---------------------------------------------------------------------------
// Helpers (kept behaviour-compatible with sdks/python/opensmith/client.py)
// ---------------------------------------------------------------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isoNow(): string {
  return new Date().toISOString();
}

function newHexId(): string {
  return randomUUID().replace(/-/g, "");
}

function truncate(message: string, limit = 500): string {
  return message.length <= limit ? message : `${message.slice(0, limit - 1)}…`;
}

function validateName(value: unknown): string {
  if (typeof value !== "string" || value.trim() === "") {
    throw new OpenSmithConfigError("name must be a non-empty string");
  }
  return value;
}

function validateRunType(value: unknown): RunType {
  if (typeof value !== "string" || !(RUN_TYPES as readonly string[]).includes(value)) {
    throw new OpenSmithConfigError(`run_type must be one of ${RUN_TYPES.join(", ")}; got ${String(value)}`);
  }
  return value as RunType;
}

function validateTraceId(value: unknown): string {
  if (typeof value !== "string" || !TRACE_ID_RE.test(value)) {
    throw new OpenSmithConfigError("trace_id must be 32 lowercase hexadecimal characters");
  }
  return value;
}

function validateRunId(value: unknown): string {
  if (typeof value !== "string" || !RUN_ID_RE.test(value)) {
    throw new OpenSmithConfigError("run_id must be 8-64 characters from [A-Za-z0-9_-]");
  }
  return value;
}

function validateThreadId(value: unknown): string {
  if (typeof value !== "string" || !THREAD_ID_RE.test(value)) {
    throw new OpenSmithConfigError("thread_id must be 1-128 characters from [A-Za-z0-9_.:-]");
  }
  return value;
}

function validateStatus(value: unknown, terminalOnly = false): RunStatus {
  const allowed: readonly string[] = terminalOnly ? TERMINAL_STATUSES : ALL_STATUSES;
  if (typeof value !== "string" || !allowed.includes(value)) {
    throw new OpenSmithConfigError(`status must be one of ${allowed.join(", ")}; got ${String(value)}`);
  }
  return value as RunStatus;
}

function isTerminalStatus(value: unknown): value is TerminalStatus {
  return typeof value === "string" && (TERMINAL_STATUSES as readonly string[]).includes(value);
}

function validateMetadata(value: unknown, field = "metadata"): Record<string, unknown> {
  if (value === undefined || value === null) return {};
  if (!isRecord(value)) throw new OpenSmithConfigError(`${field} must be an object`);
  return { ...value };
}

function validateTags(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.some((tag) => typeof tag !== "string")) {
    throw new OpenSmithConfigError("tags must be an array of strings");
  }
  return [...(value as string[])];
}

function validateOptionalString(value: unknown, field: string): string | undefined {
  if (value === undefined) return undefined;
  if (value === null) return undefined;
  if (typeof value !== "string") throw new OpenSmithConfigError(`${field} must be a string`);
  return value;
}

function toIso(value: string | Date | undefined | null): string {
  if (value === undefined || value === null) return isoNow();
  if (value instanceof Date) {
    if (Number.isNaN(value.getTime())) throw new OpenSmithConfigError("timestamp must be a valid Date");
    return value.toISOString();
  }
  if (typeof value === "string") return value;
  throw new OpenSmithConfigError("timestamp must be an ISO-8601 string or Date");
}

const TOKEN_KEY_MAP: Record<string, keyof TokenUsage> = {
  inputTokens: "input_tokens",
  input_tokens: "input_tokens",
  outputTokens: "output_tokens",
  output_tokens: "output_tokens",
  totalTokens: "total_tokens",
  total_tokens: "total_tokens",
  cachedTokens: "cached_tokens",
  cached_tokens: "cached_tokens",
  reasoningTokens: "reasoning_tokens",
  reasoning_tokens: "reasoning_tokens",
};

function validatePartialTokenUsage(input: unknown): Partial<TokenUsage> {
  if (!isRecord(input)) throw new OpenSmithConfigError("token_usage must be an object");
  const clean: Partial<TokenUsage> = {};
  for (const [key, raw] of Object.entries(input)) {
    if (raw === undefined || raw === null) continue;
    const mapped = TOKEN_KEY_MAP[key];
    if (!mapped) {
      throw new OpenSmithConfigError(
        `Unknown token_usage field: ${key}; allowed: ${TOKEN_FIELDS.join(", ")} (or camelCase equivalents)`,
      );
    }
    if (typeof raw !== "number" || !Number.isFinite(raw) || !Number.isInteger(raw) || raw < 0) {
      throw new OpenSmithConfigError(`token_usage.${key} must be a non-negative integer`);
    }
    clean[mapped] = raw;
  }
  return clean;
}

function normalizeTokenUsage(partial: Partial<TokenUsage>): TokenUsage {
  const usage: TokenUsage = {
    input_tokens: partial.input_tokens ?? 0,
    output_tokens: partial.output_tokens ?? 0,
    total_tokens: partial.total_tokens ?? 0,
    cached_tokens: partial.cached_tokens ?? 0,
    reasoning_tokens: partial.reasoning_tokens ?? 0,
  };
  if (partial.total_tokens === undefined) {
    usage.total_tokens = usage.input_tokens + usage.output_tokens;
  }
  return usage;
}

function normalizeEvent(input: unknown): WireEvent {
  if (!isRecord(input)) throw new OpenSmithConfigError("each event must be an object with a name");
  const name = input.name;
  if (typeof name !== "string" || name.trim() === "") {
    throw new OpenSmithConfigError("each event must have a non-empty name");
  }
  const rawId = input.event_id ?? input.eventId;
  let eventId: string;
  if (rawId === undefined || rawId === null) {
    eventId = randomUUID();
  } else if (typeof rawId === "string" && rawId !== "") {
    eventId = rawId;
  } else {
    throw new OpenSmithConfigError("event_id must be a non-empty string");
  }
  const attributes = input.attributes;
  if (attributes !== undefined && attributes !== null && !isRecord(attributes)) {
    throw new OpenSmithConfigError("event attributes must be an object");
  }
  return {
    event_id: eventId,
    name,
    time: toIso((input.time as string | Date | undefined) ?? undefined),
    attributes: attributes ? { ...(attributes as Record<string, unknown>) } : {},
  };
}

function normalizeEvents(input: unknown): WireEvent[] {
  if (input === undefined || input === null) return [];
  if (!Array.isArray(input)) throw new OpenSmithConfigError("events must be an array of event objects");
  return input.map((item) => normalizeEvent(item));
}

function parseRetryAfterMs(value: string | null): number | null {
  if (!value) return null;
  const text = value.trim();
  if (text === "") return null;
  const seconds = Number(text);
  if (Number.isFinite(seconds)) {
    return Math.max(0, Math.min(seconds * 1000, DEFAULTS.maxRetryAfterMs));
  }
  const when = Date.parse(text);
  if (Number.isNaN(when)) return null;
  return Math.max(0, Math.min(when - Date.now(), DEFAULTS.maxRetryAfterMs));
}

function normalizeBaseUrl(raw: string): string {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new OpenSmithConfigError(
      "baseUrl must be an absolute http(s) URL (for example http://localhost:18080)",
    );
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new OpenSmithConfigError("baseUrl must use http or https");
  }
  let path = url.pathname.replace(/\/+$/, "");
  if (!path.endsWith("/api/v1")) path = path === "" ? "/api/v1" : `${path}/api/v1`;
  return `${url.origin}${path}`;
}

function captureException(failure: unknown): Record<string, unknown> {
  const error: Record<string, unknown> = {
    type: "Error",
    message: String(failure),
    stack: "",
  };
  if (isRecord(failure) || failure instanceof Error) {
    const err = failure as { name?: unknown; message?: unknown; stack?: unknown; code?: unknown };
    if (typeof err.name === "string" && err.name !== "") error.type = err.name;
    if (typeof err.message === "string") error.message = err.message;
    if (typeof err.stack === "string") error.stack = err.stack;
    if (typeof err.code === "string" || typeof err.code === "number") error.code = err.code;
  }
  return error;
}

function isRetryableEventCode(code: unknown): boolean {
  if (typeof code !== "string") return false;
  const normalized = code.trim().toLowerCase();
  return RETRYABLE_EVENT_CODES.has(normalized) || normalized.startsWith("retry");
}

function normalizeFeedbackResponse(data: unknown): FeedbackResponse {
  if (!isRecord(data)) {
    return { feedback: {} as FeedbackResponse["feedback"], deduplicated: false };
  }
  if (isRecord(data.feedback)) {
    return {
      feedback: data.feedback as unknown as FeedbackResponse["feedback"],
      deduplicated: data.deduplicated === true,
    };
  }
  if ("id" in data && "run_id" in data) {
    return { feedback: data as unknown as FeedbackResponse["feedback"], deduplicated: false };
  }
  return { feedback: {} as FeedbackResponse["feedback"], deduplicated: false };
}

const PATCH_KEYS = new Set([
  "name",
  "status",
  "start_time",
  "end_time",
  "inputs",
  "outputs",
  "error",
  "metadata",
  "tags",
  "events",
  "model",
  "provider",
  "token_usage",
]);

function validatePatch(patch: Record<string, unknown>): Record<string, unknown> {
  const clean: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(patch)) {
    if (!PATCH_KEYS.has(key)) {
      throw new OpenSmithConfigError(`Unsupported update field: ${key}`);
    }
    switch (key) {
      case "name":
        clean.name = validateName(value);
        break;
      case "status":
        clean.status = validateStatus(value);
        break;
      case "start_time":
      case "end_time":
        clean[key] = toIso(value as string | Date);
        break;
      case "metadata":
        clean.metadata = validateMetadata(value);
        break;
      case "tags":
        clean.tags = validateTags(value);
        break;
      case "events":
        clean.events = normalizeEvents(value);
        break;
      case "token_usage":
        clean.token_usage = value === null ? null : validatePartialTokenUsage(value);
        break;
      case "model":
      case "provider":
        if (value !== null && value !== undefined && typeof value !== "string") {
          throw new OpenSmithConfigError(`${key} must be a string or null`);
        }
        clean[key] = value ?? null;
        break;
      default:
        clean[key] = value;
    }
  }
  return clean;
}

function resolveFeedbackArgs(
  first?: string | FeedbackOptions | null,
  score?: number | null,
  comment?: string | null,
  options?: FeedbackOptions,
): FeedbackOptions {
  if (first !== null && first !== undefined && typeof first === "object") {
    return { ...first };
  }
  const resolved: FeedbackOptions = { ...(options ?? {}) };
  if (first !== undefined && first !== null) resolved.key = first;
  if (score !== undefined) resolved.score = score;
  if (comment !== undefined) resolved.comment = comment;
  return resolved;
}

class BatchFailure {
  constructor(
    readonly error: OpenSmithError,
    readonly retryable: boolean,
    readonly retryAfterMs: number | null = null,
  ) {}
}

// ---------------------------------------------------------------------------
// Run
// ---------------------------------------------------------------------------

/** Internal initialization bag for Run (not part of the public API). */
interface RunInit {
  id: string;
  traceId: string;
  parentRunId: string | null;
  threadId: string | null;
  name: string;
  runType: RunType;
  inputs: unknown;
  outputs: unknown;
  metadata: Record<string, unknown>;
  tags: string[];
  events: WireEvent[];
  model?: string;
  provider?: string;
  tokenUsage: Partial<TokenUsage>;
  hasTokenUsage: boolean;
  startIso: string | null;
  trace: Trace | null;
}

/**
 * A span-like unit of work. Created by `client.run(...)` / `trace.run(...)` and
 * passed to your async callback; do not construct directly.
 */
export class Run {
  readonly id: string;
  readonly traceId: string;
  readonly parentRunId: string | null;
  readonly threadId: string | null;
  name: string;
  readonly runType: RunType;
  status: RunStatus = "running";

  private readonly client: OpenSmith;
  private readonly traceRef: Trace | null;
  private inputs: unknown;
  private outputs: unknown;
  private metadata: Record<string, unknown>;
  private tags: string[];
  private events: WireEvent[];
  private tokenUsage: Partial<TokenUsage>;
  private hasTokenUsage: boolean;
  private model: string | undefined;
  private provider: string | undefined;
  private runError: unknown;
  private startIso: string | null;
  private _startedAt: string | null = null;
  private _endedAt: string | null = null;
  private startPerf: number | null = null;
  private _durationMs: number | null = null;
  private started = false;
  private _ended = false;
  private pendingStatus: TerminalStatus | null = null;
  private endEventId: string | null = null;

  /** @internal */
  constructor(client: OpenSmith, init: RunInit) {
    this.client = client;
    this.id = init.id;
    this.traceId = init.traceId;
    this.parentRunId = init.parentRunId;
    this.threadId = init.threadId;
    this.name = init.name;
    this.runType = init.runType;
    this.inputs = init.inputs;
    this.outputs = init.outputs;
    this.metadata = init.metadata;
    this.tags = init.tags;
    this.events = init.events;
    this.model = init.model;
    this.provider = init.provider;
    this.tokenUsage = init.tokenUsage;
    this.hasTokenUsage = init.hasTokenUsage;
    this.startIso = init.startIso;
    this.traceRef = init.trace;
  }

  // -- read-only introspection ---------------------------------------------
  get trace(): Trace | null {
    return this.traceRef;
  }

  get startedAt(): string | null {
    return this._startedAt;
  }

  get endedAt(): string | null {
    return this._endedAt;
  }

  /** Elapsed milliseconds: live while running, stored once ended, null before start. */
  get durationMs(): number | null {
    if (this._ended) return this._durationMs;
    if (this.started && this.startPerf !== null) {
      return Math.round(Math.max(0, performance.now() - this.startPerf) * 1000) / 1000;
    }
    return null;
  }

  get error(): unknown {
    return this.runError;
  }

  get ended(): boolean {
    return this._ended;
  }

  // -- internal lifecycle ---------------------------------------------------
  /** @internal */
  _start(): this {
    if (this.started) throw new OpenSmithError("Run has already been started");
    this.started = true;
    this.startPerf = performance.now();
    this._startedAt = this.startIso ?? isoNow();
    this.startIso = this._startedAt;
    const create = this.buildCreate();
    this.queue("create", { run: create });
    return this;
  }

  /** @internal */
  _finalize(failed: boolean, failure: unknown): void {
    if (this._ended || !this.started) return;
    let status: RunStatus;
    let error: unknown;
    if (failed) {
      status = "failed";
      error = captureException(failure);
      this.runError = error;
    } else {
      status = this.pendingStatus ?? "succeeded";
      error = this.runError;
    }
    this._endedAt = isoNow();
    if (this.startPerf !== null) {
      this._durationMs = Math.round(Math.max(0, performance.now() - this.startPerf) * 1000) / 1000;
    }
    this.status = status;
    const end = this.buildEnd(status, error);
    this._ended = true;
    this.endEventId = this.queue("end", { run_id: this.id, end });
  }

  private queue(op: "create" | "update" | "end", fields: Record<string, unknown>): string {
    const eventId = randomUUID();
    this.client._enqueue({ op, event_id: eventId, ...fields });
    return eventId;
  }

  private ensureOpen(): void {
    if (this._ended) throw new OpenSmithError("Run has already ended");
    if (!this.started) throw new OpenSmithError("Run has not been started yet");
  }

  private buildCreate(): Record<string, unknown> {
    const payload: Record<string, unknown> = {
      id: this.id,
      trace_id: this.traceId,
      parent_run_id: this.parentRunId,
      thread_id: this.threadId,
      name: this.name,
      run_type: this.runType,
      status: "running",
      start_time: this.startIso ?? isoNow(),
      inputs: this.inputs,
      outputs: this.outputs,
      metadata: { ...this.metadata },
      tags: [...this.tags],
      events: this.events.map((event) => ({ ...event, attributes: { ...event.attributes } })),
      source: "sdk",
    };
    if (this.model !== undefined) payload.model = this.model;
    if (this.provider !== undefined) payload.provider = this.provider;
    if (this.hasTokenUsage) payload.token_usage = normalizeTokenUsage(this.tokenUsage);
    return payload;
  }

  private buildEnd(status: RunStatus, error: unknown): Record<string, unknown> {
    const end: Record<string, unknown> = {
      status,
      end_time: this._endedAt ?? isoNow(),
      outputs: this.outputs,
      tags: [...this.tags],
    };
    if (Object.keys(this.metadata).length > 0) end.metadata = { ...this.metadata };
    if (this.hasTokenUsage) end.token_usage = normalizeTokenUsage(this.tokenUsage);
    if (this.events.length > 0) {
      end.events = this.events.map((event) => ({ ...event, attributes: { ...event.attributes } }));
    }
    if (this.model !== undefined) end.model = this.model;
    if (this.provider !== undefined) end.provider = this.provider;
    if (error !== undefined && error !== null) end.error = error;
    return end;
  }

  // -- mutators --------------------------------------------------------------
  /** Replace the inputs snapshot. Sent immediately as an update (end cannot carry inputs). */
  setInputs(inputs: unknown): this {
    this.ensureOpen();
    this.inputs = inputs;
    this.queue("update", { run_id: this.id, patch: { inputs } });
    return this;
  }

  /** Replace the outputs snapshot (sent in the end event). */
  setOutputs(outputs: unknown): this {
    this.ensureOpen();
    this.outputs = outputs;
    return this;
  }

  /** Shallow-merge metadata keys into the run's metadata snapshot. */
  setMetadata(metadata: Record<string, unknown>): this {
    this.ensureOpen();
    Object.assign(this.metadata, validateMetadata(metadata));
    return this;
  }

  /** Add one metadata key, or several via `addMetadata({k: v})`. */
  addMetadata(keyOrValues: string | Record<string, unknown>, value?: unknown): this {
    this.ensureOpen();
    if (isRecord(keyOrValues)) {
      if (value !== undefined) {
        throw new OpenSmithConfigError("addMetadata accepts either an object or a key/value pair");
      }
      Object.assign(this.metadata, validateMetadata(keyOrValues));
      return this;
    }
    if (typeof keyOrValues !== "string" || keyOrValues === "") {
      throw new OpenSmithConfigError("metadata key must be a non-empty string");
    }
    if (arguments.length < 2) {
      throw new OpenSmithConfigError("addMetadata requires a value when a key is given");
    }
    this.metadata[keyOrValues] = value;
    return this;
  }

  /** Replace the tags snapshot. */
  setTags(tags: string[]): this {
    this.ensureOpen();
    this.tags = validateTags(tags);
    return this;
  }

  /** Append tags (de-duplicated). */
  addTags(...tags: string[]): this {
    this.ensureOpen();
    for (const tag of tags) {
      if (typeof tag !== "string") throw new OpenSmithConfigError("tags must be strings");
      if (!this.tags.includes(tag)) this.tags.push(tag);
    }
    return this;
  }

  /**
   * Merge token usage. Accepts camelCase or wire (snake_case) keys; `totalTokens`
   * defaults to input + output when omitted.
   */
  setTokenUsage(usage: TokenUsageInput): this {
    this.ensureOpen();
    const clean = validatePartialTokenUsage(usage);
    Object.assign(this.tokenUsage, clean);
    this.hasTokenUsage = true;
    return this;
  }

  /** Set model/provider. Omit the second argument to keep the existing provider. */
  setModel(model: string | null, provider?: string | null): this {
    this.ensureOpen();
    if (model !== null && typeof model !== "string") {
      throw new OpenSmithConfigError("model must be a string or null");
    }
    this.model = model ?? undefined;
    if (arguments.length >= 2) {
      if (provider !== null && provider !== undefined && typeof provider !== "string") {
        throw new OpenSmithConfigError("provider must be a string or null");
      }
      this.provider = provider ?? undefined;
    }
    return this;
  }

  /** Append an event and stream it immediately via an update op. Returns its event_id. */
  addEvent(name: string, attributes?: Record<string, unknown>, time?: string | Date): string {
    this.ensureOpen();
    const event = normalizeEvent({ name, attributes, time });
    this.events.push(event);
    this.queue("update", { run_id: this.id, patch: { events: [event] } });
    return event.event_id;
  }

  /**
   * Low-level explicit update (escape hatch). Uses wire field names
   * (`outputs`, `token_usage`, ...). Mirrors fields into the local snapshot so
   * the automatic end event does not clobber them.
   */
  update(patch: RunUpdateOptions): string {
    this.ensureOpen();
    if (!isRecord(patch)) throw new OpenSmithConfigError("patch must be an object");
    const clean = validatePatch(patch as Record<string, unknown>);
    if (Object.keys(clean).length === 0) {
      throw new OpenSmithConfigError("update requires at least one field");
    }
    const eventId = this.queue("update", { run_id: this.id, patch: clean });
    if ("name" in clean) this.name = clean.name as string;
    if ("status" in clean && isTerminalStatus(clean.status)) this.pendingStatus = clean.status;
    if ("inputs" in clean) this.inputs = clean.inputs;
    if ("outputs" in clean) this.outputs = clean.outputs;
    if ("metadata" in clean && isRecord(clean.metadata)) Object.assign(this.metadata, clean.metadata);
    if ("tags" in clean) this.tags = [...(clean.tags as string[])];
    if ("events" in clean) this.events.push(...(clean.events as WireEvent[]));
    if ("token_usage" in clean && isRecord(clean.token_usage)) {
      Object.assign(this.tokenUsage, clean.token_usage as Partial<TokenUsage>);
      this.hasTokenUsage = true;
    }
    if ("model" in clean) this.model = (clean.model as string | null) ?? undefined;
    if ("provider" in clean) this.provider = (clean.provider as string | null) ?? undefined;
    if ("error" in clean) this.runError = clean.error;
    return eventId;
  }

  /**
   * Explicitly end the run (e.g. to mark a non-exception failure). Idempotent:
   * returns the end event_id, or null when already ended.
   */
  end(
    status: TerminalStatus = "succeeded",
    options: { outputs?: unknown; error?: unknown } = {},
  ): string | null {
    if (!this.started) throw new OpenSmithError("Run has not been started yet");
    if (this._ended) return null;
    validateStatus(status, true);
    if (Object.prototype.hasOwnProperty.call(options, "outputs") && options.outputs !== undefined) {
      this.outputs = options.outputs;
    }
    if (Object.prototype.hasOwnProperty.call(options, "error") && options.error !== undefined) {
      this.runError = options.error;
    }
    this._endedAt = isoNow();
    if (this.startPerf !== null) {
      this._durationMs = Math.round(Math.max(0, performance.now() - this.startPerf) * 1000) / 1000;
    }
    this.status = status;
    const end = this.buildEnd(status, this.runError);
    this._ended = true;
    this.endEventId = this.queue("end", { run_id: this.id, end });
    return this.endEventId;
  }

  flush(): Promise<void> {
    return this.client.flush();
  }

  /** Submit feedback for this run (flushes pending run events first; see client.feedback). */
  feedback(options?: FeedbackOptions): Promise<FeedbackResponse | null>;
  feedback(
    key?: string | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null>;
  feedback(
    keyOrOptions?: string | FeedbackOptions | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null> {
    return this.client.feedback(this.id, resolveFeedbackArgs(keyOrOptions, score, comment, options));
  }

  /** @internal */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return `Run { id: ${JSON.stringify(this.id)}, name: ${JSON.stringify(this.name)}, runType: ${JSON.stringify(this.runType)}, status: ${JSON.stringify(this.status)} }`;
  }
}

// ---------------------------------------------------------------------------
// Trace
// ---------------------------------------------------------------------------

/** Groups runs under one trace ID and a shared thread ID. */
export class Trace {
  readonly traceId: string;
  readonly threadId: string;
  readonly name: string | undefined;
  private readonly client: OpenSmith;

  /** @internal */
  constructor(client: OpenSmith, options: TraceOptions = {}) {
    this.client = client;
    if (options.name !== undefined && typeof options.name !== "string") {
      throw new OpenSmithConfigError("trace name must be a string");
    }
    this.name = options.name;
    this.traceId = options.traceId !== undefined ? validateTraceId(options.traceId) : newHexId();
    this.threadId = options.threadId !== undefined ? validateThreadId(options.threadId) : randomUUID();
  }

  get id(): string {
    return this.traceId;
  }

  /**
   * Run a nested unit of work attached to this trace. Parent auto-links to the
   * run currently active in this async context (same trace); the thread ID is
   * inherited from the trace unless overridden (`null` = no thread).
   */
  run<T>(options: RunOptions, fn: RunCallback<T>): Promise<T> {
    if (!isRecord(options)) throw new OpenSmithConfigError("run options are required");
    if (options.traceId !== undefined) {
      throw new OpenSmithConfigError("trace.run() does not accept traceId; the trace's ID is always used");
    }
    if (typeof fn !== "function") throw new OpenSmithConfigError("run() requires a callback function");
    let threadId: string | null;
    if (options.threadId === undefined) threadId = this.threadId;
    else threadId = options.threadId === null ? null : validateThreadId(options.threadId);
    let parentRunId: string | null;
    if (options.parentRunId === undefined) {
      const current = this.client._getCurrentRun();
      parentRunId = current !== null && current.traceId === this.traceId && !current.ended ? current.id : null;
    } else {
      parentRunId = options.parentRunId === null ? null : validateRunId(options.parentRunId);
    }
    const run = this.client._makeRun({
      ...options,
      traceId: this.traceId,
      threadId,
      parentRunId,
      trace: this,
    });
    return this.client._executeRun(run, fn);
  }

  flush(): Promise<void> {
    return this.client.flush();
  }

  /** Submit feedback for a run in this trace (delegates to client.feedback). */
  feedback(runId: string, options?: FeedbackOptions): Promise<FeedbackResponse | null>;
  feedback(
    runId: string,
    key?: string | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null>;
  feedback(
    runId: string,
    keyOrOptions?: string | FeedbackOptions | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null> {
    return this.client.feedback(runId, resolveFeedbackArgs(keyOrOptions, score, comment, options));
  }

  /** @internal */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return `Trace { traceId: ${JSON.stringify(this.traceId)}, threadId: ${JSON.stringify(this.threadId)}, name: ${JSON.stringify(this.name)} }`;
  }
}

// ---------------------------------------------------------------------------
// OpenSmith client
// ---------------------------------------------------------------------------

/**
 * OpenSmith ingestion client.
 *
 * @example
 * ```ts
 * const client = new OpenSmith({ baseUrl: "http://localhost:18080", apiKey: "osm_live_..." });
 * await client.trace({ name: "support-turn", threadId: "thread-1" }, async (trace) => {
 *   await trace.run({ name: "support-agent", runType: "agent" }, async (run) => {
 *     run.setInputs({ question: "..." });
 *     run.setOutputs({ answer: "..." });
 *   });
 * });
 * await client.shutdown();
 * ```
 */
export class OpenSmith {
  readonly baseUrl: string;
  readonly enabled: boolean;
  readonly timeoutMs: number;
  readonly batchSize: number;
  readonly flushIntervalMs: number;
  readonly maxBufferSize: number;
  readonly maxRetries: number;
  readonly retryBaseDelayMs: number;
  readonly feedbackNotFoundRetries: number;

  #apiKey: string;
  private readonly onError?: (error: OpenSmithError) => void;

  private readonly traceStorage = new AsyncLocalStorage<Trace | null>();
  private readonly runStorage = new AsyncLocalStorage<Run | null>();

  private readonly queue: Record<string, unknown>[] = [];
  private readonly eventAttempts = new Map<string, number>();
  private readonly _metrics: Metrics = {
    accepted: 0,
    rejected: 0,
    droppedEvents: 0,
    retries: 0,
    batchesSent: 0,
  };
  private _lastError: OpenSmithError | null = null;
  private _closed = false;

  private sendChain: Promise<void> = Promise.resolve();
  private timer: ReturnType<typeof setInterval> | null = null;
  private shutdownPromise: Promise<void> | null = null;

  constructor(options: OpenSmithOptions = {}) {
    const enabled = options.enabled ?? true;
    if (typeof enabled !== "boolean") throw new OpenSmithConfigError("enabled must be a boolean");
    if (options.onError !== undefined && typeof options.onError !== "function") {
      throw new OpenSmithConfigError("onError must be a function or undefined");
    }
    const rawBase = options.baseUrl ?? process.env.OPENSMITH_BASE_URL;
    const rawKey = options.apiKey ?? process.env.OPENSMITH_API_KEY;
    if (enabled) {
      if (typeof rawKey !== "string" || rawKey === "") {
        throw new OpenSmithConfigError(
          "apiKey is required when enabled=true (pass apiKey or set OPENSMITH_API_KEY)",
        );
      }
      if (typeof rawBase !== "string" || rawBase.trim() === "") {
        throw new OpenSmithConfigError(
          "baseUrl is required when enabled=true (pass baseUrl or set OPENSMITH_BASE_URL)",
        );
      }
    }
    this.enabled = enabled;
    this.baseUrl = normalizeBaseUrl(rawBase ?? DEFAULT_BASE_URL);
    this.#apiKey = typeof rawKey === "string" ? rawKey : "";
    this.onError = options.onError;

    const timeoutMs = options.timeoutMs ?? DEFAULTS.timeoutMs;
    if (typeof timeoutMs !== "number" || !Number.isFinite(timeoutMs) || timeoutMs <= 0) {
      throw new OpenSmithConfigError("timeoutMs must be a positive number of milliseconds");
    }
    this.timeoutMs = timeoutMs;

    const batchSize = options.batchSize ?? DEFAULTS.batchSize;
    if (typeof batchSize !== "number" || !Number.isInteger(batchSize) || batchSize < 1) {
      throw new OpenSmithConfigError("batchSize must be an integer >= 1");
    }
    this.batchSize = Math.min(batchSize, DEFAULTS.maxBatchSize);

    const flushIntervalMs = options.flushIntervalMs ?? DEFAULTS.flushIntervalMs;
    if (typeof flushIntervalMs !== "number" || !Number.isFinite(flushIntervalMs) || flushIntervalMs <= 0) {
      throw new OpenSmithConfigError("flushIntervalMs must be a positive number of milliseconds");
    }
    this.flushIntervalMs = flushIntervalMs;

    const maxBufferSize = options.maxBufferSize ?? DEFAULTS.maxBufferSize;
    if (typeof maxBufferSize !== "number" || !Number.isInteger(maxBufferSize) || maxBufferSize < 1) {
      throw new OpenSmithConfigError("maxBufferSize must be an integer >= 1");
    }
    this.maxBufferSize = maxBufferSize;

    const maxRetries = options.maxRetries ?? DEFAULTS.maxRetries;
    if (typeof maxRetries !== "number" || !Number.isInteger(maxRetries) || maxRetries < 0) {
      throw new OpenSmithConfigError("maxRetries must be an integer >= 0");
    }
    this.maxRetries = maxRetries;

    const retryBaseDelayMs = options.retryBaseDelayMs ?? DEFAULTS.retryBaseDelayMs;
    if (typeof retryBaseDelayMs !== "number" || !Number.isFinite(retryBaseDelayMs) || retryBaseDelayMs < 0) {
      throw new OpenSmithConfigError("retryBaseDelayMs must be a non-negative number of milliseconds");
    }
    this.retryBaseDelayMs = retryBaseDelayMs;

    const feedbackNotFoundRetries =
      options.feedbackNotFoundRetries ?? DEFAULTS.feedbackNotFoundRetries;
    if (
      typeof feedbackNotFoundRetries !== "number" ||
      !Number.isInteger(feedbackNotFoundRetries) ||
      feedbackNotFoundRetries < 0
    ) {
      throw new OpenSmithConfigError("feedbackNotFoundRetries must be an integer >= 0");
    }
    this.feedbackNotFoundRetries = feedbackNotFoundRetries;
  }

  // -- introspection ---------------------------------------------------------
  get closed(): boolean {
    return this._closed;
  }

  /** Snapshot of delivery metrics. */
  get metrics(): Metrics {
    return { ...this._metrics };
  }

  get droppedEvents(): number {
    return this._metrics.droppedEvents;
  }

  get pendingEvents(): number {
    return this.queue.length;
  }

  get lastError(): OpenSmithError | null {
    return this._lastError;
  }

  /** @internal */
  [Symbol.for("nodejs.util.inspect.custom")](): string {
    return `OpenSmith { baseUrl: ${JSON.stringify(this.baseUrl)}, apiKey: '***', enabled: ${this.enabled}, batchSize: ${this.batchSize}, flushIntervalMs: ${this.flushIntervalMs}, maxBufferSize: ${this.maxBufferSize}, maxRetries: ${this.maxRetries} }`;
  }

  // -- internal helpers shared with Run/Trace ---------------------------------
  /** @internal */
  _getCurrentTrace(): Trace | null {
    return this.traceStorage.getStore() ?? null;
  }

  /** @internal */
  _getCurrentRun(): Run | null {
    return this.runStorage.getStore() ?? null;
  }

  /** @internal */
  _makeRun(
    options: RunOptions & {
      traceId: string;
      threadId: string | null;
      parentRunId: string | null;
      trace?: Trace | null;
    },
  ): Run {
    if (!isRecord(options)) throw new OpenSmithConfigError("run options are required");
    const runType = validateRunType(options.runType ?? "custom");
    let tokenUsage: Partial<TokenUsage> = {};
    let hasTokenUsage = false;
    if (options.tokenUsage !== undefined) {
      tokenUsage = validatePartialTokenUsage(options.tokenUsage);
      hasTokenUsage = true;
    }
    const init: RunInit = {
      id: options.runId !== undefined ? validateRunId(options.runId) : newHexId(),
      traceId: validateTraceId(options.traceId),
      parentRunId: options.parentRunId === null ? null : validateRunId(options.parentRunId),
      threadId: options.threadId === null ? null : validateThreadId(options.threadId),
      name: validateName(options.name),
      runType,
      inputs: options.inputs === undefined ? {} : options.inputs,
      outputs: options.outputs === undefined ? {} : options.outputs,
      metadata: validateMetadata(options.metadata),
      tags: validateTags(options.tags),
      events: normalizeEvents(options.events),
      model: validateOptionalString(options.model, "model"),
      provider: validateOptionalString(options.provider, "provider"),
      tokenUsage,
      hasTokenUsage,
      startIso: options.startTime !== undefined ? toIso(options.startTime) : null,
      trace: options.trace ?? null,
    };
    return new Run(this, init);
  }

  /** @internal */
  async _executeRun<T>(run: Run, fn: RunCallback<T>): Promise<T> {
    return this.runStorage.run(run, async () => {
      run._start();
      let result: T | undefined;
      let failed = false;
      let failure: unknown;
      try {
        result = await fn(run);
      } catch (err) {
        failed = true;
        failure = err;
      }
      if (!run.ended) run._finalize(failed, failure);
      if (failed) throw failure;
      return result as T;
    });
  }

  /** @internal */
  async sleep(ms: number): Promise<void> {
    if (ms <= 0) return;
    await new Promise<void>((resolve) => {
      setTimeout(resolve, ms);
    });
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    return {
      Authorization: `Bearer ${this.#apiKey}`,
      "Content-Type": "application/json",
      Accept: "application/json",
      "User-Agent": `${SDK_NAME}/${SDK_VERSION}`,
      ...(extra ?? {}),
    };
  }

  private emitError(error: OpenSmithError): void {
    this._lastError = error;
    const callback = this.onError;
    if (!callback) return;
    try {
      const result: unknown = callback(error);
      if (result && typeof (result as PromiseLike<unknown>).then === "function") {
        void Promise.resolve(result).catch(() => {});
      }
    } catch {
      // A misbehaving user callback must not break reporting.
    }
  }

  private backoffDelay(attempt: number): number {
    const exponent = Math.max(0, attempt);
    const base = this.retryBaseDelayMs * 2 ** exponent;
    const capped = Math.min(Number.isFinite(base) ? base : DEFAULTS.maxBackoffMs, DEFAULTS.maxBackoffMs);
    if (capped <= 0) return 0;
    return capped * (0.5 + Math.random() * 0.5);
  }

  // -- public tracing API -----------------------------------------------------
  trace<T>(fn: TraceCallback<T>): Promise<T>;
  trace<T>(options: TraceOptions, fn: TraceCallback<T>): Promise<T>;
  trace<T>(optionsOrFn: TraceOptions | TraceCallback<T>, maybeFn?: TraceCallback<T>): Promise<T> {
    let options: TraceOptions;
    let fn: TraceCallback<T>;
    if (typeof optionsOrFn === "function") {
      options = {};
      fn = optionsOrFn;
    } else {
      options = optionsOrFn ?? {};
      if (typeof maybeFn !== "function") throw new OpenSmithConfigError("trace() requires a callback function");
      fn = maybeFn;
    }
    const trace = new Trace(this, options);
    // Reset the current run for the duration of the trace so an inner trace never
    // parent-links to a run from an outer trace; the outer context is restored after.
    return this.traceStorage.run(trace, () =>
      this.runStorage.run(null, () => Promise.resolve().then(() => fn(trace))),
    );
  }

  run<T>(options: RunOptions, fn: RunCallback<T>): Promise<T> {
    if (!isRecord(options)) throw new OpenSmithConfigError("run options are required");
    if (typeof fn !== "function") throw new OpenSmithConfigError("run() requires a callback function");
    const currentTrace = this._getCurrentTrace();
    const currentRun = this._getCurrentRun();

    let traceId: string;
    if (options.traceId === undefined) {
      traceId = currentTrace?.traceId ?? currentRun?.traceId ?? newHexId();
    } else {
      traceId = validateTraceId(options.traceId);
    }

    let threadId: string | null;
    if (options.threadId === undefined) {
      if (currentRun !== null && currentRun.traceId === traceId) threadId = currentRun.threadId;
      else if (currentTrace !== null && currentTrace.traceId === traceId) threadId = currentTrace.threadId;
      else threadId = randomUUID();
    } else {
      threadId = options.threadId === null ? null : validateThreadId(options.threadId);
    }

    let parentRunId: string | null;
    if (options.parentRunId === undefined) {
      parentRunId =
        currentRun !== null && currentRun.traceId === traceId && !currentRun.ended ? currentRun.id : null;
    } else {
      parentRunId = options.parentRunId === null ? null : validateRunId(options.parentRunId);
    }

    const owningTrace =
      currentTrace !== null && currentTrace.traceId === traceId ? currentTrace : null;
    const run = this._makeRun({ ...options, traceId, threadId, parentRunId, trace: owningTrace });
    return this._executeRun(run, fn);
  }

  // -- explicit lower-level lifecycle methods (queued, ordered) ---------------
  /**
   * Enqueue an explicit `create` event. No context manager or automatic end is
   * installed; call updateRun / endRun / flush. Returns `{id, traceId, threadId, eventId}`.
   */
  createRun(options: CreateRunOptions): RunRef {
    if (!isRecord(options)) throw new OpenSmithConfigError("createRun options are required");
    const name = validateName(options.name);
    const runType = validateRunType(options.runType ?? "custom");
    const status = validateStatus(options.status ?? "running");
    const id = options.runId !== undefined ? validateRunId(options.runId) : newHexId();
    const traceId = options.traceId !== undefined ? validateTraceId(options.traceId) : newHexId();
    const parentRunId =
      options.parentRunId === undefined || options.parentRunId === null
        ? null
        : validateRunId(options.parentRunId);
    let threadId: string | null;
    if (options.threadId === undefined) threadId = randomUUID();
    else if (options.threadId === null) threadId = null;
    else threadId = validateThreadId(options.threadId);
    const startTime = toIso(options.startTime);
    let endTime: string | undefined;
    if (isTerminalStatus(status)) endTime = options.endTime !== undefined ? toIso(options.endTime) : startTime;
    else if (options.endTime !== undefined) endTime = toIso(options.endTime);

    const payload: Record<string, unknown> = {
      id,
      trace_id: traceId,
      parent_run_id: parentRunId,
      thread_id: threadId,
      name,
      run_type: runType,
      status,
      start_time: startTime,
      inputs: options.inputs === undefined ? {} : options.inputs,
      outputs: options.outputs === undefined ? {} : options.outputs,
      metadata: validateMetadata(options.metadata),
      tags: validateTags(options.tags),
      events: normalizeEvents(options.events),
      source: "sdk",
    };
    if (endTime !== undefined) payload.end_time = endTime;
    if (options.error !== undefined && options.error !== null) payload.error = options.error;
    if (options.model !== undefined && options.model !== null) {
      if (typeof options.model !== "string") throw new OpenSmithConfigError("model must be a string");
      payload.model = options.model;
    }
    if (options.provider !== undefined && options.provider !== null) {
      if (typeof options.provider !== "string") throw new OpenSmithConfigError("provider must be a string");
      payload.provider = options.provider;
    }
    if (options.tokenUsage !== undefined) {
      payload.token_usage = normalizeTokenUsage(validatePartialTokenUsage(options.tokenUsage));
    }

    const eventId = randomUUID();
    this._enqueue({ op: "create", event_id: eventId, run: payload });
    return { id, traceId, threadId, eventId };
  }

  /** Enqueue an explicit `update` event with the given wire-level patch. */
  updateRun(runId: string, patch: Record<string, unknown>): UpdateRunRef {
    const rid = validateRunId(runId);
    if (!isRecord(patch)) throw new OpenSmithConfigError("patch must be an object");
    if (Object.keys(patch).length === 0) {
      throw new OpenSmithConfigError("updateRun requires at least one patch field");
    }
    const clean = validatePatch(patch);
    const eventId = randomUUID();
    this._enqueue({ op: "update", event_id: eventId, run_id: rid, patch: clean });
    return { eventId, runId: rid };
  }

  /**
   * Enqueue an explicit `end` event. Accepts either `(runId, "failed", options)`
   * or `(runId, { status: "failed", ... })`.
   */
  endRun(runId: string, statusOrOptions?: TerminalStatus | EndRunOptions, options?: EndRunOptions): EndRunRef {
    const rid = validateRunId(runId);
    let status: TerminalStatus;
    let opts: EndRunOptions;
    if (typeof statusOrOptions === "string") {
      status = validateStatus(statusOrOptions, true) as TerminalStatus;
      opts = options ?? {};
    } else {
      opts = statusOrOptions ?? {};
      status = validateStatus(opts.status ?? "succeeded", true) as TerminalStatus;
    }
    const end: Record<string, unknown> = {
      status,
      end_time: toIso(opts.endTime),
    };
    if (Object.prototype.hasOwnProperty.call(opts, "outputs") && opts.outputs !== undefined) {
      end.outputs = opts.outputs;
    }
    if (Object.prototype.hasOwnProperty.call(opts, "error") && opts.error !== undefined) {
      end.error = opts.error;
    }
    if (opts.metadata !== undefined) end.metadata = validateMetadata(opts.metadata);
    if (opts.tags !== undefined) end.tags = validateTags(opts.tags);
    if (opts.events !== undefined && opts.events.length > 0) end.events = normalizeEvents(opts.events);
    if (opts.model !== undefined && opts.model !== null) {
      if (typeof opts.model !== "string") throw new OpenSmithConfigError("model must be a string");
      end.model = opts.model;
    }
    if (opts.provider !== undefined && opts.provider !== null) {
      if (typeof opts.provider !== "string") throw new OpenSmithConfigError("provider must be a string");
      end.provider = opts.provider;
    }
    if (opts.tokenUsage !== undefined) {
      // Send only the provided keys so the backend's shallow merge keeps prior values.
      end.token_usage = validatePartialTokenUsage(opts.tokenUsage);
    }
    const eventId = randomUUID();
    this._enqueue({ op: "end", event_id: eventId, run_id: rid, end });
    return { eventId, runId: rid, status };
  }

  // -- queueing / background reporting ---------------------------------------
  /** @internal */
  _enqueue(event: Record<string, unknown>): void {
    if (!this.enabled) return;
    if (this._closed) {
      this._metrics.droppedEvents += 1;
      return;
    }
    if (this.queue.length >= this.maxBufferSize) {
      this._metrics.droppedEvents += 1;
      this.emitError(
        new OpenSmithBufferFullError({
          eventId: typeof event.event_id === "string" ? event.event_id : undefined,
          op: typeof event.op === "string" ? event.op : undefined,
          capacity: this.maxBufferSize,
        }),
      );
      return;
    }
    this.queue.push(event);
    if (this.queue.length >= this.batchSize) this.scheduleDrain();
    this.ensureTimer();
  }

  private ensureTimer(): void {
    if (this.timer !== null || !this.enabled || this._closed) return;
    const timer = setInterval(() => {
      if (this.queue.length > 0) this.scheduleDrain();
    }, this.flushIntervalMs);
    timer.unref?.();
    this.timer = timer;
  }

  private scheduleDrain(): void {
    if (this._closed) return;
    void this.enqueueSend(() => this.drainAll()).catch(() => {});
  }

  private enqueueSend<T>(task: () => Promise<T>): Promise<T> {
    const run = this.sendChain.then(task, task);
    this.sendChain = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  /**
   * Synchronously (from the caller's perspective: awaitable) drain buffered
   * events with retry/backoff until empty or terminal. Safe to call
   * concurrently with producers and the background timer; sends are serialized
   * through a promise chain so no event is sent twice.
   */
  flush(): Promise<void> {
    if (!this.enabled) return Promise.resolve();
    return this.enqueueSend(() => this.drainAll());
  }

  /**
   * Flush buffered events, stop the background timer and reject new events.
   * Idempotent: concurrent calls share one promise. After shutdown new events
   * are dropped and counted in droppedEvents; feedback() rejects.
   */
  shutdown(): Promise<void> {
    if (!this.enabled) {
      this._closed = true;
      return Promise.resolve();
    }
    if (this.shutdownPromise !== null) return this.shutdownPromise;
    this.shutdownPromise = (async () => {
      try {
        await this.flush();
      } finally {
        if (this.timer !== null) {
          clearInterval(this.timer);
          this.timer = null;
        }
        this._closed = true;
      }
    })();
    return this.shutdownPromise;
  }

  // -- batch delivery internals -----------------------------------------------
  private async postRaw(
    url: string,
    body: string,
    headers: Record<string, string>,
  ): Promise<{ status: number; retryAfter: string | null; text: string }> {
    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, this.timeoutMs);
    try {
      const res = await fetch(url, { method: "POST", headers, body, signal: controller.signal });
      const text = await res.text();
      return { status: res.status, retryAfter: res.headers.get("retry-after"), text };
    } catch (err) {
      if (timedOut || (err instanceof Error && err.name === "TimeoutError")) {
        throw new OpenSmithTimeoutError(`Request timed out after ${this.timeoutMs}ms`, { cause: err });
      }
      const detail = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
      throw new OpenSmithNetworkError(`Request failed: ${detail}`, { cause: err });
    } finally {
      clearTimeout(timer);
    }
  }

  private parseErrorPayload(
    status: number,
    text: string,
  ): { code?: string; message: string; details: Record<string, unknown> | null } {
    let data: unknown = null;
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
    let code: string | undefined;
    let message: string | undefined;
    let details: Record<string, unknown> | null = null;
    if (isRecord(data) && isRecord(data.error)) {
      details = data.error;
      if (typeof data.error.code === "string" && data.error.code !== "") code = data.error.code;
      if (typeof data.error.message === "string" && data.error.message.trim() !== "") {
        message = data.error.message;
      }
    }
    if (message === undefined) {
      const trimmed = text.trim();
      message = trimmed ? `HTTP ${status}: ${trimmed.slice(0, 300)}` : `HTTP ${status}`;
    }
    return { code, message, details };
  }

  private async postBatch(
    batchId: string,
    events: Record<string, unknown>[],
  ): Promise<Record<string, unknown> | null> {
    let body: string;
    try {
      body = JSON.stringify({ data_format_version: DATA_FORMAT_VERSION, batch_id: batchId, events });
    } catch (err) {
      throw new BatchFailure(
        new OpenSmithSerializationError(
          `Could not serialize batch to JSON: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
          {
            cause: err,
            eventIds: events.map((event) => String(event.event_id ?? "")),
          },
        ),
        false,
      );
    }
    this._metrics.batchesSent += 1;
    let raw: { status: number; retryAfter: string | null; text: string };
    try {
      raw = await this.postRaw(`${this.baseUrl}/runs/batch`, body, this.headers());
    } catch (err) {
      const error =
        err instanceof OpenSmithError
          ? err
          : new OpenSmithNetworkError(`Batch request failed: ${String(err)}`, { cause: err });
      throw new BatchFailure(error, true);
    }
    const { status, retryAfter, text } = raw;
    if (status >= 200 && status < 300) {
      if (text.trim() === "") return null;
      try {
        const parsed: unknown = JSON.parse(text);
        return isRecord(parsed) ? parsed : null;
      } catch {
        return null;
      }
    }
    const parsed = this.parseErrorPayload(status, text);
    const retryable = status === 429 || (status >= 500 && status <= 599);
    const retryAfterMs = retryable ? parseRetryAfterMs(retryAfter) : null;
    throw new BatchFailure(
      new OpenSmithAPIError(parsed.message, {
        statusCode: status,
        code: parsed.code,
        details: parsed.details,
      }),
      retryable,
      retryAfterMs,
    );
  }

  private failBatch(batch: Record<string, unknown>[], failure: BatchFailure, attempt: number): void {
    const eventIds = batch.map((event) => String(event.event_id ?? ""));
    let error: OpenSmithError = failure.error;
    if (failure.retryable) {
      error = new OpenSmithRetryExhaustedError(
        `Batch delivery failed after ${attempt + 1} attempts: ${failure.error.message}`,
        {
          attempts: attempt + 1,
          cause: failure.error instanceof OpenSmithError ? failure.error : undefined,
          eventIds,
        },
      );
    } else if (error instanceof OpenSmithAPIError && error.eventIds.length === 0) {
      error.eventIds = eventIds;
    }
    this._metrics.rejected += batch.length;
    for (const event of batch) this.eventAttempts.delete(String(event.event_id ?? ""));
    this.emitError(error);
  }

  private handleBatchResult(
    batch: Record<string, unknown>[],
    data: Record<string, unknown> | null,
  ): { requeue: Record<string, unknown>[]; delay: number } {
    if (data === null) {
      this._metrics.accepted += batch.length;
      for (const event of batch) this.eventAttempts.delete(String(event.event_id ?? ""));
      return { requeue: [], delay: 0 };
    }
    const acceptedRaw = data.accepted;
    const rejectedRaw = data.rejected;
    if (!Array.isArray(acceptedRaw) && !Array.isArray(rejectedRaw)) {
      this._metrics.accepted += batch.length;
      for (const event of batch) this.eventAttempts.delete(String(event.event_id ?? ""));
      return { requeue: [], delay: 0 };
    }
    const rejectedItems: unknown[] = Array.isArray(rejectedRaw) ? rejectedRaw : [];
    const rejectedByEvent = new Map<string, Record<string, unknown>>();
    for (const item of rejectedItems) {
      if (!isRecord(item)) continue;
      let eventId = typeof item.event_id === "string" && item.event_id !== "" ? item.event_id : undefined;
      const idx = typeof item.index === "number" ? item.index : undefined;
      if (eventId === undefined && idx !== undefined && idx >= 0 && idx < batch.length) {
        eventId = String(batch[idx].event_id ?? "");
      }
      if (eventId === undefined || eventId === "") continue;
      rejectedByEvent.set(eventId, item);
    }

    let acceptedCount = 0;
    const requeue: Record<string, unknown>[] = [];
    const errors: OpenSmithAPIError[] = [];
    let maxRequeueAttempt = 0;

    for (const event of batch) {
      const eventId = String(event.event_id ?? "");
      const item = rejectedByEvent.get(eventId);
      if (item === undefined) {
        // Not listed as rejected -> treated as accepted (accepted list is informational).
        this.eventAttempts.delete(eventId);
        acceptedCount += 1;
        continue;
      }
      const errMap: Record<string, unknown> = isRecord(item.error) ? item.error : {};
      const code = typeof errMap.code === "string" ? errMap.code : undefined;
      const message = typeof errMap.message === "string" ? errMap.message : undefined;
      const field = typeof errMap.field === "string" ? errMap.field : undefined;
      const attempts = this.eventAttempts.get(eventId) ?? 0;
      if (isRetryableEventCode(code) && attempts < this.maxRetries) {
        this.eventAttempts.set(eventId, attempts + 1);
        requeue.push(event);
        maxRequeueAttempt = Math.max(maxRequeueAttempt, attempts + 1);
        continue;
      }
      this.eventAttempts.delete(eventId);
      const details: Record<string, unknown> = { ...errMap };
      if (field !== undefined && details.field === undefined) details.field = field;
      const op = typeof item.op === "string" ? item.op : typeof event.op === "string" ? event.op : undefined;
      let runId: string | undefined;
      if (typeof item.run_id === "string") runId = item.run_id;
      else if (event.op === "create" && isRecord(event.run) && typeof event.run.id === "string") runId = event.run.id;
      else if (typeof event.run_id === "string") runId = event.run_id;
      errors.push(
        new OpenSmithAPIError(message ?? "Event rejected by OpenSmith", {
          statusCode: 202,
          code,
          details: Object.keys(details).length > 0 ? details : null,
          eventId,
          op,
          runId,
          index: typeof item.index === "number" ? item.index : undefined,
          eventIds: [eventId],
        }),
      );
    }

    this._metrics.accepted += acceptedCount;
    this._metrics.rejected += errors.length;
    this._metrics.retries += requeue.length;
    for (const error of errors) this.emitError(error);
    const delay = requeue.length > 0 ? this.backoffDelay(maxRequeueAttempt - 1) : 0;
    return { requeue, delay };
  }

  private async deliverBatch(
    batch: Record<string, unknown>[],
  ): Promise<{ requeue: Record<string, unknown>[]; delay: number }> {
    const batchId = randomUUID();
    let attempt = 0;
    for (;;) {
      let data: Record<string, unknown> | null;
      try {
        data = await this.postBatch(batchId, batch);
      } catch (err) {
        if (err instanceof BatchFailure) {
          if (err.retryable && attempt < this.maxRetries) {
            const delay = err.retryAfterMs ?? this.backoffDelay(attempt);
            this._metrics.retries += 1;
            attempt += 1;
            await this.sleep(delay);
            continue;
          }
          this.failBatch(batch, err, attempt);
          return { requeue: [], delay: 0 };
        }
        const failure = new BatchFailure(
          new OpenSmithError(
            `Unexpected error while sending batch: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
            { cause: err },
          ),
          false,
        );
        this.failBatch(batch, failure, attempt);
        return { requeue: [], delay: 0 };
      }
      try {
        return this.handleBatchResult(batch, data);
      } catch (err) {
        const failure = new BatchFailure(
          new OpenSmithError(
            `Unexpected error while processing batch response: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
            { cause: err },
          ),
          false,
        );
        this.failBatch(batch, failure, attempt);
        return { requeue: [], delay: 0 };
      }
    }
  }

  private async drainAll(): Promise<void> {
    while (this.queue.length > 0) {
      const batch = this.queue.splice(0, this.batchSize);
      let requeue: Record<string, unknown>[] = [];
      let delay = 0;
      try {
        const result = await this.deliverBatch(batch);
        requeue = result.requeue;
        delay = result.delay;
      } catch (err) {
        // Defensive: deliverBatch already handles expected failures.
        this.failBatch(
          batch,
          new BatchFailure(
            new OpenSmithError(
              `Unexpected reporter error: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
              { cause: err },
            ),
            false,
          ),
          0,
        );
      }
      if (requeue.length > 0) {
        this.queue.unshift(...requeue);
        await this.sleep(delay);
      }
    }
  }

  // -- feedback ---------------------------------------------------------------
  /**
   * Submit run feedback via POST /api/v1/feedback (separate from the batch queue).
   *
   * Pending run events are flushed synchronously first. The request carries an
   * idempotency key (auto UUID when omitted, also sent as Idempotency-Key header)
   * and is retried on network errors/timeouts/429/5xx with backoff/jitter and
   * Retry-After. A 404 run_not_found is retried with bounded backoff (worker may
   * not have persisted the run yet). Returns null when disabled; throws typed
   * errors on terminal failure.
   */
  feedback(runId: string, options?: FeedbackOptions): Promise<FeedbackResponse | null>;
  feedback(
    runId: string,
    key?: string | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null>;
  feedback(
    runId: string,
    keyOrOptions?: string | FeedbackOptions | null,
    score?: number | null,
    comment?: string | null,
    options?: FeedbackOptions,
  ): Promise<FeedbackResponse | null> {
    return this.submitFeedback(runId, resolveFeedbackArgs(keyOrOptions, score, comment, options));
  }

  private buildFeedbackPayload(runId: string, opts: FeedbackOptions): { payload: Record<string, unknown>; idempotencyKey: string } {
    if (typeof runId !== "string" || runId === "") {
      throw new OpenSmithConfigError("run_id must be a non-empty string");
    }
    const key = opts.key === undefined || opts.key === null ? FEEDBACK_KEY_DEFAULT : opts.key;
    if (typeof key !== "string" || key.trim() === "") {
      throw new OpenSmithConfigError("feedback key must be a non-empty string");
    }
    const score = opts.score;
    if (score !== undefined && score !== null) {
      if (typeof score !== "number" || !Number.isFinite(score)) {
        throw new OpenSmithConfigError("feedback score must be a finite number or null");
      }
    }
    const comment = opts.comment;
    if (comment !== undefined && comment !== null && typeof comment !== "string") {
      throw new OpenSmithConfigError("feedback comment must be a string or null");
    }
    if ((score === undefined || score === null) && !(typeof comment === "string" && comment.trim() !== "")) {
      throw new OpenSmithConfigError("feedback requires at least one of a numeric score or a non-empty comment");
    }
    const source = opts.source ?? "programmatic";
    if (!(FEEDBACK_SOURCES as readonly string[]).includes(source)) {
      throw new OpenSmithConfigError(`feedback source must be one of ${FEEDBACK_SOURCES.join(", ")}`);
    }
    if (opts.createdByLabel !== undefined && opts.createdByLabel !== null && typeof opts.createdByLabel !== "string") {
      throw new OpenSmithConfigError("createdByLabel must be a string or null");
    }
    if (opts.metadata !== undefined && opts.metadata !== null && !isRecord(opts.metadata)) {
      throw new OpenSmithConfigError("feedback metadata must be an object or null");
    }
    if (
      opts.idempotencyKey !== undefined &&
      opts.idempotencyKey !== null &&
      (typeof opts.idempotencyKey !== "string" || opts.idempotencyKey === "")
    ) {
      throw new OpenSmithConfigError("idempotencyKey must be a non-empty string or null");
    }
    const idempotencyKey = opts.idempotencyKey ?? randomUUID();
    const payload: Record<string, unknown> = {
      run_id: runId,
      key,
      source,
      idempotency_key: idempotencyKey,
    };
    if (score !== undefined && score !== null) payload.score = score;
    if (comment !== undefined && comment !== null) payload.comment = comment;
    if (opts.createdByLabel !== undefined && opts.createdByLabel !== null) {
      payload.created_by_label = opts.createdByLabel;
    }
    if (opts.metadata !== undefined && opts.metadata !== null) {
      payload.metadata = { ...opts.metadata };
    }
    return { payload, idempotencyKey };
  }

  private async submitFeedback(runId: string, opts: FeedbackOptions): Promise<FeedbackResponse | null> {
    const { payload, idempotencyKey } = this.buildFeedbackPayload(runId, opts);
    if (!this.enabled) return null;
    if (this._closed) throw new OpenSmithError("OpenSmith client has been shut down");

    // The backend requires the run to be persisted by its worker; flush our
    // pending create/update/end events before submitting feedback.
    await this.flush();

    let encoded: string;
    try {
      encoded = JSON.stringify(payload);
    } catch (err) {
      throw new OpenSmithSerializationError(
        `Could not serialize feedback payload to JSON: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
        { cause: err },
      );
    }

    const headers = this.headers({ "Idempotency-Key": idempotencyKey });
    const url = `${this.baseUrl}/feedback`;
    let attempt = 0;
    let notFoundAttempts = 0;
    for (;;) {
      let error: OpenSmithError | undefined;
      let retryable = false;
      let retryAfterMs: number | null = null;
      let runNotFound = false;
      try {
        const raw = await this.postRaw(url, encoded, headers);
        if (raw.status >= 200 && raw.status < 300) {
          let data: unknown = {};
          try {
            data = raw.text.trim() === "" ? {} : JSON.parse(raw.text);
          } catch {
            data = {};
          }
          return normalizeFeedbackResponse(data);
        }
        const parsed = this.parseErrorPayload(raw.status, raw.text);
        error = new OpenSmithAPIError(parsed.message, {
          statusCode: raw.status,
          code: parsed.code,
          details: parsed.details,
        });
        retryable = raw.status === 429 || (raw.status >= 500 && raw.status <= 599);
        if (retryable) retryAfterMs = parseRetryAfterMs(raw.retryAfter);
        runNotFound = raw.status === 404 && parsed.code === "run_not_found";
      } catch (err) {
        if (err instanceof OpenSmithError) {
          error = err;
          retryable = err instanceof OpenSmithTimeoutError || err instanceof OpenSmithNetworkError;
        } else {
          error = new OpenSmithNetworkError(
            `Feedback request failed: ${err instanceof Error ? `${err.name}: ${err.message}` : String(err)}`,
            { cause: err },
          );
          retryable = true;
        }
      }

      if (error === undefined) {
        error = new OpenSmithError("Feedback request failed");
      }
      // Eventual consistency: 404 run_not_found means the worker has not persisted
      // the run yet. Bounded retries with the same idempotency key.
      if (runNotFound && notFoundAttempts < this.feedbackNotFoundRetries) {
        const delay = this.backoffDelay(notFoundAttempts);
        this._metrics.retries += 1;
        notFoundAttempts += 1;
        await this.sleep(delay);
        continue;
      }
      if (retryable && attempt < this.maxRetries) {
        const delay = retryAfterMs ?? this.backoffDelay(attempt);
        this._metrics.retries += 1;
        attempt += 1;
        await this.sleep(delay);
        continue;
      }
      if (retryable) {
        throw new OpenSmithRetryExhaustedError(
          `Feedback request failed after ${attempt + 1} attempts: ${error.message}`,
          { attempts: attempt + 1, cause: error },
        );
      }
      throw error;
    }
  }
}
