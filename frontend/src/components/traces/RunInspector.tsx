import * as React from 'react';
import { Link } from 'react-router-dom';
import {
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Braces,
  CheckCircle2,
  CircleDollarSign,
  Clock3,
  Coins,
  ExternalLink,
  FileInput,
  FileOutput,
  Info,
  ListChecks,
  MessageSquare,
  Parentheses,
  ShieldAlert,
  Tag,
} from 'lucide-react';
import { cn } from '@/lib/cn';
import {
  formatCost,
  formatDateTime,
  formatDuration,
  formatNumber,
  formatRelative,
  formatTime,
  humanize,
  isEmptyValue as emptyValue,
} from '@/lib/format';
import { threadPath } from '@/lib/links';
import type { CostEstimate, Feedback, Run, RunEvent, TraceSummary } from '@/lib/types';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { RunTypeGlyph, runTypeMeta } from '@/components/ui/run-type';
import { CopyButton } from '@/components/ui/copy-button';
import { JsonBlock } from '@/components/ui/json-block';
import { EmptyState } from '@/components/ui/states';
import { FeedbackPanel } from './FeedbackPanel';

type InspectorTab = 'overview' | 'inputs' | 'outputs' | 'error' | 'events' | 'metadata' | 'usage' | 'feedback';

export interface RunInspectorProps {
  run: Run;
  trace: TraceSummary;
  runs: Run[];
  feedback: Feedback[];
  projectId: string;
  canManage: boolean;
  onSelectRun: (run: Run) => void;
  onFeedbackCreated: (feedback: Feedback) => void;
  onFeedbackDeleted: (feedbackId: string) => void;
}

function DetailRow({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={cn('min-w-0', className)}>
      <dt className="mono-label mb-1">{label}</dt>
      <dd className="min-w-0 break-words text-xs text-ink/90">{children}</dd>
    </div>
  );
}

function InlineId({ value, label }: { value: string; label: string }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1">
      <span className="truncate font-mono text-[11px] text-muted" title={value}>
        {value}
      </span>
      <CopyButton value={value} label={label} />
    </span>
  );
}

function costStatusBadge(cost: CostEstimate): { label: string; tone: 'success' | 'warning' | 'neutral' } {
  if (cost.status === 'estimated') return { label: 'Estimated', tone: 'success' };
  if (cost.status === 'unpriced') return { label: 'Unpriced', tone: 'warning' };
  return { label: 'Not applicable', tone: 'neutral' };
}

/**
 * Compact cost/token summary shown on the Overview tab so the most important
 * "what did this cost?" facts are visible without switching tabs. Uses the same
 * test ids as the full Usage tab; only one tab is mounted at a time.
 */
function OverviewCost({ cost }: { cost: CostEstimate | null | undefined }) {
  if (!cost) {
    return (
      <div className="rounded-xl border border-line bg-surface-2/40 p-4" data-testid="cost-panel">
        <p className="eyebrow mb-2">Cost estimate</p>
        <p className="text-xs text-faint">No cost estimate reported for this run.</p>
        <p className="mt-1.5 tabular text-xl font-semibold tracking-[-0.02em] text-faint" data-testid="cost-value">
          —
        </p>
      </div>
    );
  }
  const status = costStatusBadge(cost);
  const estimated = cost.status === 'estimated' && typeof cost.estimated_cost === 'number';
  const value = estimated ? formatCost(cost.estimated_cost) : '—';
  return (
    <div
      className={cn(
        'rounded-xl border p-4',
        cost.status === 'estimated'
          ? 'border-accent/25 bg-accent-soft/40'
          : cost.status === 'unpriced'
            ? 'border-warning/30 bg-warning-soft/40'
            : 'border-line bg-surface-2/40',
      )}
      data-testid="cost-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="eyebrow">Cost estimate</p>
        <Badge tone={status.tone} dot>
          {status.label}
        </Badge>
      </div>
      <p
        className={cn('mt-1.5 tabular text-xl font-semibold tracking-[-0.02em]', estimated ? 'text-ink' : 'text-faint')}
        data-testid="cost-value"
      >
        {value}
        {estimated && <span className="ml-1.5 text-xs font-normal text-muted">{cost.currency ?? 'USD'}</span>}
      </p>
      {cost.status === 'unpriced' && (
        <p className="mt-1.5 break-words text-2xs leading-relaxed text-warning">
          {cost.reason || 'The model or token breakdown was not available for pricing.'}
        </p>
      )}
      {cost.status === 'not_applicable' && (
        <p className="mt-1.5 break-words text-2xs leading-relaxed text-muted">
          {cost.reason || 'Cost estimation does not apply to this run.'}
        </p>
      )}
      <p className="mt-2 text-2xs leading-relaxed text-faint">
        {cost.price_version && (
          <>
            Price version <span className="font-mono text-muted">{cost.price_version}</span> ·{' '}
          </>
        )}
        Estimate only — not an actual provider bill.
      </p>
    </div>
  );
}

function priceValue(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return `$${value.toFixed(4).replace(/0+$/, '').replace(/\.$/, '')} / 1M`;
}

function EventsSection({ events }: { events: RunEvent[] }) {
  if (events.length === 0) {
    return (
      <EmptyState
        compact
        icon={ListChecks}
        title="No events recorded"
        description="Lifecycle events appended by the SDK or OTLP tracing (steps, tool calls, exceptions) will appear here in order."
        testId="run-events-empty"
      />
    );
  }
  return (
    <ol className="relative space-y-3" data-testid="run-events">
      {events.map((event, index) => (
        <li key={event.event_id ?? `${event.name}-${index}`} className="relative flex gap-3" data-testid="run-event">
          <div className="flex flex-col items-center pt-1.5">
            <span aria-hidden="true" className="h-2 w-2 rounded-full border border-accent/60 bg-accent/40" />
            {index < events.length - 1 && <span aria-hidden="true" className="mt-1 w-px flex-1 bg-line" />}
          </div>
          <div className="min-w-0 flex-1 rounded-xl border border-line bg-surface-2/40 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-ink" data-testid="run-event-name">
                  {event.name || 'Unnamed event'}
                </span>
                {event.event_id && (
                  <span className="truncate font-mono text-[10px] text-faint" title={event.event_id}>
                    {event.event_id}
                  </span>
                )}
              </div>
              <span className="shrink-0 font-mono text-[10px] text-faint" title={formatDateTime(event.time)}>
                {event.time ? `${formatTime(event.time)} · ${formatRelative(event.time)}` : 'no timestamp'}
              </span>
            </div>
            {!emptyValue(event.attributes) && (
              <JsonBlock
                value={event.attributes}
                label="Attributes"
                copyLabel="event attributes"
                className="mt-2.5"
                maxHeightClass="max-h-[240px]"
                testId="run-event-attributes"
              />
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

function CostSection({ cost, run }: { cost: CostEstimate | null | undefined; run: Run }) {
  if (!cost) {
    return (
      <EmptyState
        compact
        icon={CircleDollarSign}
        title="No cost estimate reported"
        description="This run does not include a cost_estimate object. OpenSmith does not invent a price when none was computed."
        testId="cost-empty"
      />
    );
  }
  const status = costStatusBadge(cost);
  const pricing = cost.pricing && typeof cost.pricing === 'object' ? cost.pricing : null;
  const billable = cost.billable && typeof cost.billable === 'object' ? cost.billable : null;
  const hasPricing = pricing && Object.values(pricing).some((v) => typeof v === 'number');
  const hasBillable = billable && Object.values(billable).some((v) => typeof v === 'number');
  return (
    <div className="space-y-3" data-testid="cost-panel">
      <div
        className={cn(
          'rounded-xl border p-4',
          cost.status === 'estimated'
            ? 'border-accent/25 bg-accent-soft/50'
            : cost.status === 'unpriced'
              ? 'border-warning/30 bg-warning-soft/50'
              : 'border-line bg-surface-2/50',
        )}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="eyebrow">Cost estimate</span>
          <Badge tone={status.tone} dot>
            {status.label}
          </Badge>
        </div>
        <p
          className={cn(
            'mt-2 tabular text-2xl font-semibold tracking-[-0.03em]',
            cost.status === 'estimated' ? 'text-ink' : 'text-faint',
          )}
          data-testid="cost-value"
        >
          {cost.status === 'estimated' && typeof cost.estimated_cost === 'number'
            ? formatCost(cost.estimated_cost)
            : '—'}
          {cost.status === 'estimated' && cost.estimated_cost !== null && (
            <span className="ml-1.5 text-xs font-normal text-muted">{cost.currency ?? 'USD'}</span>
          )}
        </p>
        {cost.status === 'unpriced' && (
          <p className="mt-2 flex items-start gap-2 rounded-lg border border-warning/25 bg-warning-soft/60 px-2.5 py-2 text-xs leading-relaxed text-warning" data-testid="cost-unpriced-reason">
            <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="break-words">
              <span className="font-medium">No estimate available.</span>{' '}
              {cost.reason || 'The model or token breakdown was not available for pricing.'}
            </span>
          </p>
        )}
        {cost.status === 'not_applicable' && (
          <p className="mt-2 text-xs leading-relaxed text-muted">
            {cost.reason || 'Cost estimation does not apply to this run (for example, no billable model usage).'}
          </p>
        )}
        {cost.basis && <p className="mt-2.5 text-2xs leading-relaxed text-muted">{cost.basis}</p>}
        <p className="mt-2 flex items-start gap-1.5 text-2xs leading-relaxed text-faint">
          <ShieldAlert aria-hidden="true" className="mt-px h-3 w-3 shrink-0" />
          OpenSmith reference-price estimate only — not an actual provider bill. Actual billed cost is external.
        </p>
      </div>

      <dl className="grid gap-x-4 gap-y-3 rounded-xl border border-line bg-surface-2/40 p-4 sm:grid-cols-2">
        <DetailRow label="Currency">{cost.currency ?? 'USD'}</DetailRow>
        <DetailRow label="Price version">{cost.price_version ?? '—'}</DetailRow>
        <DetailRow label="Price source">{cost.price_source ?? '—'}</DetailRow>
        <DetailRow label="Estimated at">
          {cost.estimated_at ? (
            <span title={cost.estimated_at}>
              {formatDateTime(cost.estimated_at)} <span className="text-faint">({formatRelative(cost.estimated_at)})</span>
            </span>
          ) : (
            '—'
          )}
        </DetailRow>
        <DetailRow label="Source URL" className="sm:col-span-2">
          {cost.source_url ? (
            <a
              href={cost.source_url}
              target="_blank"
              rel="noopener noreferrer nofollow"
              className="inline-flex items-center gap-1 break-all text-accent underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
            >
              {cost.source_url}
              <ExternalLink aria-hidden="true" className="h-3 w-3 shrink-0" />
            </a>
          ) : (
            '—'
          )}
        </DetailRow>
      </dl>

      {(hasPricing || hasBillable) && (
        <div className="grid gap-3 sm:grid-cols-2">
          {hasPricing && pricing && (
            <div className="rounded-xl border border-line bg-surface-2/40 p-4">
              <p className="eyebrow mb-2.5">Reference unit prices</p>
              <dl className="space-y-2 text-xs">
                {[
                  ['Input', pricing.input_price_per_million],
                  ['Output', pricing.output_price_per_million],
                  ['Cached input', pricing.cached_input_price_per_million],
                ].map(([label, value]) => (
                  <div key={String(label)} className="flex items-center justify-between gap-3">
                    <dt className="text-muted">{label}</dt>
                    <dd className="font-mono text-[11px] text-ink/90">{priceValue(value)}</dd>
                  </div>
                ))}
              </dl>
            </div>
          )}
          {hasBillable && billable && (
            <div className="rounded-xl border border-line bg-surface-2/40 p-4">
              <p className="eyebrow mb-2.5">Billable token basis</p>
              <dl className="space-y-2 text-xs">
                {[
                  ['Uncached input', billable.uncached_input_tokens],
                  ['Cached input', billable.cached_input_tokens],
                  ['Output', billable.output_tokens],
                ].map(([label, value]) => (
                  <div key={String(label)} className="flex items-center justify-between gap-3">
                    <dt className="text-muted">{label}</dt>
                    <dd className="tabular font-mono text-[11px] text-ink/90">
                      {typeof value === 'number' ? formatNumber(value) : '—'}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          )}
        </div>
      )}

      {run.token_usage && (
        <p className="text-2xs leading-relaxed text-faint">
          Estimate computed from reported token usage ({formatNumber(run.token_usage.total_tokens)} tokens). Cached and reasoning
          tokens are subsets of input and output respectively and are not added again.
        </p>
      )}
    </div>
  );
}

export function RunInspector({
  run,
  trace,
  runs,
  feedback,
  projectId,
  canManage,
  onSelectRun,
  onFeedbackCreated,
  onFeedbackDeleted,
}: RunInspectorProps) {
  const [tab, setTab] = React.useState<InspectorTab>('overview');
  const meta = runTypeMeta(run.run_type);
  const runFeedbackCount = React.useMemo(() => feedback.filter((fb) => fb.run_id === run.id).length, [feedback, run.id]);
  const events = run.events ?? [];
  const tags = run.tags ?? [];
  const parent = run.parent_run_id ? runs.find((r) => r.id === run.parent_run_id) ?? null : null;
  const threadId = run.thread_id ?? trace.thread_id ?? null;
  const traceProject = run.project_id || trace.project_id || projectId;
  const usage = run.token_usage;
  const triggerClass = (key: InspectorTab, extra?: React.ReactNode) => (
    <TabsTrigger value={key} aria-label={humanize(key)} data-testid={`run-tab-${key}`} className="gap-1.5">
      {extra}
      {humanize(key)}
    </TabsTrigger>
  );

  return (
    <div className="panel overflow-hidden" data-testid="run-inspector" id="run-inspector">
      {/* Selected run header */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-4 py-3.5 sm:px-5">
        <div className="flex min-w-0 items-start gap-2.5">
          <RunTypeGlyph type={run.run_type} className="mt-0.5 h-8 w-8 rounded-lg" />
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="break-all text-sm font-semibold tracking-[-0.01em] text-ink" data-testid="run-inspector-title">
                {run.name}
              </h2>
              <StatusBadge status={run.status} data-testid="run-inspector-status" />
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-faint">
              <span className="font-mono">{meta.label}</span>
              {run.model && (
                <>
                  <span aria-hidden="true">·</span>
                  <span className="font-mono text-muted">{run.model}</span>
                </>
              )}
              <span aria-hidden="true">·</span>
              <span>{formatDuration(run.duration_ms)}</span>
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-1 text-2xs text-faint">
              <span className="font-mono">run</span>
              <InlineId value={run.id} label="run ID" />
            </div>
          </div>
        </div>
      </div>

      <Tabs value={tab} onValueChange={(value) => setTab(value as InspectorTab)}>
        <div className="border-b border-line px-3 py-2.5 sm:px-4">
          {/* Wrap instead of horizontal scroll so all 8 sections (including
              Feedback) stay discoverable at 1440px and on narrower screens. */}
          <TabsList className="w-full flex-wrap justify-start" aria-label="Run inspector sections">
            {triggerClass('overview', <Info aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass('inputs', <FileInput aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass('outputs', <FileOutput aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass(
              'error',
              <AlertTriangle aria-hidden="true" className={cn('h-3.5 w-3.5', run.error && 'text-danger')} />,
            )}
            {triggerClass('events', <ListChecks aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass('metadata', <Braces aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass('usage', <Coins aria-hidden="true" className="h-3.5 w-3.5" />)}
            {triggerClass('feedback', <MessageSquare aria-hidden="true" className="h-3.5 w-3.5" />)}
          </TabsList>
        </div>

        <div className="px-4 py-4 sm:px-5 sm:py-5">
          {/* Overview */}
          <TabsContent value="overview" className="mt-0" data-testid="run-tab-panel-overview">
            <div className="grid gap-x-5 gap-y-4 sm:grid-cols-2">
              <DetailRow label="Run name">{run.name}</DetailRow>
              <DetailRow label="Run type">
                <span className="inline-flex items-center gap-1.5">
                  <span className={cn('inline-flex', meta.className)}>
                    <meta.Icon aria-hidden="true" className="h-3.5 w-3.5" />
                  </span>
                  {meta.label}
                  <span className="font-mono text-[10px] text-faint">({run.run_type})</span>
                </span>
              </DetailRow>
              <DetailRow label="Status">
                <StatusBadge status={run.status} />
              </DetailRow>
              <DetailRow label="Source">
                <span className="font-mono text-[11px]">{run.source ?? '—'}</span>
              </DetailRow>
              <DetailRow label="Run ID">
                <InlineId value={run.id} label="run ID" />
              </DetailRow>
              <DetailRow label="Trace ID">
                <InlineId value={run.trace_id || trace.id} label="trace ID" />
              </DetailRow>
              <DetailRow label="Model / provider">
                {run.model ? (
                  <span>
                    <span className="font-mono text-[11px] text-ink/90">{run.model}</span>
                    {run.provider && <span className="ml-1.5 rounded border border-line bg-surface-2 px-1.5 py-px text-[10px] text-faint">{run.provider}</span>}
                  </span>
                ) : (
                  <span className="text-faint">Not reported</span>
                )}
              </DetailRow>
              <DetailRow label="Thread">
                {threadId ? (
                  <Link
                    to={threadPath(traceProject, threadId)}
                    className="inline-flex items-center gap-1 font-mono text-[11px] text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
                  >
                    {threadId}
                    <ArrowUpRight aria-hidden="true" className="h-3 w-3" />
                  </Link>
                ) : (
                  <span className="text-faint">Not part of a thread</span>
                )}
              </DetailRow>
              <DetailRow label="Parent run">
                {!run.parent_run_id ? (
                  <span className="inline-flex items-center gap-1.5 text-xs text-muted">
                    <Parentheses aria-hidden="true" className="h-3.5 w-3.5 text-faint" />
                    Root run (no parent)
                  </span>
                ) : parent ? (
                  <button
                    type="button"
                    onClick={() => onSelectRun(parent)}
                    className="inline-flex max-w-full items-center gap-1.5 rounded text-xs text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                    data-testid="parent-run-link"
                  >
                    <span className="truncate">{parent.name}</span>
                    <span className="shrink-0 font-mono text-[10px] text-faint">{parent.id.slice(0, 8)}</span>
                  </button>
                ) : (
                  <span className="inline-flex flex-wrap items-center gap-1.5 text-xs text-warning" data-testid="parent-missing">
                    <AlertTriangle aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
                    Parent not received
                    <span className="font-mono text-[10px] text-faint">{run.parent_run_id}</span>
                  </span>
                )}
              </DetailRow>
              <DetailRow label="Started">
                <span title={run.start_time ?? undefined}>
                  {run.start_time ? formatDateTime(run.start_time) : '—'}
                  {run.start_time && <span className="ml-1.5 text-faint">({formatRelative(run.start_time)})</span>}
                </span>
              </DetailRow>
              <DetailRow label="Ended">
                {run.end_time ? (
                  <span title={run.end_time}>
                    {formatDateTime(run.end_time)}
                    <span className="ml-1.5 text-faint">({formatRelative(run.end_time)})</span>
                  </span>
                ) : (
                  <span className="text-faint">{run.status === 'running' || run.status === 'pending' ? 'Still running' : 'Not recorded'}</span>
                )}
              </DetailRow>
              <DetailRow label="Duration">
                <span className="tabular" title={run.duration_ms !== null ? `${run.duration_ms} ms` : undefined}>
                  {formatDuration(run.duration_ms)}
                </span>
              </DetailRow>
              <DetailRow label="Tags">
                {tags.length === 0 ? (
                  <span className="text-faint">No tags</span>
                ) : (
                  <span className="flex flex-wrap gap-1">
                    {tags.map((tag) => (
                      <Badge key={tag} tone="neutral">
                        <Tag aria-hidden="true" className="h-2.5 w-2.5" />
                        {tag}
                      </Badge>
                    ))}
                  </span>
                )}
              </DetailRow>
              <DetailRow label="Created">
                <span title={run.created_at ?? undefined}>{run.created_at ? formatDateTime(run.created_at) : '—'}</span>
              </DetailRow>
              <DetailRow label="Updated">
                <span title={run.updated_at ?? undefined}>{run.updated_at ? formatDateTime(run.updated_at) : '—'}</span>
              </DetailRow>
            </div>

            {run.error && (
              <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft/60 px-3.5 py-3" data-testid="overview-error-callout">
                <div className="flex min-w-0 items-start gap-2.5">
                  <AlertCircle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                  <div className="min-w-0">
                    <p className="text-xs font-medium text-danger">This run reported an error</p>
                    <p className="mt-0.5 break-words text-2xs leading-relaxed text-muted">
                      {typeof run.error.message === 'string' && run.error.message ? run.error.message : 'No error message was provided.'}
                    </p>
                    {(run.error.type || (run.error.code !== undefined && run.error.code !== null)) && (
                      <div className="mt-1.5 flex flex-wrap gap-1.5">
                        {run.error.type && <Badge tone="danger">type: {String(run.error.type)}</Badge>}
                        {run.error.code !== undefined && run.error.code !== null && (
                          <Badge tone="danger">code: {String(run.error.code)}</Badge>
                        )}
                      </div>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setTab('error')}
                  className="shrink-0 rounded text-2xs font-medium text-danger underline underline-offset-2 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/50"
                >
                  Inspect error
                </button>
              </div>
            )}

            {/* At-a-glance tokens + cost: visible before opening the Usage tab */}
            <div className="mt-4 grid gap-3 sm:grid-cols-2" data-testid="overview-usage">
              <div className="rounded-xl border border-line bg-surface-2/40 p-4" data-testid="overview-tokens">
                <p className="eyebrow mb-2">Reported tokens</p>
                {usage ? (
                  <>
                    <p className="tabular text-xl font-semibold tracking-[-0.02em] text-ink">{formatNumber(usage.total_tokens)}</p>
                    <p className="mt-1 text-2xs leading-relaxed text-faint">
                      {formatNumber(usage.input_tokens)} in · {formatNumber(usage.output_tokens)} out
                      {usage.cached_tokens > 0 ? ` · ${formatNumber(usage.cached_tokens)} cached` : ''}
                    </p>
                  </>
                ) : (
                  <p className="text-xs leading-relaxed text-faint">No token usage was reported for this run.</p>
                )}
              </div>
              <OverviewCost cost={run.cost_estimate} />
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-3.5 text-2xs text-faint">
              <Clock3 aria-hidden="true" className="h-3 w-3" />
              <span>
                Run {Math.max(1, runs.findIndex((r) => r.id === run.id) + 1)} of {runs.length} in this trace
              </span>
              <span aria-hidden="true">·</span>
              <span className="font-mono">{meta.label.toLowerCase()}</span>
            </div>
          </TabsContent>

          {/* Inputs */}
          <TabsContent value="inputs" className="mt-0" data-testid="run-tab-panel-inputs">
            <JsonBlock
              value={run.inputs}
              label="Inputs"
              copyLabel="inputs JSON"
              emptyLabel="No inputs recorded for this run."
              maxHeightClass="max-h-[560px]"
              testId="run-inputs"
            />
          </TabsContent>

          {/* Outputs */}
          <TabsContent value="outputs" className="mt-0" data-testid="run-tab-panel-outputs">
            <JsonBlock
              value={run.outputs}
              label="Outputs"
              copyLabel="outputs JSON"
              emptyLabel="No outputs recorded for this run."
              maxHeightClass="max-h-[560px]"
              testId="run-outputs"
            />
          </TabsContent>

          {/* Error */}
          <TabsContent value="error" className="mt-0" data-testid="run-tab-panel-error">
            {run.error ? (
              <div className="space-y-3">
                <div className="rounded-xl border border-danger/30 bg-danger-soft/60 p-4">
                  <div className="flex items-start gap-2.5">
                    <AlertCircle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
                    <div className="min-w-0">
                      <p className="text-xs font-semibold text-danger">Error reported by this run</p>
                      <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink" data-testid="run-error-message">
                        {typeof run.error.message === 'string' && run.error.message
                          ? run.error.message
                          : 'The run reported an error without a message.'}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        {run.error.type && <Badge tone="danger">type: {String(run.error.type)}</Badge>}
                        {run.error.code !== undefined && run.error.code !== null && <Badge tone="danger">code: {String(run.error.code)}</Badge>}
                      </div>
                    </div>
                  </div>
                </div>
                <JsonBlock
                  value={run.error}
                  label="Error object"
                  copyLabel="error JSON"
                  emptyLabel="No error details recorded."
                  maxHeightClass="max-h-[360px]"
                  testId="run-error"
                />
              </div>
            ) : (
              <EmptyState
                compact
                icon={CheckCircle2}
                title="No error recorded"
                description="This run did not report an error. Failed runs expose their message, type, code and stack here."
                testId="run-error-empty"
              />
            )}
          </TabsContent>

          {/* Events */}
          <TabsContent value="events" className="mt-0" data-testid="run-tab-panel-events">
            <div className="mb-3 flex items-center justify-between gap-2">
              <p className="text-2xs text-faint">
                {events.length} event{events.length === 1 ? '' : 's'} appended in arrival order
              </p>
            </div>
            <EventsSection events={events} />
          </TabsContent>

          {/* Metadata */}
          <TabsContent value="metadata" className="mt-0" data-testid="run-tab-panel-metadata">
            <div className="space-y-3">
              {tags.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="mono-label mr-1">Tags</span>
                  {tags.map((tag) => (
                    <Badge key={tag} tone="accent">
                      {tag}
                    </Badge>
                  ))}
                </div>
              )}
              <JsonBlock
                value={run.metadata}
                label="Metadata"
                copyLabel="metadata JSON"
                emptyLabel="No metadata recorded for this run."
                maxHeightClass="max-h-[560px]"
                testId="run-metadata"
              />
            </div>
          </TabsContent>

          {/* Usage & cost */}
          <TabsContent value="usage" className="mt-0" data-testid="run-tab-panel-usage">
            <div className="space-y-4">
              <div>
                <p className="eyebrow mb-2">Reported token usage</p>
                {usage ? (
                  <dl className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                    {[
                      { label: 'Input', value: usage.input_tokens },
                      { label: 'Output', value: usage.output_tokens },
                      { label: 'Total', value: usage.total_tokens, emphasis: true },
                      { label: 'Cached', value: usage.cached_tokens },
                      { label: 'Reasoning', value: usage.reasoning_tokens },
                    ].map((item) => (
                      <div
                        key={item.label}
                        className={cn(
                          'rounded-xl border px-3 py-2.5',
                          item.emphasis ? 'border-accent/25 bg-accent-soft/40' : 'border-line bg-surface-2/40',
                        )}
                        data-testid={`usage-${item.label.toLowerCase()}`}
                      >
                        <dt className="mono-label">{item.label}</dt>
                        <dd className="mt-1 tabular text-sm font-semibold text-ink">{formatNumber(item.value)}</dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <div className="rounded-xl border border-dashed border-line-strong/70 bg-surface-2/30 px-4 py-4 text-xs text-faint" data-testid="usage-missing">
                    No token usage was reported by this run. Values are reported usage, never inferred or measured by OpenSmith.
                  </div>
                )}
                {usage && (
                  <p className="mt-2 text-2xs leading-relaxed text-faint">
                    Cached tokens are a subset of input tokens and reasoning tokens are a subset of output tokens — they are not
                    added again when computing cost.
                  </p>
                )}
              </div>
              <div>
                <p className="eyebrow mb-2">Cost estimate</p>
                <CostSection cost={run.cost_estimate} run={run} />
              </div>
            </div>
          </TabsContent>

          {/* Feedback */}
          <TabsContent value="feedback" className="mt-0" data-testid="run-tab-panel-feedback">
            <FeedbackPanel
              projectId={traceProject}
              runId={run.id}
              feedback={feedback}
              canManage={canManage}
              onCreated={onFeedbackCreated}
              onDeleted={onFeedbackDeleted}
            />
          </TabsContent>
        </div>
      </Tabs>
      <span className="sr-only" role="status" aria-live="polite">
        {runFeedbackCount} feedback row{runFeedbackCount === 1 ? '' : 's'} for this run
      </span>
    </div>
  );
}
