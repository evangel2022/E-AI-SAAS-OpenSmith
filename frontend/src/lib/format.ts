import type { CostEstimate, TokenUsage } from './types';

const numberFormatter = new Intl.NumberFormat('en-US');
const compactFormatter = new Intl.NumberFormat('en-US', {
  notation: 'compact',
  maximumFractionDigits: 1,
});

export const EMPTY_VALUE = '—';

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return EMPTY_VALUE;
  return numberFormatter.format(value);
}

export function formatCompact(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return EMPTY_VALUE;
  if (Math.abs(value) < 1000) return numberFormatter.format(value);
  return compactFormatter.format(value);
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return EMPTY_VALUE;
  // The API returns a 0..1 ratio for success_rate / error_rate.
  return `${(value * 100).toFixed(digits)}%`;
}

/** USD estimate formatting with enough precision for sub-cent LLM costs. */
export function formatCost(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return EMPTY_VALUE;
  if (value === 0) return '$0.00';
  const abs = Math.abs(value);
  let digits: number;
  if (abs < 0.01) digits = 6;
  else if (abs < 1) digits = 4;
  else digits = 2;
  return `$${value.toFixed(digits)}`;
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return EMPTY_VALUE;
  if (ms < 0) return EMPTY_VALUE;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) {
    const seconds = ms / 1000;
    return `${seconds.toFixed(seconds < 10 ? 2 : 1)} s`;
  }
  if (ms < 3_600_000) {
    const minutes = Math.floor(ms / 60_000);
    const seconds = Math.round((ms % 60_000) / 1000);
    return `${minutes}m ${seconds}s`;
  }
  const hours = Math.floor(ms / 3_600_000);
  const minutes = Math.round((ms % 3_600_000) / 60_000);
  return `${hours}h ${minutes}m`;
}

export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return EMPTY_VALUE;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(2)} s`;
}

const dateTimeFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

const dateFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
});

const timeFormatter = new Intl.DateTimeFormat('en-US', {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

const shortDateFormatter = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
});

const axisTimeFormatter = new Intl.DateTimeFormat('en-US', {
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

export function parseDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatDateTime(value: string | null | undefined): string {
  const d = parseDate(value);
  if (!d) return EMPTY_VALUE;
  return dateTimeFormatter.format(d);
}

export function formatDate(value: string | null | undefined): string {
  const d = parseDate(value);
  if (!d) return EMPTY_VALUE;
  return dateFormatter.format(d);
}

export function formatTime(value: string | null | undefined): string {
  const d = parseDate(value);
  if (!d) return EMPTY_VALUE;
  return timeFormatter.format(d);
}

export function formatShortDateTime(value: string | null | undefined): string {
  const d = parseDate(value);
  if (!d) return EMPTY_VALUE;
  return `${shortDateFormatter.format(d)}, ${axisTimeFormatter.format(d)}`;
}

export function formatBucketLabel(value: string, bucket: string | undefined, now = new Date()): string {
  const d = parseDate(value);
  if (!d) return value;
  if (bucket === 'hour' || bucket === 'minute' || bucket === '5m' || bucket === '15m') {
    return axisTimeFormatter.format(d);
  }
  if (bucket === 'week' || bucket === 'month') return shortDateFormatter.format(d);
  // For day buckets: show time when the window is within ~48h.
  if (now.getTime() - d.getTime() < 48 * 3_600_000) return axisTimeFormatter.format(d);
  return shortDateFormatter.format(d);
}

export function formatRelative(value: string | null | undefined, nowMs = Date.now()): string {
  const d = parseDate(value);
  if (!d) return EMPTY_VALUE;
  const diff = nowMs - d.getTime();
  if (diff < 0) {
    const ahead = Math.abs(diff);
    if (ahead < 60_000) return 'in a moment';
    if (ahead < 3_600_000) return `in ${Math.round(ahead / 60_000)}m`;
    if (ahead < 86_400_000) return `in ${Math.round(ahead / 3_600_000)}h`;
    return formatShortDateTime(value);
  }
  if (diff < 45_000) return 'just now';
  if (diff < 3_600_000) return `${Math.max(1, Math.round(diff / 60_000))}m ago`;
  if (diff < 86_400_000) return `${Math.round(diff / 3_600_000)}h ago`;
  if (diff < 7 * 86_400_000) return `${Math.round(diff / 86_400_000)}d ago`;
  return formatDate(value);
}

/** Human label for a latency histogram bucket. */
export function formatLatencyBucket(leMs: number | null): string {
  if (leMs === null) return '> 30s';
  if (leMs >= 1000) return `≤ ${leMs / 1000}s`;
  return `≤ ${leMs}ms`;
}

/** "4f6c9a12…c3d9" — compact but still recognizable. */
export function shortId(id: string | null | undefined, head = 8, tail = 4): string {
  if (!id) return EMPTY_VALUE;
  if (id.length <= head + tail + 1) return id;
  return `${id.slice(0, head)}…${id.slice(-tail)}`;
}

export function pluralize(count: number, singular: string, plural?: string): string {
  return `${formatNumber(count)} ${count === 1 ? singular : (plural ?? `${singular}s`)}`;
}

export function normalizeTokenUsage(usage: Partial<TokenUsage> | null | undefined): TokenUsage {
  const input = usage?.input_tokens ?? 0;
  const output = usage?.output_tokens ?? 0;
  return {
    input_tokens: input,
    output_tokens: output,
    total_tokens: usage?.total_tokens ?? input + output,
    cached_tokens: usage?.cached_tokens ?? 0,
    reasoning_tokens: usage?.reasoning_tokens ?? 0,
  };
}

export function sumTokenUsage(runs: { token_usage?: TokenUsage | null }[]): TokenUsage {
  return runs.reduce<TokenUsage>((acc, run) => {
    const u = normalizeTokenUsage(run.token_usage);
    return {
      input_tokens: acc.input_tokens + u.input_tokens,
      output_tokens: acc.output_tokens + u.output_tokens,
      total_tokens: acc.total_tokens + u.total_tokens,
      cached_tokens: acc.cached_tokens + u.cached_tokens,
      reasoning_tokens: acc.reasoning_tokens + u.reasoning_tokens,
    };
  }, { ...EMPTY_VALUE_USAGE });
}

const EMPTY_VALUE_USAGE: TokenUsage = {
  input_tokens: 0,
  output_tokens: 0,
  total_tokens: 0,
  cached_tokens: 0,
  reasoning_tokens: 0,
};

export interface CostRollup {
  total: number;
  priced: number;
  unpriced: number;
  notApplicable: number;
}

export function rollupCost(costs: (CostEstimate | null | undefined)[]): CostRollup {
  const rollup: CostRollup = { total: 0, priced: 0, unpriced: 0, notApplicable: 0 };
  for (const cost of costs) {
    if (!cost) continue;
    if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') {
      rollup.total += cost.estimated_cost;
      rollup.priced += 1;
    } else if (cost.status === 'unpriced') {
      rollup.unpriced += 1;
    } else if (cost.status === 'not_applicable') {
      rollup.notApplicable += 1;
    }
  }
  return rollup;
}

/** Compact status/format label helpers. */
export function humanize(value: string | null | undefined): string {
  if (!value) return EMPTY_VALUE;
  return value
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function isEmptyValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object') return Object.keys(value as Record<string, unknown>).length === 0;
  return false;
}

export function toIsoOrUndefined(value: string): string | undefined {
  if (!value) return undefined;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? undefined : d.toISOString();
}
