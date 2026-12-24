import * as React from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowUpRight, FilterX, Loader2, RefreshCw, Search, SlidersHorizontal, Waypoints, X } from 'lucide-react';
import { api, getErrorMessage } from '@/lib/api';
import {
  formatCompact,
  formatCost,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatRelative,
  shortId,
} from '@/lib/format';
import { normalizePagination, normalizeTrace } from '@/lib/normalize';
import { tracePath, threadPath } from '@/lib/links';
import {
  PAGE_SIZE_OPTIONS,
  TRACE_RANGES,
  activeFilterCount,
  buildTraceQueryParams,
  isDefaultTraceFilters,
  parseTraceFilters,
  serializeTraceFilters,
  type TraceFilterState,
  type TraceRange,
} from '@/lib/trace-filters';
import type { TraceSummary } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDebouncedValue, useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useProjects } from '@/context/projects';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Input, Select } from '@/components/ui/input';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { Pagination } from '@/components/ui/pagination';
import { EmptyState, ErrorState, InlineError, TableSkeleton } from '@/components/ui/states';
import { cn } from '@/lib/cn';

const STATUS_OPTIONS = [
  { value: '', label: 'All statuses' },
  { value: 'succeeded', label: 'Succeeded' },
  { value: 'failed', label: 'Failed' },
  { value: 'running', label: 'Running' },
  { value: 'cancelled', label: 'Cancelled' },
  { value: 'interrupted', label: 'Interrupted' },
];

const RUN_TYPE_OPTIONS = [
  { value: '', label: 'All run types' },
  { value: 'llm', label: 'LLM' },
  { value: 'tool', label: 'Tool' },
  { value: 'agent', label: 'Agent' },
  { value: 'chain', label: 'Chain' },
  { value: 'retriever', label: 'Retriever' },
  { value: 'embedding', label: 'Embedding' },
  { value: 'reranker', label: 'Reranker' },
  { value: 'custom', label: 'Custom' },
];

function traceCostLabel(trace: TraceSummary): string {
  const cost = trace.cost_estimate;
  if (!cost) return '—';
  if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') return formatCost(cost.estimated_cost);
  if (cost.status === 'unpriced') return 'unpriced';
  return '—';
}

function TraceRow({ trace, projectId, onOpen }: { trace: TraceSummary; projectId: string | undefined; onOpen: (trace: TraceSummary) => void }) {
  const pid = trace.project_id || projectId;
  const href = tracePath(pid, trace.id);
  const models = trace.models ?? [];
  return (
    <tr
      data-testid="trace-row"
      data-trace-id={trace.id}
      data-status={trace.status}
      onClick={(event) => {
        if ((event.target as HTMLElement).closest('a,button')) return;
        onOpen(trace);
      }}
      className="group cursor-pointer transition-colors hover:bg-surface-2/55"
    >
      <td className="px-4 py-3 sm:px-5">
        <div className="flex items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2 text-accent">
            <Waypoints aria-hidden="true" className="h-3 w-3" />
          </span>
          <div className="min-w-0">
            <Link
              to={href}
              onClick={(e) => e.stopPropagation()}
              className="block max-w-[320px] truncate text-[13px] font-medium text-ink transition-colors group-hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
              title={trace.name}
              data-testid="trace-link"
            >
              {trace.name}
            </Link>
            <span className="mt-0.5 block font-mono text-[10px] leading-tight text-faint" title={trace.id}>
              {shortId(trace.id, 10, 6)}
            </span>
            <span className="mt-0.5 block truncate text-[10px] text-faint/80 lg:hidden">
              {trace.root_run_id ? `root ${shortId(trace.root_run_id, 6, 4)}` : 'no root run'}
            </span>
          </div>
        </div>
      </td>
      <td className="px-3 py-3">
        <StatusBadge status={trace.status} />
      </td>
      <td className="hidden px-3 py-3 xl:table-cell">
        <span className="whitespace-nowrap font-mono text-[11px] text-muted" title={trace.root_run_id ?? undefined}>
          {trace.root_run_id ? shortId(trace.root_run_id, 8, 4) : '—'}
        </span>
      </td>
      <td className="hidden px-3 py-3 md:table-cell">
        {models.length === 0 ? (
          <span className="text-xs text-faint">—</span>
        ) : (
          <div className="flex max-w-[190px] flex-wrap gap-1">
            {models.slice(0, 2).map((model) => (
              <span
                key={model}
                className="max-w-[130px] truncate rounded-md border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-muted"
                title={model}
              >
                {model}
              </span>
            ))}
            {models.length > 2 && (
              <span className="rounded-md border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-faint" title={models.slice(2).join(', ')}>
                +{models.length - 2}
              </span>
            )}
          </div>
        )}
      </td>
      <td className="hidden px-3 py-3 text-right sm:table-cell">
        <span className="inline-flex items-center gap-1 text-xs tabular text-muted">
          {formatNumber(trace.run_count)}
          {trace.run_types && trace.run_types.length > 0 && (
            <span className="hidden text-[10px] text-faint 2xl:inline">· {trace.run_types.slice(0, 2).join(', ')}</span>
          )}
        </span>
      </td>
      <td className="whitespace-nowrap px-3 py-3 text-right text-xs tabular text-muted" title={trace.duration_ms !== null ? `${trace.duration_ms} ms` : undefined}>
        {formatDuration(trace.duration_ms)}
      </td>
      <td className="hidden whitespace-nowrap px-3 py-3 text-right text-xs tabular text-muted lg:table-cell">
        {trace.token_usage ? formatCompact(trace.token_usage.total_tokens) : '—'}
      </td>
      <td
        className={cn(
          'whitespace-nowrap px-3 py-3 text-right text-xs tabular',
          trace.cost_estimate?.status === 'unpriced' ? 'text-warning' : 'text-muted',
        )}
        title={trace.cost_estimate?.reason ?? trace.cost_estimate?.basis ?? undefined}
      >
        {traceCostLabel(trace)}
      </td>
      <td className="hidden whitespace-nowrap px-3 py-3 text-right text-xs text-muted sm:table-cell" title={formatDateTime(trace.start_time)}>
        {trace.start_time ? formatRelative(trace.start_time) : '—'}
      </td>
      <td className="hidden px-3 py-3 xl:table-cell">
        {trace.thread_id ? (
          <Link
            to={threadPath(pid, trace.thread_id)}
            onClick={(e) => e.stopPropagation()}
            className="inline-flex max-w-[120px] items-center gap-1 truncate font-mono text-[11px] text-muted transition-colors hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
            title={`Thread ${trace.thread_id}`}
          >
            {shortId(trace.thread_id, 8, 4)}
            <ArrowUpRight aria-hidden="true" className="h-3 w-3 shrink-0" />
          </Link>
        ) : (
          <span className="text-xs text-faint">—</span>
        )}
      </td>
      <td className="hidden px-3 py-3 pr-4 text-right sm:table-cell sm:pr-5">
        <Link
          to={href}
          onClick={(e) => e.stopPropagation()}
          aria-label={`Open trace ${trace.name}`}
          className="inline-flex h-7 w-7 items-center justify-center rounded-md text-faint transition-colors hover:bg-surface-3 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          <ArrowUpRight aria-hidden="true" className="h-3.5 w-3.5" />
        </Link>
      </td>
    </tr>
  );
}

export default function TracesPage() {
  useDocumentTitle('Trace explorer');
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const { projects, selectedId, setSelectedId } = useProjects();

  const filters = React.useMemo(() => parseTraceFilters(searchParams), [searchParams]);
  const filtersRef = React.useRef(filters);
  filtersRef.current = filters;

  const [searchInput, setSearchInput] = React.useState(filters.q);
  const [modelInput, setModelInput] = React.useState(filters.model);
  const [threadInput, setThreadInput] = React.useState(filters.thread);

  // Keep local inputs in sync with URL changes (back/forward, reset, deep links).
  React.useEffect(() => {
    setSearchInput(filters.q);
  }, [filters.q]);
  React.useEffect(() => {
    setModelInput(filters.model);
  }, [filters.model]);
  React.useEffect(() => {
    setThreadInput(filters.thread);
  }, [filters.thread]);

  const debouncedQ = useDebouncedValue(searchInput, 300);
  const debouncedModel = useDebouncedValue(modelInput, 450);
  const debouncedThread = useDebouncedValue(threadInput, 450);

  const commit = React.useCallback(
    (patch: Partial<TraceFilterState>, options: { replace?: boolean } = {}) => {
      const current = filtersRef.current;
      const next: TraceFilterState = { ...current, ...patch };
      if (patch.page === undefined) next.page = 1;
      setSearchParams(serializeTraceFilters(next), { replace: options.replace ?? true });
    },
    [setSearchParams],
  );

  // Commit text inputs only once the debounce has settled AND still matches the
  // visible input. This prevents a URL-driven reset / back-navigation from being
  // overwritten by a stale pending debounce, and avoids committing mid-typing.
  React.useEffect(() => {
    const current = filtersRef.current;
    const patch: Partial<TraceFilterState> = {};
    if (debouncedQ === searchInput && debouncedQ.trim() !== current.q) patch.q = debouncedQ;
    if (debouncedModel === modelInput && debouncedModel.trim() !== current.model.trim()) patch.model = debouncedModel;
    if (debouncedThread === threadInput && debouncedThread.trim() !== current.thread.trim()) patch.thread = debouncedThread;
    if (Object.keys(patch).length === 0) return;
    commit({ ...patch, page: 1 }, { replace: true });
  }, [debouncedQ, debouncedModel, debouncedThread, searchInput, modelInput, threadInput, commit]);

  // Deep link from a project card: `/traces?project=<id>` selects the project scope once.
  const projectParam = searchParams.get('project');
  React.useEffect(() => {
    if (!projectParam || projects.length === 0) return;
    if (projects.some((p) => p.id === projectParam) && selectedId !== projectParam) {
      setSelectedId(projectParam);
    }
    const next = new URLSearchParams(searchParams);
    next.delete('project');
    setSearchParams(next, { replace: true });
  }, [projectParam, projects, selectedId, searchParams, setSearchParams, setSelectedId]);

  const projectId = selectedId === 'all' ? undefined : selectedId;
  // The query key must NOT contain the moving `from` timestamp of a relative
  // range (1h/24h/7d/30d): it is recomputed on every render, which would make
  // the key change after each fetch and cause an endless refetch loop. Preset
  // ranges key on `range`; the loader resolves fresh bounds when it runs.
  // Custom ranges use fixed local datetime strings, so they stay deterministic.
  const keyParams: Record<string, string | number | undefined> = {
    project_id: projectId,
    search: filters.q.trim() || undefined,
    status: filters.status || undefined,
    run_type: filters.runType || undefined,
    model: filters.model.trim() || undefined,
    thread_id: filters.thread.trim() || undefined,
    range: filters.range,
    from: filters.range === 'custom' ? filters.from : undefined,
    to: filters.range === 'custom' ? filters.to : undefined,
    page: filters.page,
    page_size: filters.pageSize,
  };
  const queryKey = `traces:${selectedId}:${JSON.stringify(keyParams)}`;

  const query = useApiQuery(queryKey, (signal) => {
    const queryParams = buildTraceQueryParams(filters, projectId);
    return api
      .get<unknown>('/traces', { query: queryParams, signal })
      .then((raw) => normalizePagination(raw, (item) => normalizeTrace(item, projectId), filters.page, filters.pageSize));
  });
  const data = query.data;
  const activeCount = activeFilterCount(filters);
  const isDefault = isDefaultTraceFilters(filters);
  const typing = searchInput !== filters.q || modelInput !== filters.model || threadInput !== filters.thread;

  const handleRangeChange = (next: TraceRange) => {
    if (next === 'custom') {
      commit({ range: 'custom' });
    } else {
      commit({ range: next, from: '', to: '' });
    }
  };

  const handleReset = () => {
    setSearchInput('');
    setModelInput('');
    setThreadInput('');
    setSearchParams(new URLSearchParams(), { replace: true });
  };

  const openTrace = (trace: TraceSummary) => {
    navigate(tracePath(trace.project_id || projectId, trace.id));
  };

  return (
    <div>
      <PageHeader
        title="Trace explorer"
        description="Search and filter every trace in scope. Click a row to inspect its run tree, payloads, usage and feedback."
        actions={
          <>
            <Button
              variant="secondary"
              onClick={query.reload}
              loading={query.loading && Boolean(data)}
              icon={!(query.loading && data) ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh traces"
              data-testid="traces-refresh"
            >
              <span className="hidden sm:inline">Refresh</span>
            </Button>
            {!isDefault && (
              <Button
                variant="ghost"
                onClick={handleReset}
                icon={<FilterX aria-hidden="true" className="h-3.5 w-3.5" />}
                data-testid="trace-reset-top"
              >
                Reset filters
                <Badge tone="accent" className="ml-0.5 px-1.5">{activeCount}</Badge>
              </Button>
            )}
          </>
        }
      />

      {/* Filter toolbar */}
      <section className="panel mb-4 p-3 sm:p-4" aria-label="Trace filters" data-testid="trace-filters">
        <div className="grid gap-2.5 md:grid-cols-2 xl:grid-cols-[minmax(0,2.1fr)_minmax(0,0.9fr)_minmax(0,1fr)_minmax(0,0.9fr)]">
          <div className="relative md:col-span-2 xl:col-span-1">
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
            <Input
              type="search"
              aria-label="Search traces"
              placeholder="Search trace ID, run name, thread ID or tag…"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              className="h-9 pl-9 pr-9 [&::-webkit-search-cancel-button]:hidden"
              data-testid="trace-search"
            />
            <span className="absolute right-2 top-1/2 flex -translate-y-1/2 items-center">
              {typing && searchInput !== filters.q ? (
                <Loader2 aria-hidden="true" className="h-3.5 w-3.5 animate-spin text-faint" />
              ) : searchInput ? (
                <button
                  type="button"
                  aria-label="Clear search"
                  onClick={() => {
                    setSearchInput('');
                    commit({ q: '', page: 1 });
                  }}
                  className="inline-flex h-6 w-6 items-center justify-center rounded-md text-faint transition-colors hover:bg-surface-3 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                >
                  <X aria-hidden="true" className="h-3.5 w-3.5" />
                </button>
              ) : null}
            </span>
          </div>
          <Select
            aria-label="Status filter"
            value={filters.status}
            onChange={(e) => commit({ status: e.target.value, page: 1 })}
            data-testid="filter-status"
          >
            {STATUS_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Select
            aria-label="Run type filter"
            value={filters.runType}
            onChange={(e) => commit({ runType: e.target.value, page: 1 })}
            data-testid="filter-run-type"
          >
            {RUN_TYPE_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Select
            aria-label="Time range"
            value={filters.range}
            onChange={(e) => handleRangeChange(e.target.value as TraceRange)}
            data-testid="filter-range"
          >
            {TRACE_RANGES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </Select>
        </div>

        <div className="mt-2.5 grid gap-2.5 md:grid-cols-2 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(0,1fr)_auto]">
          <Input
            aria-label="Model filter"
            placeholder="Model (exact, e.g. gpt-4o-mini)"
            value={modelInput}
            onChange={(e) => setModelInput(e.target.value)}
            className="h-9 text-xs"
            data-testid="filter-model"
          />
          <Input
            aria-label="Thread ID filter"
            placeholder="Thread ID (exact)"
            value={threadInput}
            onChange={(e) => setThreadInput(e.target.value)}
            className="h-9 font-mono text-xs"
            data-testid="filter-thread"
          />
          {filters.range === 'custom' ? (
            <div className="flex items-center gap-2 md:col-span-2 xl:col-span-1">
              <label className="flex min-w-0 flex-1 items-center gap-1.5 text-2xs text-faint">
                <span className="shrink-0">From</span>
                <Input
                  type="datetime-local"
                  aria-label="From time"
                  value={filters.from}
                  onChange={(e) => commit({ from: e.target.value, page: 1 })}
                  className="h-9 min-w-0 flex-1 px-2 text-xs"
                  data-testid="filter-from"
                />
              </label>
              <label className="flex min-w-0 flex-1 items-center gap-1.5 text-2xs text-faint">
                <span className="shrink-0">To</span>
                <Input
                  type="datetime-local"
                  aria-label="To time"
                  value={filters.to}
                  onChange={(e) => commit({ to: e.target.value, page: 1 })}
                  className="h-9 min-w-0 flex-1 px-2 text-xs"
                  data-testid="filter-to"
                />
              </label>
            </div>
          ) : (
            <div className="hidden items-center gap-1.5 px-1 text-2xs text-faint xl:flex">
              <SlidersHorizontal aria-hidden="true" className="h-3 w-3" />
              Filters apply instantly and sync to the URL.
            </div>
          )}
          <div className="flex items-center justify-end gap-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={handleReset}
              disabled={isDefault && !searchInput && !modelInput && !threadInput}
              icon={<FilterX aria-hidden="true" className="h-3.5 w-3.5" />}
              data-testid="trace-reset"
            >
              Reset filters
              {activeCount > 0 && <Badge tone="accent" className="ml-0.5 px-1.5">{activeCount}</Badge>}
            </Button>
          </div>
        </div>
      </section>

      {/* Results */}
      <section className="panel overflow-hidden" aria-label="Trace results" data-testid="trace-results">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-sm font-semibold text-ink">Traces</h2>
            {data && (
              <span className="text-xs text-muted" data-testid="trace-total">
                {formatNumber(data.total)} {data.total === 1 ? 'trace' : 'traces'}
              </span>
            )}
            {activeCount > 0 && (
              <Badge tone="accent">
                {activeCount} active filter{activeCount === 1 ? '' : 's'}
              </Badge>
            )}
            {query.loading && data && (
              <span className="inline-flex items-center gap-1.5 text-2xs text-faint" role="status">
                <Loader2 aria-hidden="true" className="h-3 w-3 animate-spin" />
                Updating…
              </span>
            )}
          </div>
          <span className="text-2xs text-faint">Newest first · start time descending</span>
        </div>

        {query.error && data && (
          <div className="px-4 pt-3 sm:px-5">
            <InlineError message={`Could not refresh traces: ${getErrorMessage(query.error)}`} onRetry={query.reload} />
          </div>
        )}

        {query.initialLoading && <TableSkeleton rows={7} cols={6} />}

        {query.error && !data && (
          <div className="p-4 sm:p-5">
            <ErrorState
              title="Could not load traces"
              message={getErrorMessage(query.error)}
              onRetry={query.reload}
              testId="traces-error"
            />
          </div>
        )}

        {data && data.items.length === 0 && !query.initialLoading && (
          <div className="p-4 sm:p-5">
            {activeCount > 0 ? (
              <EmptyState
                icon={Search}
                title="No traces match these filters"
                description="Try widening the time range, clearing the search text, or resetting the filters to see everything in this project scope."
                action={
                  <Button variant="secondary" size="sm" onClick={handleReset} icon={<FilterX aria-hidden="true" className="h-3.5 w-3.5" />}>
                    Reset filters
                  </Button>
                }
                testId="traces-empty-filtered"
              />
            ) : (
              <EmptyState
                icon={Waypoints}
                title="No traces yet"
                description="Traces appear here after an SDK or OTLP exporter sends runs to this project. If you just sent data, the ingestion worker may still be processing it."
                action={
                  <>
                    <Button asChild variant="primary" size="sm">
                      <Link to="/api-keys">Create an API key</Link>
                    </Button>
                    <Button asChild variant="secondary" size="sm">
                      <Link to="/settings?section=platform">View ingestion setup</Link>
                    </Button>
                  </>
                }
                testId="traces-empty"
              />
            )}
          </div>
        )}

        {data && data.items.length > 0 && (
          <>
            <div className={cn('overflow-x-auto transition-opacity', query.loading && 'opacity-60')}>
              <table className="w-full min-w-[560px] text-left lg:min-w-[980px] xl:min-w-[1120px]" aria-label="Traces">
                <thead>
                  <tr className="border-b border-line bg-surface-2/40 text-2xs uppercase tracking-[0.08em] text-faint">
                    <th scope="col" className="px-4 py-2.5 font-medium sm:px-5">Trace</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
                    <th scope="col" className="hidden px-3 py-2.5 font-medium xl:table-cell">Root run</th>
                    <th scope="col" className="hidden px-3 py-2.5 font-medium md:table-cell">Models</th>
                    <th scope="col" className="hidden px-3 py-2.5 text-right font-medium sm:table-cell">Runs</th>
                    <th scope="col" className="px-3 py-2.5 text-right font-medium">Duration</th>
                    <th scope="col" className="hidden px-3 py-2.5 text-right font-medium lg:table-cell">Tokens</th>
                    <th scope="col" className="px-3 py-2.5 text-right font-medium">Cost</th>
                    <th scope="col" className="hidden px-3 py-2.5 text-right font-medium sm:table-cell">Started</th>
                    <th scope="col" className="hidden px-3 py-2.5 font-medium xl:table-cell">Thread</th>
                    <th scope="col" className="hidden px-3 py-2.5 pr-5 text-right font-medium sm:table-cell">
                      <span className="sr-only">Open</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {data.items.map((trace) => (
                    <TraceRow key={trace.id} trace={trace} projectId={projectId} onOpen={openTrace} />
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination
              page={data.page}
              pages={data.pages}
              total={data.total}
              pageSize={data.page_size || filters.pageSize}
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              onPageChange={(page) => commit({ page }, { replace: false })}
              onPageSizeChange={(pageSize) => commit({ pageSize, page: 1 })}
              itemLabel="traces"
              disabled={query.loading}
              testId="traces-pagination"
            />
          </>
        )}
      </section>
    </div>
  );
}
