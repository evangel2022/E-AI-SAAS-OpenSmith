import * as React from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  FolderKanban,
  ListTree,
  MessagesSquare,
  RefreshCw,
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
  isEmptyValue,
  pluralize,
  shortId,
} from '@/lib/format';
import { normalizeTraceDetail } from '@/lib/normalize';
import { threadPath } from '@/lib/links';
import { canManageProject } from '@/lib/permissions';
import type { Feedback, TraceSummary } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useAuth } from '@/context/auth';
import { useProjects } from '@/context/projects';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { Select } from '@/components/ui/input';
import { CopyButton } from '@/components/ui/copy-button';
import { JsonBlock } from '@/components/ui/json-block';
import { EmptyState, ErrorState, Skeleton } from '@/components/ui/states';
import { RunTree } from '@/components/traces/RunTree';
import { RunInspector } from '@/components/traces/RunInspector';

function MetaItem({
  label,
  children,
  className,
}: {
  label: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <dt className="mono-label mb-1.5">{label}</dt>
      <dd className="min-w-0 text-xs text-ink/90">{children}</dd>
    </div>
  );
}

function traceCostSummary(trace: TraceSummary): { main: string; sub: string; tone: 'muted' | 'warning' } {
  const cost = trace.cost_estimate;
  if (!cost) return { main: '—', sub: 'No cost estimate reported', tone: 'muted' };
  if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') {
    return {
      main: formatCost(cost.estimated_cost),
      sub: 'Estimate only — sum of priced runs',
      tone: 'muted',
    };
  }
  if (cost.status === 'unpriced') {
    return {
      main: 'unpriced',
      sub: cost.reason || 'A model or token breakdown was unavailable',
      tone: 'warning',
    };
  }
  return { main: '—', sub: cost.reason || 'Cost not applicable to these runs', tone: 'muted' };
}

function TraceDetailSkeleton() {
  return (
    <div className="space-y-4" aria-hidden="true" data-testid="trace-loading">
      <div className="space-y-2">
        <Skeleton className="h-3 w-32" />
        <Skeleton className="h-7 w-72 max-w-full" />
        <Skeleton className="h-3 w-56" />
      </div>
      <div className="panel grid gap-4 p-5 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i}>
            <Skeleton className="h-2.5 w-16" />
            <Skeleton className="mt-2 h-4 w-28" />
          </div>
        ))}
      </div>
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,440px)_minmax(0,1fr)]">
        <div className="panel p-4">
          <Skeleton className="h-4 w-24" />
          <div className="mt-4 space-y-3">
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className="h-10 w-full" />
            ))}
          </div>
        </div>
        <div className="panel p-5">
          <Skeleton className="h-5 w-48" />
          <Skeleton className="mt-4 h-8 w-full" />
          <Skeleton className="mt-4 h-40 w-full" />
        </div>
      </div>
    </div>
  );
}

export default function TraceDetailPage() {
  const { traceId = '' } = useParams<{ traceId: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const { projects, selectedId, setSelectedId, getProject } = useProjects();
  const { memberships } = useAuth();

  // `project_id` is canonical; `project` is accepted as a compatibility alias
  // (used by some deep links, e.g. /threads/{id}?project=…).
  const projectParam = searchParams.get('project_id') ?? searchParams.get('project');
  const runParam = searchParams.get('run');
  const fallbackProjectId = selectedId !== 'all' ? selectedId : undefined;
  const projectId = projectParam || fallbackProjectId || undefined;

  const query = useApiQuery(projectId && traceId ? `trace:${projectId}:${traceId}` : null, (signal) =>
    api
      .get<unknown>(`/traces/${encodeURIComponent(traceId)}`, { query: { project_id: projectId }, signal })
      .then((raw) => normalizeTraceDetail(raw, projectId)),
  );

  const data = query.data;
  const trace = data?.trace;
  const runs = React.useMemo(() => data?.runs ?? [], [data]);
  const traceProjectId = trace?.project_id || projectId || '';
  const effectiveProject = getProject(traceProjectId) ?? getProject(projectId);
  const canManage = canManageProject(effectiveProject, memberships);
  const threadId = trace?.thread_id ?? data?.thread?.id ?? null;

  useDocumentTitle(trace ? `${trace.name} · Trace` : 'Trace detail');

  const selectedRun = React.useMemo(() => {
    if (runs.length === 0) return null;
    if (runParam) {
      const requested = runs.find((r) => r.id === runParam);
      if (requested) return requested;
    }
    const rootId = trace?.root_run_id;
    if (rootId) {
      const root = runs.find((r) => r.id === rootId);
      if (root) return root;
    }
    return runs[0];
  }, [runs, runParam, trace]);

  const selectRun = React.useCallback(
    (run: (typeof runs)[number]) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set('run', run.id);
          return next;
        },
        { replace: true },
      );
      // On narrow screens the inspector stacks below the tree; bring it into view.
      try {
        if (typeof window !== 'undefined' && window.matchMedia?.('(max-width: 1279px)').matches) {
          window.setTimeout(() => {
            document.getElementById('run-inspector')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }, 30);
        }
      } catch {
        /* matchMedia/scrollIntoView may be absent in test environments */
      }
    },
    [setSearchParams],
  );

  const handleFeedbackCreated = React.useCallback((fb: Feedback) => {
    query.setData((prev) => {
      if (!prev) return prev;
      return { ...prev, feedback: [...prev.feedback.filter((f) => f.id !== fb.id), fb] };
    });
  }, [query]);

  const handleFeedbackDeleted = React.useCallback((feedbackId: string) => {
    query.setData((prev) => {
      if (!prev) return prev;
      return { ...prev, feedback: prev.feedback.filter((f) => f.id !== feedbackId) };
    });
  }, [query]);

  const chooseProject = (id: string) => {
    if (!id) return;
    setSelectedId(id);
    const next = new URLSearchParams(searchParams);
    next.set('project_id', id);
    next.delete('run');
    setSearchParams(next, { replace: true });
  };

  // ---- Project selection needed (deep link without project_id while scope is "all") ----
  if (!projectId) {
    return (
      <div data-testid="trace-project-required">
        <PageHeader
          back={{ to: '/traces', label: 'Back to trace explorer' }}
          eyebrow="Trace"
          title={<span className="break-all font-mono text-lg">{shortId(traceId, 12, 8)}</span>}
          description="Trace IDs are scoped to a project. Choose the project this trace belongs to so OpenSmith can resolve it."
        />
        <div className="panel mx-auto max-w-xl p-6 text-center">
          <span className="mx-auto mb-3 inline-flex h-11 w-11 items-center justify-center rounded-xl border border-accent/25 bg-accent-soft text-accent">
            <FolderKanban aria-hidden="true" className="h-5 w-5" />
          </span>
          <h2 className="text-sm font-semibold text-ink">Choose a project to open this trace</h2>
          <p className="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-muted">
            The sidebar scope is currently <span className="font-medium text-ink">All projects</span>. Pick a specific project below —
            traces are fetched with an explicit <code className="font-mono text-[11px]">project_id</code>.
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
              <label htmlFor="trace-project-picker" className="mb-1.5 block text-xs font-medium text-ink">
                Project
              </label>
              <Select
                id="trace-project-picker"
                aria-label="Select project"
                value=""
                onChange={(e) => chooseProject(e.target.value)}
                data-testid="trace-project-select"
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
              <Link to="/traces">Back to trace explorer</Link>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  // ---- Loading ----
  if (query.initialLoading && !data) {
    return (
      <div>
        <PageHeader back={{ to: '/traces', label: 'Back to trace explorer' }} title="Loading trace…" description="Fetching the trace, its runs and feedback." />
        <TraceDetailSkeleton />
      </div>
    );
  }

  // ---- Error without data ----
  if (query.error && !data) {
    const notFound = query.error instanceof ApiError && (query.error.status === 404 || query.error.status === 400 || query.error.status === 422);
    return (
      <div>
        <PageHeader
          back={{ to: '/traces', label: 'Back to trace explorer' }}
          eyebrow="Trace"
          title={<span className="break-all font-mono text-lg">{shortId(traceId, 12, 8)}</span>}
          description={effectiveProject ? `Project: ${effectiveProject.name}` : 'Trace detail'}
        />
        <ErrorState
          title={notFound ? 'Trace not found in this project' : 'Could not load this trace'}
          message={
            notFound
              ? `We couldn't find trace ${shortId(traceId, 12, 6)} in ${effectiveProject?.name ?? 'the selected project'}. It may belong to another project, have been removed by retention, or not be persisted yet.`
              : getErrorMessage(query.error)
          }
          onRetry={query.reload}
          testId="trace-error"
        >
          <div className="mt-4 flex flex-wrap justify-center gap-2">
            <Button asChild variant="secondary" size="sm" icon={<ArrowLeft aria-hidden="true" className="h-3.5 w-3.5" />}>
              <Link to="/traces">Back to trace explorer</Link>
            </Button>
          </div>
          {notFound && (
            <p className="mt-3 max-w-lg text-2xs leading-relaxed text-faint">
              Tip: switch the project scope in the sidebar, or open this trace from the Trace explorer to carry the correct
              project context in the link.
            </p>
          )}
        </ErrorState>
      </div>
    );
  }

  if (!trace || !data) return null;

  const cost = traceCostSummary(trace);
  const tags = trace.tags ?? [];
  const models = trace.models ?? [];
  const runTypes = trace.run_types ?? [];
  const hasMetadata = !isEmptyValue(trace.metadata);
  const meta = data.thread;
  const threadLabel = meta?.title || threadId;

  return (
    <div data-testid="trace-detail">
      <PageHeader
        back={{ to: '/traces', label: 'Back to trace explorer' }}
        eyebrow={
          <span className="flex flex-wrap items-center gap-1.5">
            <Waypoints aria-hidden="true" className="h-3 w-3" />
            Trace
            <span aria-hidden="true">·</span>
            <span>{effectiveProject?.name ?? (trace.project_id ? 'Project' : 'Unknown project')}</span>
            {effectiveProject?.status === 'archived' && (
              <Badge tone="neutral" className="ml-1">
                archived
              </Badge>
            )}
          </span>
        }
        title={
          <span className="flex flex-wrap items-center gap-2.5">
            <span className="break-all" data-testid="trace-name">
              {trace.name}
            </span>
            <StatusBadge status={trace.status} size="md" data-testid="trace-status" />
          </span>
        }
        description="Run tree, payloads, reported tokens, cost estimate and team feedback for this trace."
        actions={
          <>
            <CopyButton
              value={trace.id}
              label="trace ID"
              showLabel
              testId="copy-trace-id"
              className="h-9 rounded-lg border border-line bg-surface-2 px-3 text-xs text-muted hover:border-line-strong hover:bg-surface-3 hover:text-ink"
            />
            {threadId && (
              <Button asChild variant="secondary" icon={<MessagesSquare aria-hidden="true" className="h-3.5 w-3.5" />}>
                <Link to={threadPath(traceProjectId, threadId)} data-testid="trace-thread-link">
                  Open thread
                </Link>
              </Button>
            )}
            <Button
              variant="secondary"
              onClick={query.reload}
              loading={query.loading}
              icon={!query.loading ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh trace"
              data-testid="trace-refresh"
            >
              Refresh
            </Button>
          </>
        }
      />

      {query.error && (
        <div className="mb-4">
          <ErrorState
            compact
            title="Could not refresh this trace"
            message={getErrorMessage(query.error)}
            onRetry={query.reload}
            testId="trace-refresh-error"
          />
        </div>
      )}

      {/* Trace meta strip */}
      <section className="panel mb-4 p-4 sm:p-5" aria-label="Trace details" data-testid="trace-meta">
        <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2 xl:grid-cols-4">
          <MetaItem label="Trace ID" className="sm:col-span-2 xl:col-span-2">
            <span className="flex flex-wrap items-center gap-1.5">
              <span className="break-all font-mono text-[11px] leading-relaxed text-ink/90" data-testid="trace-id">
                {trace.id}
              </span>
              <CopyButton value={trace.id} label="trace ID" testId="copy-trace-id-inline" />
            </span>
          </MetaItem>
          <MetaItem label="Started">
            {trace.start_time ? (
              <span title={trace.start_time}>
                {formatDateTime(trace.start_time)} <span className="text-faint">({formatRelative(trace.start_time)})</span>
              </span>
            ) : (
              <span className="text-faint">—</span>
            )}
          </MetaItem>
          <MetaItem label="Duration">
            <span className="tabular" title={trace.duration_ms !== null ? `${trace.duration_ms} ms` : undefined}>
              {formatDuration(trace.duration_ms)}
            </span>
            {trace.end_time && (
              <span className="mt-0.5 block text-2xs text-faint" title={trace.end_time}>
                ended {formatDateTime(trace.end_time)}
              </span>
            )}
          </MetaItem>
          <MetaItem label="Thread">
            {threadId ? (
              <Link
                to={threadPath(traceProjectId, threadId)}
                className="inline-flex max-w-full items-center gap-1.5 font-mono text-[11px] text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
                title={`Thread ${threadId}`}
              >
                <MessagesSquare aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">{threadLabel || threadId}</span>
              </Link>
            ) : (
              <span className="text-faint">Not part of a thread</span>
            )}
          </MetaItem>
          <MetaItem label="Runs / root run">
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span className="tabular font-medium text-ink">{pluralize(trace.run_count || runs.length, 'run')}</span>
              {trace.root_run_id && (
                <span className="inline-flex items-center gap-1 font-mono text-[10px] text-faint" title={`Root run ${trace.root_run_id}`}>
                  root {shortId(trace.root_run_id, 8, 4)}
                  <CopyButton value={trace.root_run_id} label="root run ID" />
                </span>
              )}
            </span>
            {runTypes.length > 0 && (
              <span className="mt-1 flex flex-wrap gap-1">
                {runTypes.map((rt) => (
                  <span key={rt} className="rounded border border-line bg-surface-2 px-1.5 py-px text-[10px] capitalize text-muted">
                    {rt}
                  </span>
                ))}
              </span>
            )}
          </MetaItem>
          <MetaItem label="Tokens">
            {trace.token_usage ? (
              <>
                <span className="tabular font-medium text-ink" title={`${formatNumber(trace.token_usage.total_tokens)} tokens`}>
                  {formatNumber(trace.token_usage.total_tokens)}
                </span>
                <span className="ml-1.5 text-2xs text-faint">
                  {formatCompact(trace.token_usage.input_tokens)} in · {formatCompact(trace.token_usage.output_tokens)} out
                </span>
              </>
            ) : (
              <span className="text-faint">No usage reported</span>
            )}
          </MetaItem>
          <MetaItem label="Cost estimate">
            <span className={cost.tone === 'warning' ? 'font-medium text-warning' : 'font-medium text-ink'}>{cost.main}</span>
            <span className="mt-0.5 block text-2xs leading-relaxed text-faint">{cost.sub}</span>
          </MetaItem>
          <MetaItem label="Models" className="sm:col-span-2 xl:col-span-2">
            {models.length === 0 ? (
              <span className="text-faint">No model reported</span>
            ) : (
              <span className="flex flex-wrap gap-1">
                {models.map((model) => (
                  <span key={model} className="rounded-md border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-muted">
                    {model}
                  </span>
                ))}
              </span>
            )}
          </MetaItem>
          <MetaItem label="Tags" className="sm:col-span-2 xl:col-span-2">
            {tags.length === 0 ? (
              <span className="text-faint">No tags</span>
            ) : (
              <span className="flex flex-wrap gap-1">
                {tags.map((tag) => (
                  <Badge key={tag} tone="accent">
                    {tag}
                  </Badge>
                ))}
              </span>
            )}
          </MetaItem>
        </dl>

        {hasMetadata && (
          <details className="group mt-4 border-t border-line pt-3" data-testid="trace-metadata-details">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 rounded-lg py-1 text-xs font-medium text-muted transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-1.5">
                <ListTree aria-hidden="true" className="h-3.5 w-3.5 text-faint" />
                Trace metadata
                <span className="rounded border border-line bg-surface-2 px-1.5 py-px font-mono text-[10px] text-faint">
                  {Object.keys(trace.metadata ?? {}).length} keys
                </span>
              </span>
              <span className="text-2xs text-faint group-open:hidden">Show</span>
            </summary>
            <div className="mt-2.5">
              <JsonBlock
                value={trace.metadata}
                label="Trace metadata"
                copyLabel="trace metadata JSON"
                maxHeightClass="max-h-[320px]"
                testId="trace-metadata"
              />
              <p className="mt-1.5 text-2xs leading-relaxed text-faint">
                Derived summary from the trace aggregate — run metadata remains authoritative for individual runs.
              </p>
            </div>
          </details>
        )}
      </section>

      {trace.status === 'running' && (
        <div className="mb-4 flex items-start gap-2 rounded-xl border border-info/30 bg-info-soft/50 px-3.5 py-2.5 text-xs leading-relaxed text-info">
          <span aria-hidden="true" className="mt-1 h-1.5 w-1.5 shrink-0 animate-pulse-dot rounded-full bg-info" />
          <span>
            This trace is still <span className="font-medium">running</span>. The trace end time and duration may be incomplete until
            every run reaches a terminal state.
          </span>
        </div>
      )}

      {/* Run tree + inspector */}
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,440px)_minmax(0,1fr)]">
        <section
          className="panel flex min-h-0 flex-col overflow-hidden xl:sticky xl:top-[72px] xl:max-h-[calc(100vh-92px)]"
          aria-label="Run tree"
          data-testid="run-tree-panel"
        >
          <h2 className="sr-only">Run tree</h2>
          <RunTree runs={runs} selectedRunId={selectedRun?.id ?? null} onSelect={selectRun} />
        </section>

        <div className="min-w-0">
          {selectedRun ? (
            <RunInspector
              key={selectedRun.id}
              run={selectedRun}
              trace={trace}
              runs={runs}
              feedback={data.feedback}
              projectId={traceProjectId}
              canManage={canManage}
              onSelectRun={selectRun}
              onFeedbackCreated={handleFeedbackCreated}
              onFeedbackDeleted={handleFeedbackDeleted}
            />
          ) : (
            <div className="panel p-5">
              <EmptyState
                icon={ListTree}
                title="No run selected"
                description="This trace has no runs to inspect yet. Runs appear once the ingestion worker persists them."
                testId="trace-no-runs"
              />
            </div>
          )}
        </div>
      </div>

      {trace.status === 'failed' && (
        <div className="mt-4 flex items-start gap-2 rounded-xl border border-danger/25 bg-danger-soft/40 px-3.5 py-2.5 text-xs leading-relaxed text-muted">
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-danger" />
          <span>
            At least one run in this trace failed. Select runs marked <span className="font-medium text-danger">Failed</span> in the tree
            and open the <span className="font-medium text-ink">Error</span> tab to inspect what happened.
          </span>
        </div>
      )}
      <span className="sr-only" role="status" aria-live="polite">
        {data.feedback.length} feedback row{data.feedback.length === 1 ? '' : 's'} on this trace
      </span>
    </div>
  );
}
