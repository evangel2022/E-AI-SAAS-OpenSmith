/**
 * Typed SDK errors. None of them include the API key, request headers or raw
 * request bodies; server error messages are truncated.
 */

const MAX_MESSAGE_CHARS = 500;

function trimMessage(message: string): string {
  const text = String(message);
  return text.length <= MAX_MESSAGE_CHARS ? text : `${text.slice(0, MAX_MESSAGE_CHARS - 1)}…`;
}

export interface OpenSmithErrorOptions {
  code?: string;
  statusCode?: number;
  cause?: unknown;
  details?: Record<string, unknown> | null;
  eventId?: string;
  op?: string;
  runId?: string;
  index?: number;
  eventIds?: string[];
}

export class OpenSmithError extends Error {
  code?: string;
  statusCode?: number;
  override cause?: unknown;
  details?: Record<string, unknown> | null;
  eventId?: string;
  op?: string;
  runId?: string;
  index?: number;
  eventIds: string[];

  constructor(message: string, options: OpenSmithErrorOptions = {}) {
    super(trimMessage(message));
    this.name = new.target.name;
    this.code = options.code;
    this.statusCode = options.statusCode;
    this.cause = options.cause;
    this.details = options.details;
    this.eventId = options.eventId;
    this.op = options.op;
    this.runId = options.runId;
    this.index = options.index;
    this.eventIds = options.eventIds ? [...options.eventIds] : [];
    Object.setPrototypeOf(this, new.target.prototype);
  }

  override toString(): string {
    const meta: string[] = [];
    if (this.statusCode !== undefined) meta.push(`status=${this.statusCode}`);
    if (this.code) meta.push(`code=${this.code}`);
    return meta.length ? `${this.message} (${meta.join(", ")})` : this.message;
  }
}

export class OpenSmithConfigError extends OpenSmithError {
  constructor(message: string) {
    super(message, { code: "config_error" });
    this.name = "OpenSmithConfigError";
  }
}

export class OpenSmithAPIError extends OpenSmithError {
  constructor(message: string, options: OpenSmithErrorOptions = {}) {
    super(message, options);
    this.name = "OpenSmithAPIError";
  }
}

export class OpenSmithNetworkError extends OpenSmithError {
  constructor(message: string, options: { cause?: unknown } = {}) {
    super(message, { code: "network_error", cause: options.cause });
    this.name = "OpenSmithNetworkError";
  }
}

export class OpenSmithTimeoutError extends OpenSmithNetworkError {
  constructor(message = "Request timed out", options: { cause?: unknown } = {}) {
    super(message, options);
    this.name = "OpenSmithTimeoutError";
    this.code = "timeout";
  }
}

export class OpenSmithRetryExhaustedError extends OpenSmithError {
  attempts: number;
  lastError?: OpenSmithError;

  constructor(
    message: string,
    options: { attempts: number; cause?: OpenSmithError; eventIds?: string[] },
  ) {
    super(message, {
      code: "retries_exhausted",
      cause: options.cause,
      eventIds: options.eventIds,
    });
    this.name = "OpenSmithRetryExhaustedError";
    this.attempts = options.attempts;
    this.lastError = options.cause;
  }
}

export class OpenSmithBufferFullError extends OpenSmithError {
  capacity?: number;

  constructor(options: { eventId?: string; op?: string; capacity?: number } = {}) {
    const message =
      options.capacity !== undefined
        ? `OpenSmith buffer is full (capacity ${options.capacity}); a new event was dropped`
        : "OpenSmith buffer is full; a new event was dropped";
    super(message, { code: "buffer_full", eventId: options.eventId, op: options.op });
    this.name = "OpenSmithBufferFullError";
    this.capacity = options.capacity;
  }
}

export class OpenSmithSerializationError extends OpenSmithError {
  constructor(message: string, options: { cause?: unknown; eventIds?: string[] } = {}) {
    super(message, {
      code: "serialization_error",
      cause: options.cause,
      eventIds: options.eventIds,
    });
    this.name = "OpenSmithSerializationError";
  }
}

export function isOpenSmithError(value: unknown): value is OpenSmithError {
  return value instanceof OpenSmithError;
}
