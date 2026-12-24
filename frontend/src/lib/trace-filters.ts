/** URL <-> Trace Explorer filter mapping. Keeps the explorer linkable and back-button friendly. */

export const TRACE_RANGES = [
  { value: 'any', label: 'Any time' },
  { value: '1h', label: 'Last hour' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '30d', label: 'Last 30 days' },
  { value: 'custom', label: 'Custom range' },
] as const;

export type TraceRange = (typeof TRACE_RANGES)[number]['value'];

export const PAGE_SIZE_OPTIONS = [25, 50, 100];

export interface TraceFilterState {
  q: string;
  status: string;
  runType: string;
  model: string;
  thread: string;
  range: TraceRange;
  from: string;
  to: string;
  page: number;
  pageSize: number;
}

export const DEFAULT_TRACE_FILTERS: TraceFilterState = {
  q: '',
  status: '',
  runType: '',
  model: '',
  thread: '',
  range: 'any',
  from: '',
  to: '',
  page: 1,
  pageSize: 25,
};

const TRACE_STATUS_VALUES = ['running', 'succeeded', 'failed', 'cancelled', 'interrupted'];
const RUN_TYPE_VALUES = ['llm', 'tool', 'agent', 'chain', 'retriever', 'embedding', 'reranker', 'custom'];

function oneOf<T extends string>(value: string | null, allowed: readonly T[], fallback: T): T {
  return value && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

export function parseTraceFilters(search: URLSearchParams): TraceFilterState {
  const pageRaw = Number(search.get('page'));
  const sizeRaw = Number(search.get('page_size'));
  const page = Number.isFinite(pageRaw) && pageRaw >= 1 ? Math.floor(pageRaw) : 1;
  const pageSize = PAGE_SIZE_OPTIONS.includes(sizeRaw) ? sizeRaw : DEFAULT_TRACE_FILTERS.pageSize;
  return {
    // URL parameter is `search` (matches the API query parameter name and
    // shareable links); the internal field stays `q` for brevity.
    q: search.get('search') ?? '',
    status: oneOf(search.get('status'), TRACE_STATUS_VALUES, ''),
    runType: oneOf(search.get('type'), RUN_TYPE_VALUES, ''),
    model: search.get('model') ?? '',
    thread: search.get('thread') ?? '',
    range: oneOf(search.get('range'), TRACE_RANGES.map((r) => r.value), 'any'),
    from: search.get('from') ?? '',
    to: search.get('to') ?? '',
    page,
    pageSize,
  };
}

/** Serialize non-default filters so URLs stay clean and copy-pasteable. */
export function serializeTraceFilters(filters: TraceFilterState): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.q.trim()) params.set('search', filters.q.trim());
  if (filters.status) params.set('status', filters.status);
  if (filters.runType) params.set('type', filters.runType);
  if (filters.model.trim()) params.set('model', filters.model.trim());
  if (filters.thread.trim()) params.set('thread', filters.thread.trim());
  if (filters.range !== 'any') params.set('range', filters.range);
  if (filters.range === 'custom') {
    if (filters.from) params.set('from', filters.from);
    if (filters.to) params.set('to', filters.to);
  }
  if (filters.page > 1) params.set('page', String(filters.page));
  if (filters.pageSize !== DEFAULT_TRACE_FILTERS.pageSize) params.set('page_size', String(filters.pageSize));
  return params;
}

export function isDefaultTraceFilters(filters: TraceFilterState): boolean {
  return serializeTraceFilters(filters).toString() === '';
}

/** Resolve preset/custom range to inclusive ISO bounds. */
export function resolveTraceTimeBounds(
  range: TraceRange,
  fromLocal: string,
  toLocal: string,
  nowMs = Date.now(),
): { from?: string; to?: string } {
  if (range === 'custom') {
    const from = fromLocal ? new Date(fromLocal) : null;
    const to = toLocal ? new Date(toLocal) : null;
    return {
      from: from && !Number.isNaN(from.getTime()) ? from.toISOString() : undefined,
      to: to && !Number.isNaN(to.getTime()) ? to.toISOString() : undefined,
    };
  }
  if (range === 'any') return {};
  const hours: Record<string, number> = { '1h': 1, '24h': 24, '7d': 24 * 7, '30d': 24 * 30 };
  const span = hours[range];
  if (!span) return {};
  return { from: new Date(nowMs - span * 3_600_000).toISOString() };
}

export interface TraceQueryParams extends Record<string, string | number | undefined> {
  project_id?: string;
  search?: string;
  status?: string;
  run_type?: string;
  model?: string;
  thread_id?: string;
  from?: string;
  to?: string;
  page: number;
  page_size: number;
}

export function buildTraceQueryParams(
  filters: TraceFilterState,
  projectId: string | undefined,
  nowMs = Date.now(),
): TraceQueryParams {
  const bounds = resolveTraceTimeBounds(filters.range, filters.from, filters.to, nowMs);
  const params: TraceQueryParams = {
    project_id: projectId,
    search: filters.q.trim() || undefined,
    status: filters.status || undefined,
    run_type: filters.runType || undefined,
    model: filters.model.trim() || undefined,
    thread_id: filters.thread.trim() || undefined,
    from: bounds.from,
    to: bounds.to,
    page: filters.page,
    page_size: filters.pageSize,
  };
  return params;
}

/** Count of active filters (used for the "Reset" affordance and mobile badge). */
export function activeFilterCount(filters: TraceFilterState): number {
  let count = 0;
  if (filters.q.trim()) count += 1;
  if (filters.status) count += 1;
  if (filters.runType) count += 1;
  if (filters.model.trim()) count += 1;
  if (filters.thread.trim()) count += 1;
  if (filters.range !== 'any') count += 1;
  return count;
}

export function rangeLabel(value: TraceRange): string {
  return TRACE_RANGES.find((r) => r.value === value)?.label ?? 'Any time';
}
