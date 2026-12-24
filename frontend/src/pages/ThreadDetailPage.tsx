import * as React from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeft,
  ArrowUpRight,
  Clock3,
  FolderKanban,
  GitBranch,
  MessageSquare,
  MessagesSquare,
  RefreshCw,
  ThumbsDown,
  ThumbsUp,
  Waypoints,
} from 'lucide-react';
import { ApiError, api, getErrorMessage } from '@/lib/api';
import {
  formatCompact,
  formatCost,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatRelative,
  formatShortDateTime,
  rollupCost,
  shortId,
  sumTokenUsage,
} from '@/lib/format';
import { normalizeThreadDetail } from '@/lib/normalize';
import { tracePath } from '@/lib/links';
import type { Feedback, Run, TraceSummary } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useProjects } from '@/context/projects';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { Select } from '@/components/ui/input';
import { CopyButton } from '@/components/ui/copy-button';
import { JsonBlock } from '@/components/ui/json-block';
import { RunTypeGlyph } from '@/components/ui/run-type';
import { EmptyState, ErrorState, Skeleton } from '@/components/ui/states';

function timeMs(value: string | null | undefined): number {
  if (!value) return Number.POSITIVE_INFINITY;
  const t = new Date(value).getTime();
  return Number.isNaN(t) ? Number.POSITIVE_INFINITY : t;
}

function sortRuns(runs: Run[]): Run[] {
  return [...runs].sort((a, b) => {
    const delta = timeMs(a.start_time) - timeMs(b.start_time);
    if (delta !== 0 && Number.isFinite(delta)) return delta;
    const created = timeMs(a.created_at) - timeMs(b.created_at);
    if (created !== 0 && Number.isFinite(created)) return created;
    return a.id.localeCompare(b.id);
  });
}

function runCost(run: Run): string {
  const cost = run.cost_estimate;
  if (!cost) return '—';
  if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') return formatCost(cost.estimated_cost);
  if (cost.status === 'unpriced') return 'unpriced';
  return '—';
}

function traceCost(trace: TraceSummary): string {
  const cost = trace.cost_estimate;
  if (!cost) return '—';
  if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') return formatCost(cost.estimated_cost);
  if (cost.status === 'unpriced') return 'unpriced';
  return '—';
}

function MetaItem({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={className}>
      <dt className="mono-label mb-1.5">{label}</dt>
      <dd className="min-w-0 text-xs text-ink/90">{children}</dd>
    </div>
  );
}

function RunLine({ run, projectId, traceId }: { run: Run; projectId: string; traceId: string }) {
  return (
    <li>
      <Link
        to={tracePath(projectId, traceId, run.id)}
        data-testid="thread-run-link"
        className="group flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-transparent px-2 py-1.5 text-xs transition-colors hover:border-line hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
      >
        <RunTypeGlyph type={run.run_type} className="h-5 w-5 rounded" />
        <span className="min-w-0 max-w-[240px] flex-1 truncate font-medium text-ink/90 group-hover:text-accent" title={run.name}>
          {run.name}
        </span>
        <StatusBadge status={run.status} />
        {run.model && (
          <span className="hidden max-w-[120px] truncate font-mono text-[10px] text-faint sm:inline" title={run.model}>
            {run.model}
          </span>
        )}
        <span className="w-[54px] shrink-0 text-right font-mono text-[10px] tabular text-muted">{formatDuration(run.duration_ms)}</span>
        <span className="hidden w-[62px] shrink-0 text-right font-mono text-[10px] tabular text-muted sm:inline">
          {run.token_usage ? `${formatCompact(run.token_usage.total_tokens)} tok` : '—'}
        </span>
        <span
          className={`hidden w-[64px] shrink-0 text-right font-mono text-[10px] tabular md:inline ${run.cost_estimate?.status === 'unpriced' ? 'text-warning' : 'text-muted'}`}
          title={run.cost_estimate?.reason ?? undefined}
        >
          {runCost(run)}
        </span>
        <ArrowUpRight aria-hidden="true" className="h-3 w-3 shrink-0 text-faint opacity-0 transition-opacity group-hover:opacity-100" />
      </Link>
    </li>
  );
}

function FeedbackRow({ fb, run, projectId }: { fb: Feedback; run: Run | undefined; projectId: string }) {
  const positive = typeof fb.score === 'number' && fb.score > 0;
  const negative = typeof fb.score === 'number' && fb.score < 0;
  const Icon = negative ? ThumbsDown : positive ? ThumbsUp : MessageSquare;
  const iconClass = positive
    ? 'border-success/30 bg-success-soft text-success'
    : negative
      ? 'border-danger/30 bg-danger-soft text-danger'
      : 'border-line bg-surface-2 text-muted';
  const href = fb.trace_id ? tracePath(projectId, fb.trace_id, fb.run_id) : undefined;
  const scoreLabel = fb.score === null ? null : fb.score > 0 ? `+${fb.score}` : String(fb.score);
  return (
    <li className="rounded-xl border border-line bg-surface-2/40 p-3" data-testid="thread-feedback-item">
      <div className="flex items-start gap-2.5">
        <span className={`mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border ${iconClass}`}>
          <Icon aria-hidden="true" className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral" className="font-mono">
              {fb.key}
            </Badge>
            {scoreLabel && <Badge tone={positive ? 'success' : negative ? 'danger' : 'neutral'}>score {scoreLabel}</Badge>}
            <span className="text-2xs text-faint">{fb.created_by_label || (fb.source === 'programmatic' ? 'Programmatic' : 'Web user')}</span>
            <span className="text-2xs text-faint" title={formatDateTime(fb.created_at)}>
              · {formatRelative(fb.created_at)}
            </span>
          </div>
          {fb.comment ? (
            <p className="mt-1.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink/90">{fb.comment}</p>
          ) : (
            <p className="mt-1.5 text-2xs italic text-faint">No comment provided.</p>
          )}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-faint">
            {href ? (
              <Link
                to={href}
                className="inline-flex min-w-0 items-center gap-1 rounded font-medium text-muted hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                title={`Run ${fb.run_id}`}
              >
                on run {run ? run.name : shortId(fb.run_id, 8, 4)}
                <ArrowUpRight aria-hidden="true" className="h-3 w-3 shrink-0" />
              </Link>
            ) : (
              <span>on run {shortId(fb.run_id, 8, 4)}</span>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}

function ThreadDetailSkeleton() {
  return (
    <div className="space-y-4" aria-hidden="true" data-testid="thread-loading">
      <div className="space-y-2">
        <Skeleton className="h-3 w-28" />
        <Skeleton className="h-7 w-80 max-w-full" />
        <Skeleton className="h-3 w-64" />
      </div>
      <div className="panel grid gap-4 p-5 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i}>
            <Skeleton className="h-2.5 w-16" />
            <Skeleton className="mt-2 h-4 w-28" />
          </div>
        ))}
      </div>
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="panel p-5">
          <Skeleton className="h-4 w-40" />
          <div className="mt-5 space-y-4">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-24 w-full" />
            ))}
          </div>
        </div>
        <div className="space-y-4">
          <div className="panel p-5">
            <Skeleton className="h-4 w-32" />
            <Skeleton className="mt-4 h-20 w-full" />
          </div>
          <div className="panel p-5">
            <Skeleton className="h-4 w-32" />
            <Skeleton className="mt-4 h-28 w-full" />
          </div>
        </div>
      </div>
    </div>
  );
}

export default function ThreadDetailPage() {
  const { threadId = '' } = useParams<{ threadId: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const { projects, selectedId, setSelectedId, getProject } = useProjects();

  // `project_id` is canonical; `project` is accepted as a compatibility alias
  // (used by some deep links, e.g. /threads/{id}?project=…).
  const projectParam = searchParams.get('project_id') ?? searchParams.get('project');
  const fallbackProjectId = selectedId !== 'all' ? selectedId : undefined;
  const projectId = projectParam || fallbackProjectId || undefined;

  const query = useApiQuery(projectId && threadId ? `thread:${projectId}:${threadId}` : null, (signal) =>
    api
      .get<unknown>(`/threads/${encodeURIComponent(threadId)}`, { query: { project_id: projectId }, signal })
      .then((raw) => normalizeThreadDetail(raw, projectId)),
  );

  const data = query.data;
  const thread = data?.thread;
  const effectiveProjectId = thread?.project_id || projectId || '';
  const project = getProject(effectiveProjectId) ?? getProject(projectId);

  useDocumentTitle(thread ? `${thread.title?.trim() || 'Untitled thread'} · Thread` : 'Thread detail');

  const chooseProject = (id: string) => {
    if (!id) return;
    setSelectedId(id);
    const next = new URLSearchParams(searchParams);
    next.set('project_id', id);
    setSearchParams(next, { replace: true });
  };

  if (!projectId) {
    return (
      <div data-testid="thread-project-required">
        <PageHeader
          back={{ to: '/threads', label: 'Back to threads' }}
          eyebrow="Thread"
          title={<span className="break-all font-mono text-lg">{shortId(threadId, 14, 6)}</span>}
          description="Threads are scoped to a project. Choose the project this conversation belongs to so OpenSmith can resolve it."
        />
        <div className="panel mx-auto max-w-xl p-6 text-center">
          <span className="mx-auto mb-3 inline-flex h-11 w-11 items-center justify-center rounded-xl border border-accent/25 bg-accent-soft text-accent">
            <FolderKanban aria-hidden="true" className="h-5 w-5" />
          </span>
          <h2 className="text-sm font-semibold text-ink">Choose a project to open this thread</h2>
          <p className="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-muted">
            The sidebar scope is currently <span className="font-medium text-ink">All projects</span>. Pick a specific project below —
            thread detail is fetched with an explicit <code className="font-mono text-[11px]">project_id</code>.
          </p>
          {projects.length === 0 ? (
            <div className="mt-4 rounded-xl border border-dashed border-line-strong/70 bg-surface-2/30 px-4 py-4 text-xs text-muted">
              No projects are visible to your account yet.{' '}
              <Link to="/projects" className="font-medium text-accent hover:underline">
                Create or open a project
              </Link>
              .
            </div>
          ) : (
            <div className="mx-auto mt-4 max-w-sm text-left">
              <label htmlFor="thread-project-picker" className="mb-1.5 block text-xs font-medium text-ink">
                Project
              </label>
              <Select
                id="thread-project-picker"
                aria-label="Select project"
                value=""
                onChange={(e) => chooseProject(e.target.value)}
                data-testid="thread-project-select"
              >
                <option value="">Select a project…</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.status === 'archived' ? ' (archived)' : ''}
                  </option>
                ))}
              </Select>
            </div>
          )}
          <div className="mt-5 flex flex-wrap justify-center gap-2">
            <Button asChild variant="secondary" size="sm" icon={<ArrowLeft aria-hidden="true" className="h-3.5 w-3.5" />}>
              <Link to="/threads">Back to threads</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  if (query.initialLoading && !data) {
    return (
      <div>
        <PageHeader back={{ to: '/threads', label: 'Back to threads' }} title="Loading thread…" description="Fetching the thread, its ordered traces, runs and feedback." />
        <ThreadDetailSkeleton />
      </div>
    );
  }

  if (query.error && !data) {
    const notFound = query.error instanceof ApiError && (query.error.status === 404 || query.error.status === 400 || query.error.status === 422);
    return (
      <div>
        <PageHeader
          back={{ to: '/threads', label: 'Back to threads' }}
          eyebrow="Thread"
          title={<span className="break-all font-mono text-lg">{shortId(threadId, 14, 6)}</span>}
          description={project ? `Project: ${project.name}` : 'Thread detail'}
        />
        <ErrorState
          title={notFound ? 'Thread not found in this project' : 'Could not load this thread'}
          message={
            notFound
              ? `We couldn't find thread ${shortId(threadId, 14, 6)} in ${project?.name ?? 'the selected project'}. It may belong to another project, or it may have been removed after its last trace was deleted or aged out by retention.`
              : getErrorMessage(query.error)
          }
          onRetry={query.reload}
          testId="thread-error"
        >
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            <Button asChild variant="secondary" size="sm" icon={<ArrowLeft aria-hidden="true" className="h-3.5 w-3.5" />}>
              <Link to="/threads">Back to threads</Link>
            </Button>
            <Button asChild variant="ghost" size="sm">
              <Link to="/traces">Browse traces</Link>
            </Button>
          </div>
        </ErrorState>
      </div>
    );
  }

  if (!thread || !data) return null;

  const traces = [...data.traces].sort((a, b) => {
    const delta = timeMs(a.start_time) - timeMs(b.start_time);
    if (delta !== 0 && Number.isFinite(delta)) return delta;
    return a.id.localeCompare(b.id);
  });
  const runs = sortRuns(data.runs);
  const runsByTrace = new Map<string, Run[]>();
  for (const run of runs) {
    const list = runsByTrace.get(run.trace_id) ?? [];
    list.push(run);
    runsByTrace.set(run.trace_id, list);
  }
  const runById = new Map(runs.map((r) => [r.id, r]));
  const feedback = [...data.feedback].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
  const tokens = sumTokenUsage(runs.length > 0 ? runs : traces);
  const costRollup = rollupCost((runs.length > 0 ? runs : traces).map((item) => item.cost_estimate));
  const costMain =
    costRollup.priced > 0 ? formatCost(costRollup.total) : costRollup.unpriced > 0 ? 'unpriced' : '—';
  const costSub =
    costRollup.priced > 0
      ? `${formatNumber(costRollup.priced)} priced${costRollup.unpriced > 0 ? ` · ${formatNumber(costRollup.unpriced)} unpriced excluded` : ''}`
      : costRollup.unpriced > 0
        ? `${formatNumber(costRollup.unpriced)} unpriced run${costRollup.unpriced === 1 ? '' : 's'}`
        : 'No cost estimates reported';
  const title = thread.title?.trim() || 'Untitled thread';
  const hasMetadata = Boolean(thread.metadata && Object.keys(thread.metadata).length > 0);
  const firstTrace = traces[0];

  return (
    <div data-testid="thread-detail">
      <PageHeader
        back={{ to: '/threads', label: 'Back to threads' }}
        eyebrow={
          <span className="flex flex-wrap items-center gap-1.5">
            <MessagesSquare aria-hidden="true" className="h-3 w-3" />
            Thread
            <span aria-hidden="true">·</span>
            <span>{project?.name ?? (thread.project_id ? 'Project' : 'Unknown project')}</span>
            {project?.status === 'archived' && (
              <Badge tone="neutral" className="ml-1">
                archived
              </Badge>
            )}
          </span>
        }
        title={<span className="break-all" data-testid="thread-title">{title}</span>}
        description="Traces in this conversation, ordered oldest first, with their runs, usage, estimated cost and feedback."
        actions={
          <>
            <CopyButton
              value={thread.id}
              label="thread ID"
              showLabel
              testId="copy-thread-id"
              className="h-9 rounded-lg border border-line bg-surface-2 px-3 text-xs text-muted hover:border-line-strong hover:bg-surface-3 hover:text-ink"
            />
            <Button asChild variant="secondary" icon={<Waypoints aria-hidden="true" className="h-3.5 w-3.5" />}>
              <Link to={`/traces?thread=${encodeURIComponent(thread.id)}`} data-testid="thread-view-in-explorer">
                View in explorer
              </Link>
            </Button>
            <Button
              variant="secondary"
              onClick={query.reload}
              loading={query.loading}
              icon={!query.loading ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh thread"
              data-testid="thread-refresh"
            >
              Refresh
            </Button>
          </>
        }
      />

      {query.error && (
        <div className="mb-4">
          <ErrorState compact title="Could not refresh this thread" message={getErrorMessage(query.error)} onRetry={query.reload} testId="thread-refresh-error" />
        </div>
      )}

      {/* Thread meta strip */}
      <section className="panel mb-4 p-4 sm:p-5" aria-label="Thread details" data-testid="thread-meta">
        <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2 xl:grid-cols-4">
          <MetaItem label="Thread ID" className="sm:col-span-2">
            <span className="flex flex-wrap items-center gap-1.5">
              <span className="break-all font-mono text-[11px] leading-relaxed text-ink/90" data-testid="thread-id">
                {thread.id}
              </span>
              <CopyButton value={thread.id} label="thread ID" testId="copy-thread-id-inline" />
            </span>
          </MetaItem>
          <MetaItem label="Created">
            <span title={thread.created_at}>{thread.created_at ? formatDateTime(thread.created_at) : '—'}</span>
          </MetaItem>
          <MetaItem label="Last activity">
            <span title={formatDateTime(thread.last_activity_at)}>
              {thread.last_activity_at ? (
                <>
                  {formatDateTime(thread.last_activity_at)} <span className="text-faint">({formatRelative(thread.last_activity_at)})</span>
                </>
              ) : (
                '—'
              )}
            </span>
          </MetaItem>
          <MetaItem label="Traces / runs">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="inline-flex items-center gap-1 font-medium text-ink">
                <Waypoints aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
                {formatNumber(thread.trace_count || traces.length)} trace{(thread.trace_count || traces.length) === 1 ? '' : 's'}
              </span>
              <span className="inline-flex items-center gap-1 text-muted">
                <GitBranch aria-hidden="true" className="h-3.5 w-3.5 text-info" />
                {formatNumber(thread.run_count || runs.length)} run{(thread.run_count || runs.length) === 1 ? '' : 's'}
              </span>
            </span>
          </MetaItem>
          <MetaItem label="Tokens">
            <span className="tabular font-medium text-ink" title={`${formatNumber(tokens.total_tokens)} tokens`}>
              {formatNumber(tokens.total_tokens)}
            </span>
            <span className="mt-0.5 block text-2xs text-faint">
              {formatCompact(tokens.input_tokens)} in · {formatCompact(tokens.output_tokens)} out
              {tokens.cached_tokens > 0 ? ` · ${formatCompact(tokens.cached_tokens)} cached` : ''}
            </span>
          </MetaItem>
          <MetaItem label="Estimated cost">
            <span className={costMain === 'unpriced' ? 'font-medium text-warning' : 'font-medium text-ink'} data-testid="thread-cost">
              {costMain}
            </span>
            <span className="mt-0.5 block text-2xs leading-relaxed text-faint">{costSub} · estimate only</span>
          </MetaItem>
          <MetaItem label="Feedback">
            <span className="tabular font-medium text-ink">{formatNumber(feedback.length)}</span>
            <span className="ml-1.5 text-2xs text-faint">row{feedback.length === 1 ? '' : 's'} across this thread</span>
          </MetaItem>
          <MetaItem label="Latest run">
            {runs.length > 0 ? (
              <span className="inline-flex items-center gap-1.5 text-muted" title={formatDateTime(runs[runs.length - 1].start_time)}>
                <Clock3 aria-hidden="true" className="h-3 w-3" />
                {formatRelative(runs[runs.length - 1].start_time)}
              </span>
            ) : (
              <span className="text-faint">—</span>
            )}
          </MetaItem>
        </dl>
      </section>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        {/* Timeline */}
        <section className="panel overflow-hidden" aria-label="Thread timeline" data-testid="thread-timeline">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3.5 sm:px-5">
            <div>
              <h2 className="text-sm font-semibold text-ink">Conversation timeline</h2>
              <p className="mt-0.5 text-xs text-muted">Oldest trace first · {formatNumber(traces.length)} trace{traces.length === 1 ? '' : 's'} in order</p>
            </div>
            <Badge tone="neutral">
              <Clock3 aria-hidden="true" className="h-3 w-3" />
              Chronological
            </Badge>
          </div>
          <div className="p-4 sm:p-5">
            {traces.length === 0 ? (
              <EmptyState
                compact
                icon={Waypoints}
                title="No traces in this thread"
                description="This thread exists, but no traces are currently readable in it. They may still be processing or may have been removed."
                testId="thread-traces-empty"
              />
            ) : (
              <ol className="relative ml-1.5 space-y-5 border-l border-line pl-5" data-testid="thread-traces">
                {traces.map((trace) => {
                  const traceRuns = runsByTrace.get(trace.id) ?? [];
                  return (
                    <li key={trace.id} className="relative" data-testid="thread-trace-item" data-trace-id={trace.id}>
                      <span
                        aria-hidden="true"
                        className="absolute -left-[25.5px] top-[18px] h-2.5 w-2.5 rounded-full border-2 border-surface bg-accent shadow-[0_0_0_2px_rgb(var(--accent)/0.18)]"
                      />
                      <div className="rounded-xl border border-line bg-surface-2/40 p-3.5 transition-colors hover:border-line-strong sm:p-4">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <Link
                                to={tracePath(trace.project_id || effectiveProjectId, trace.id)}
                                className="break-all text-[13px] font-semibold text-ink transition-colors hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
                                data-testid="thread-trace-link"
                              >
                                {trace.name}
                              </Link>
                              <StatusBadge status={trace.status} />
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-faint">
                              <span>{trace.id}</span>
                            </div>
                            <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-muted">
                              <span className="inline-flex items-center gap-1" title={formatDateTime(trace.start_time)}>
                                <Clock3 aria-hidden="true" className="h-3 w-3 text-faint" />
                                {trace.start_time ? formatShortDateTime(trace.start_time) : '—'}
                              </span>
                              <span className="tabular" title={trace.duration_ms !== null ? `${trace.duration_ms} ms` : undefined}>
                                {formatDuration(trace.duration_ms)}
                              </span>
                              <span className="tabular">{formatNumber(trace.run_count || traceRuns.length)} run{(trace.run_count || traceRuns.length) === 1 ? '' : 's'}</span>
                              <span className="tabular">{trace.token_usage ? `${formatCompact(trace.token_usage.total_tokens)} tokens` : 'no usage'}</span>
                              <span className={`tabular ${trace.cost_estimate?.status === 'unpriced' ? 'text-warning' : ''}`} title={trace.cost_estimate?.reason ?? undefined}>
                                {traceCost(trace)}
                              </span>
                            </div>
                            {trace.models && trace.models.length > 0 && (
                              <div className="mt-2 flex flex-wrap gap-1">
                                {trace.models.map((model) => (
                                  <span key={model} className="rounded border border-line bg-surface-2 px-1.5 py-px font-mono text-[10px] text-muted">
                                    {model}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                          <Button asChild variant="ghost" size="sm" icon={<ArrowUpRight aria-hidden="true" className="h-3.5 w-3.5" />} className="shrink-0">
                            <Link to={tracePath(trace.project_id || effectiveProjectId, trace.id)} aria-label={`Open trace ${trace.name}`} data-testid="thread-trace-open">
                              Open trace
                            </Link>
                          </Button>
                        </div>

                        {traceRuns.length > 0 && (
                          <details open className="group mt-3 border-t border-line/80 pt-2.5">
                            <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded py-0.5 text-2xs font-medium text-muted transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 [&::-webkit-details-marker]:hidden">
                              <span className="inline-block transition-transform group-open:rotate-90" aria-hidden="true">
                                ›
                              </span>
                              Runs in this trace ({traceRuns.length})
                              <span className="font-normal text-faint">· click a run to inspect it</span>
                            </summary>
                            <ul className="mt-1.5 divide-y divide-line/70" aria-label={`Runs in trace ${trace.name}`}>
                              {traceRuns.map((run) => (
                                <RunLine key={run.id} run={run} projectId={trace.project_id || effectiveProjectId} traceId={trace.id} />
                              ))}
                            </ul>
                          </details>
                        )}
                        {traceRuns.length === 0 && (
                          <p className="mt-3 border-t border-line/80 pt-2.5 text-2xs text-faint">No run details were returned for this trace.</p>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            )}
          </div>
        </section>

        {/* Side: feedback + metadata */}
        <div className="min-w-0 space-y-4">
          <section className="panel overflow-hidden" aria-label="Thread feedback" data-testid="thread-feedback-panel">
            <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3.5">
              <div>
                <h2 className="text-sm font-semibold text-ink">Feedback</h2>
                <p className="mt-0.5 text-xs text-muted">All feedback rows on runs in this thread</p>
              </div>
              <Badge tone={feedback.length > 0 ? 'accent' : 'neutral'}>{feedback.length}</Badge>
            </div>
            <div className="p-4">
              {feedback.length === 0 ? (
                <EmptyState
                  compact
                  icon={MessageSquare}
                  title="No feedback in this thread yet"
                  description="Feedback submitted on any run in this thread appears here. Open a trace and select a run to add feedback."
                  action={
                    firstTrace ? (
                      <Button asChild variant="secondary" size="sm">
                        <Link to={tracePath(firstTrace.project_id || effectiveProjectId, firstTrace.id)}>Open first trace</Link>
                      </Button>
                    ) : undefined
                  }
                  testId="thread-feedback-empty"
                />
              ) : (
                <ul className="space-y-2.5" aria-label="Thread feedback" data-testid="thread-feedback-list">
                  {feedback.map((fb) => (
                    <FeedbackRow key={fb.id} fb={fb} run={runById.get(fb.run_id)} projectId={effectiveProjectId} />
                  ))}
                </ul>
              )}
            </div>
          </section>

          <section className="panel overflow-hidden" aria-label="Thread metadata" data-testid="thread-metadata-panel">
            <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3.5">
              <div>
                <h2 className="text-sm font-semibold text-ink">Thread metadata</h2>
                <p className="mt-0.5 text-xs text-muted">User-supplied and ingestion-derived thread attributes</p>
              </div>
              {hasMetadata && (
                <Badge tone="neutral">{Object.keys(thread.metadata ?? {}).length} key{Object.keys(thread.metadata ?? {}).length === 1 ? '' : 's'}</Badge>
              )}
            </div>
            <div className="p-4">
              {hasMetadata ? (
                <JsonBlock
                  value={thread.metadata}
                  label="Metadata"
                  copyLabel="thread metadata JSON"
                  maxHeightClass="max-h-[320px]"
                  testId="thread-metadata"
                />
              ) : (
                <EmptyState
                  compact
                  icon={MessagesSquare}
                  title="No thread metadata"
                  description="Metadata reported with runs for this thread (for example session context or channel) will be summarized here."
                  testId="thread-metadata-empty"
                />
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
