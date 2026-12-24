/**
 * OpenSmith TypeScript/Node.js SDK — public entry point.
 *
 * @example
 * ```ts
 * import { OpenSmith } from "opensmith-sdk";
 *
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

export {
  OpenSmith,
  Run,
  Trace,
} from "./client.js";

export {
  OpenSmithAPIError,
  OpenSmithBufferFullError,
  OpenSmithConfigError,
  OpenSmithError,
  OpenSmithNetworkError,
  OpenSmithRetryExhaustedError,
  OpenSmithSerializationError,
  OpenSmithTimeoutError,
  isOpenSmithError,
} from "./errors.js";

export {
  ALL_STATUSES,
  DATA_FORMAT_VERSION,
  DEFAULTS,
  FEEDBACK_SOURCES,
  RETRYABLE_EVENT_CODES,
  RUN_TYPES,
  SDK_NAME,
  SDK_VERSION,
  TERMINAL_STATUSES,
  TOKEN_FIELDS,
} from "./constants.js";

export type {
  CreateRunOptions,
  EndRunOptions,
  EndRunRef,
  EventInput,
  FeedbackOptions,
  FeedbackRecord,
  FeedbackResponse,
  FeedbackSource,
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
