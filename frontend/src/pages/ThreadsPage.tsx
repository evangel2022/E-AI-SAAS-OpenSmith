import * as React from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowRight, ArrowUpRight, Clock3, GitBranch, Loader2, MessagesSquare, RefreshCw, Search, Waypoints, X } from 'lucide-react';
import { api, getErrorMessage } from '@/lib/api';
import { formatDateTime, formatNumber, formatRelative, shortId } from '@/lib/format';
import { normalizePagination, normalizeThread } from '@/lib/normalize';
import { threadPath } from '@/lib/links';
import type { ThreadSummary } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDebouncedValue, useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useProjects } from '@/context/projects';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Input, Select } from '@/components/ui/input';
import { Pagination } from '@/components/ui/pagination';
import { EmptyState, ErrorState, InlineError, Skeleton } from '@/components/ui/states';

const PAGE_SIZE_OPTIONS = [12, 24, 48];
const DEFAULT_PAGE_SIZE = 12;

function ThreadCard({ thread }: { thread: ThreadSummary }) {
  const projectId = thread.project_id;
  const title = thread.title?.trim() || 'Untitled thread';
  const href = threadPath(projectId, thread.id);
  const metaKeys = thread.metadata ? Object.keys(thread.metadata).length : 0;
  return (
    <article
      data-testid="thread-card"
      data-thread-id={thread.id}
      className="panel group relative flex flex-col overflow-hidden p-4 transition-all duration-150 hover:border-accent/35 hover:shadow-[0_12px_36px_-20px_rgb(var(--accent)/0.55)] sm:p-5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-surface-2 text-info">
            <MessagesSquare aria-hidden="true" className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold tracking-[-0.01em] text-ink">
              <Link
                to={href}
                className="line-clamp-2 break-words transition-colors after:absolute after:inset-0 group-hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
                title={title}
              >
                {title}
              </Link>
            </h2>
            <p className="mt-1 flex items-center gap-1 font-mono text-[10px] text-faint" title={`Thread ${thread.id}`}>
              <span className="truncate">{shortId(thread.id, 14, 6)}</span>
            </p>
          </div>
        </div>
        <ArrowUpRight
          aria-hidden="true"
          className="h-4 w-4 shrink-0 text-faint transition-all group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-accent"
        />
      </div>

      <div className="mt-4 grid grid-cols-2 gap-2">
        <div className="rounded-lg border border-line bg-surface-2/50 px-2.5 py-2">
          <p className="mono-label">Traces</p>
          <p className="mt-0.5 flex items-center gap-1.5 tabular text-sm font-semibold text-ink">
            <Waypoints aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
            {formatNumber(thread.trace_count)}{' '}
            <span className="text-2xs font-normal text-muted">trace{thread.trace_count === 1 ? '' : 's'}</span>
          </p>
        </div>
        <div className="rounded-lg border border-line bg-surface-2/50 px-2.5 py-2">
          <p className="mono-label">Runs</p>
          <p className="mt-0.5 flex items-center gap-1.5 tabular text-sm font-semibold text-ink">
            <GitBranch aria-hidden="true" className="h-3.5 w-3.5 text-info" />
            {formatNumber(thread.run_count)}{' '}
            <span className="text-2xs font-normal text-muted">run{thread.run_count === 1 ? '' : 's'}</span>
          </p>
        </div>
      </div>

      <div className="mt-3.5 flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line pt-3 text-2xs text-faint">
        <span className="inline-flex items-center gap-1" title={formatDateTime(thread.last_activity_at)}>
          <Clock3 aria-hidden="true" className="h-3 w-3" />
          Active {formatRelative(thread.last_activity_at)}
        </span>
        {metaKeys > 0 && (
          <span className="inline-flex items-center gap-1">
            <span aria-hidden="true" className="h-1 w-1 rounded-full bg-faint" />
            {metaKeys} metadata key{metaKeys === 1 ? '' : 's'}
          </span>
        )}
        <span className="ml-auto inline-flex items-center gap-1 text-accent opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
          Open thread <ArrowRight aria-hidden="true" className="h-3 w-3" />
        </span>
      </div>
    </article>
  );
}

function ThreadsSkeleton() {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3" aria-hidden="true" data-testid="threads-loading">
      {Array.from({ length: 6 }).map((_, i) => (
        <div key={i} className="panel p-5">
          <div className="flex items-start gap-2.5">
            <Skeleton className="h-8 w-8 rounded-lg" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-4 w-3/4" />
              <Skeleton className="h-2.5 w-1/2" />
            </div>
          </div>
          <div className="mt-4 grid grid-cols-2 gap-2">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
          <Skeleton className="mt-4 h-3 w-2/3" />
        </div>
      ))}
    </div>
  );
}

export default function ThreadsPage() {
  useDocumentTitle('Threads');
  const [searchParams, setSearchParams] = useSearchParams();
  const { projects, selectedId, setSelectedId } = useProjects();

  const qParam = searchParams.get('q') ?? '';
  const pageParamRaw = Number(searchParams.get('page'));
  const page = Number.isFinite(pageParamRaw) && pageParamRaw >= 1 ? Math.floor(pageParamRaw) : 1;
  const sizeRaw = Number(searchParams.get('page_size'));
  const pageSize = PAGE_SIZE_OPTIONS.includes(sizeRaw) ? sizeRaw : DEFAULT_PAGE_SIZE;

  const [searchInput, setSearchInput] = React.useState(qParam);
  const debouncedQ = useDebouncedValue(searchInput, 300);
  const qParamRef = React.useRef(qParam);
  qParamRef.current = qParam;

  // URL -> input (back/forward, reset, deep link).
  React.useEffect(() => {
    setSearchInput(qParam);
  }, [qParam]);

  // Debounced -> URL. Skip while the debounce is still catching up with the
  // visible input, so resets / back-navigation are never overwritten.
  React.useEffect(() => {
    if (debouncedQ !== searchInput) return;
    if (debouncedQ.trim() === qParamRef.current.trim()) return;
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (debouncedQ.trim()) next.set('q', debouncedQ.trim());
        else next.delete('q');
        next.delete('page');
        return next;
      },
      { replace: true },
    );
  }, [debouncedQ, searchInput, setSearchParams]);

  const projectId = selectedId === 'all' ? undefined : selectedId;
  const queryKey = `threads:${selectedId}:${qParam.trim()}:${page}:${pageSize}`;
  const query = useApiQuery(queryKey, (signal) =>
    api
      .get<unknown>('/threads', {
        query: { project_id: projectId, search: qParam.trim() || undefined, page, page_size: pageSize },
        signal,
      })
      .then((raw) => normalizePagination(raw, (item) => normalizeThread(item, projectId), page, pageSize)),
  );
  const data = query.data;

  const updateParams = (patch: { q?: string; page?: number; pageSize?: number }) => {
    const next = new URLSearchParams(searchParams);
    if (patch.q !== undefined) {
      if (patch.q.trim()) next.set('q', patch.q.trim());
      else next.delete('q');
      next.delete('page');
    }
    if (patch.page !== undefined) {
      if (patch.page > 1) next.set('page', String(patch.page));
      else next.delete('page');
    }
    if (patch.pageSize !== undefined) {
      if (patch.pageSize !== DEFAULT_PAGE_SIZE) next.set('page_size', String(patch.pageSize));
      else next.delete('page_size');
      next.delete('page');
    }
    setSearchParams(next, { replace: patch.page === undefined ? true : false });
  };

  const resetSearch = () => {
    setSearchInput('');
    const next = new URLSearchParams(searchParams);
    next.delete('q');
    next.delete('page');
    setSearchParams(next, { replace: true });
  };

  const hasSearch = qParam.trim().length > 0;

  return (
    <div>
      <PageHeader
        title="Threads"
        description="Conversations grouped by thread ID. Open a thread to follow its traces in order, inspect its runs and read team feedback."
        actions={
          <>
            <label className="flex items-center gap-2 text-xs text-muted">
              <span className="hidden sm:inline">Project</span>
              <Select
                aria-label="Project filter"
                value={selectedId}
                onChange={(e) => setSelectedId(e.target.value)}
                className="h-9 min-w-[150px] text-xs"
                data-testid="threads-project-filter"
              >
                <option value="all">All projects</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.status === 'archived' ? ' (archived)' : ''}
                  </option>
                ))}
              </Select>
            </label>
            <Button
              variant="secondary"
              onClick={query.reload}
              loading={query.loading && Boolean(data)}
              icon={!(query.loading && data) ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh threads"
              data-testid="threads-refresh"
            >
              <span className="hidden sm:inline">Refresh</span>
            </Button>
          </>
        }
      />

      <div className="panel mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between sm:p-4">
        <div className="relative w-full sm:max-w-md">
          <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
          <Input
            type="search"
            aria-label="Search threads"
            placeholder="Search thread ID or title…"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            className="h-9 pl-9 pr-9 [&::-webkit-search-cancel-button]:hidden"
            data-testid="thread-search"
          />
          <span className="absolute right-2 top-1/2 flex -translate-y-1/2 items-center">
            {searchInput !== debouncedQ ? (
              <Loader2 aria-hidden="true" className="h-3.5 w-3.5 animate-spin text-faint" />
            ) : searchInput ? (
              <button
                type="button"
                aria-label="Clear thread search"
                onClick={resetSearch}
                className="inline-flex h-6 w-6 items-center justify-center rounded-md text-faint transition-colors hover:bg-surface-3 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
              >
                <X aria-hidden="true" className="h-3.5 w-3.5" />
              </button>
            ) : null}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
          {data && (
            <span data-testid="threads-total">
              {formatNumber(data.total)} thread{data.total === 1 ? '' : 's'}
              {hasSearch && (
                <>
                  {' '}
                  matching <span className="font-mono text-[11px] text-ink">“{qParam.trim()}”</span>
                </>
              )}
            </span>
          )}
          {hasSearch && (
            <Button variant="ghost" size="sm" onClick={resetSearch} data-testid="thread-search-reset">
              Clear search
            </Button>
          )}
        </div>
      </div>

      {query.error && data && (
        <div className="mb-4">
          <InlineError message={`Could not refresh threads: ${getErrorMessage(query.error)}`} onRetry={query.reload} />
        </div>
      )}

      {query.initialLoading && <ThreadsSkeleton />}

      {query.error && !data && (
        <ErrorState title="Could not load threads" message={getErrorMessage(query.error)} onRetry={query.reload} testId="threads-error" />
      )}

      {data && data.items.length === 0 && !query.initialLoading && (
        <div className="panel p-4 sm:p-5">
          {hasSearch ? (
            <EmptyState
              icon={Search}
              title="No threads match your search"
              description="Search matches thread IDs and titles. Try a shorter query or clear the search to see all threads in scope."
              action={
                <Button variant="secondary" size="sm" onClick={resetSearch}>
                  Clear search
                </Button>
              }
              testId="threads-empty-search"
            />
          ) : (
            <EmptyState
              icon={MessagesSquare}
              title="No threads yet"
              description="Threads are created lazily when runs report a thread_id (or the SDK/OTel session or conversation ID is detected). Group multi-turn conversations by passing thread_id when you record runs."
              action={
                <>
                  <Button asChild variant="primary" size="sm">
                    <Link to="/traces">Browse traces</Link>
                  </Button>
                  <Button asChild variant="secondary" size="sm">
                    <Link to="/settings?section=platform">Ingestion setup</Link>
                  </Button>
                </>
              }
              testId="threads-empty"
            />
          )}
        </div>
      )}

      {data && data.items.length > 0 && (
        <>
          <div className={query.loading ? 'opacity-60 transition-opacity' : undefined}>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {data.items.map((thread) => (
                <ThreadCard key={thread.id} thread={thread} />
              ))}
            </div>
          </div>
          <div className="panel mt-4 overflow-hidden">
            <Pagination
              page={data.page}
              pages={data.pages}
              total={data.total}
              pageSize={data.page_size || pageSize}
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              onPageChange={(next) => updateParams({ page: next })}
              onPageSizeChange={(next) => updateParams({ pageSize: next })}
              itemLabel="threads"
              disabled={query.loading}
              testId="threads-pagination"
              className="border-t-0"
            />
          </div>
        </>
      )}
    </div>
  );
}
