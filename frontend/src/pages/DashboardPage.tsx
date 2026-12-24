import * as React from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  CircleDollarSign,
  Clock3,
  Gauge,
  Info,
  Layers,
  RefreshCw,
  Timer,
  Waypoints,
  type LucideIcon,
} from 'lucide-react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip as RechartsTooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api, getErrorMessage } from '@/lib/api';
import {
  formatCompact,
  formatCost,
  formatDateTime,
  formatLatency,
  formatLatencyBucket,
  formatNumber,
  formatPercent,
  formatRelative,
  formatBucketLabel,
  formatShortDateTime,
  formatDuration,
  shortId,
} from '@/lib/format';
import { normalizeDashboard } from '@/lib/normalize';
import { tracePath } from '@/lib/links';
import type { DashboardData, TrendPoint } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useProjects } from '@/context/projects';
import { PageHeader } from '@/components/ui/page-header';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Select } from '@/components/ui/input';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { EmptyState, ErrorState, InlineError, Skeleton, TableSkeleton } from '@/components/ui/states';
import { RunTypeGlyph } from '@/components/ui/run-type';
import { cn } from '@/lib/cn';

type RangeValue = '24h' | '7d' | '30d' | 'all';

const RANGE_OPTIONS: { value: RangeValue; label: string; full: string }[] = [
  { value: '24h', label: '24h', full: 'Last 24 hours' },
  { value: '7d', label: '7d', full: 'Last 7 days' },
  { value: '30d', label: '30d', full: 'Last 30 days' },
  { value: 'all', label: 'All', full: 'All time' },
];

function isRange(value: string | null): value is RangeValue {
  return value === '24h' || value === '7d' || value === '30d' || value === 'all';
}

/* ------------------------------- Metric cards ------------------------------ */

const iconTone: Record<string, string> = {
  accent: 'border-accent/25 bg-accent-soft text-accent',
  info: 'border-info/25 bg-info-soft text-info',
  danger: 'border-danger/25 bg-danger-soft text-danger',
  warning: 'border-warning/25 bg-warning-soft text-warning',
  violet: 'border-violet/25 bg-violet-soft text-violet',
  neutral: 'border-line bg-surface-2 text-muted',
};

function MetricCard({
  label,
  value,
  suffix,
  hint,
  icon: Icon,
  tone = 'neutral',
  footer,
  testId,
  className,
}: {
  label: string;
  value: string;
  suffix?: React.ReactNode;
  hint?: React.ReactNode;
  icon: LucideIcon;
  tone?: keyof typeof iconTone;
  footer?: React.ReactNode;
  testId: string;
  className?: string;
}) {
  return (
    <div className={cn('panel group relative overflow-hidden p-4 transition-colors hover:border-line-strong sm:p-5', className)} data-testid={testId}>
      <div className="flex items-start justify-between gap-3">
        <p className="text-xs font-medium text-muted">{label}</p>
        <span className={cn('inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border', iconTone[tone])}>
          <Icon aria-hidden="true" className="h-3.5 w-3.5" />
        </span>
      </div>
      <div className="mt-2.5 flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="tabular text-[1.65rem] font-semibold leading-none tracking-[-0.03em] text-ink" data-testid={`${testId}-value`}>
          {value}
        </span>
        {suffix}
      </div>
      {hint && <div className="mt-2 text-xs leading-relaxed text-muted">{hint}</div>}
      {footer}
    </div>
  );
}

/* --------------------------------- Charts --------------------------------- */

type MetricKey = 'traces' | 'runs' | 'errors' | 'latency' | 'tokens' | 'cost';

interface TrendMetricConfig {
  key: MetricKey;
  label: string;
  short: string;
  color: string;
  getValue: (point: TrendPoint) => number | null;
  format: (value: number | null | undefined) => string;
  axisFormat: (value: number) => string;
  summary: (trends: TrendPoint[]) => string;
  description: string;
}

const TREND_METRICS: TrendMetricConfig[] = [
  {
    key: 'traces',
    label: 'Traces',
    short: 'Traces',
    color: '#34d399',
    getValue: (p) => p.trace_count,
    format: (v) => formatNumber(v ?? null),
    axisFormat: (v) => formatCompact(v),
    summary: (trends) => `${formatNumber(trends.reduce((sum, p) => sum + p.trace_count, 0))} traces in window`,
    description: 'Traces whose start time falls inside each bucket.',
  },
  {
    key: 'runs',
    label: 'Runs',
    short: 'Runs',
    color: '#60a5fa',
    getValue: (p) => p.run_count,
    format: (v) => formatNumber(v ?? null),
    axisFormat: (v) => formatCompact(v),
    summary: (trends) => `${formatNumber(trends.reduce((sum, p) => sum + p.run_count, 0))} runs in window`,
    description: 'Runs whose start time falls inside each bucket.',
  },
  {
    key: 'errors',
    label: 'Error rate',
    short: 'Errors',
    color: '#f87171',
    getValue: (p) => p.error_rate,
    format: (v) => formatPercent(v),
    axisFormat: (v) => `${Math.round(v * 100)}%`,
    summary: (trends) => {
      const withData = trends.filter((p) => p.error_rate !== null);
      if (withData.length === 0) return 'No terminal runs in this window';
      const avg = withData.reduce((sum, p) => sum + (p.error_rate ?? 0), 0) / withData.length;
      return `Avg ${formatPercent(avg)} across ${withData.length} bucket${withData.length === 1 ? '' : 's'} with terminal runs`;
    },
    description: 'Failed ÷ terminal runs per bucket (buckets without terminal runs are gaps).',
  },
  {
    key: 'latency',
    label: 'Avg latency',
    short: 'Latency',
    color: '#fbbf24',
    getValue: (p) => p.avg_latency_ms,
    format: (v) => formatLatency(v),
    axisFormat: (v) => (v >= 1000 ? `${(v / 1000).toFixed(v >= 10_000 ? 0 : 1)}s` : `${Math.round(v)}ms`),
    summary: (trends) => {
      const withData = trends.filter((p) => p.avg_latency_ms !== null);
      if (withData.length === 0) return 'No timed terminal runs in this window';
      const avg = withData.reduce((sum, p) => sum + (p.avg_latency_ms ?? 0), 0) / withData.length;
      return `Mean of bucket averages ${formatLatency(avg)}`;
    },
    description: 'Average end-to-end duration of terminal runs per bucket.',
  },
  {
    key: 'tokens',
    label: 'Tokens',
    short: 'Tokens',
    color: '#a78bfa',
    getValue: (p) => p.total_tokens,
    format: (v) => formatNumber(v ?? null),
    axisFormat: (v) => formatCompact(v),
    summary: (trends) => `${formatCompact(trends.reduce((sum, p) => sum + p.total_tokens, 0))} reported tokens`,
    description: 'Reported input + output tokens across runs in each bucket.',
  },
  {
    key: 'cost',
    label: 'Est. cost',
    short: 'Cost',
    color: '#22d3ee',
    getValue: (p) => p.estimated_cost_usd,
    format: (v) => formatCost(v),
    axisFormat: (v) => (v === 0 ? '$0' : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`),
    summary: (trends) => `${formatCost(trends.reduce((sum, p) => sum + (p.estimated_cost_usd ?? 0), 0))} estimated from priced runs`,
    description: 'Estimated cost of priced runs; unpriced runs are excluded and counted separately.',
  },
];

interface TrendDatum {
  label: string;
  fullLabel: string;
  value: number | null;
}

function TrendTooltip({
  active,
  payload,
  config,
}: {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: TrendDatum }>;
  config: TrendMetricConfig;
}) {
  if (!active || !payload || payload.length === 0) return null;
  const datum = payload[0]?.payload;
  if (!datum) return null;
  return (
    <div className="rounded-xl border border-line-strong bg-surface-2/95 px-3 py-2 shadow-lift backdrop-blur">
      <p className="text-2xs text-faint">{datum.fullLabel}</p>
      <p className="mt-0.5 flex items-center gap-1.5 text-xs font-medium text-ink">
        <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: config.color }} />
        {config.label}: <span className="tabular">{config.format(datum.value)}</span>
      </p>
    </div>
  );
}

function TrendPanel({ data }: { data: DashboardData }) {
  const [metricKey, setMetricKey] = React.useState<MetricKey>('traces');
  const config = TREND_METRICS.find((m) => m.key === metricKey) ?? TREND_METRICS[0];
  const bucket = data.range.bucket;
  const chartData: TrendDatum[] = data.trends.map((point) => ({
    label: formatBucketLabel(point.bucket_start, bucket),
    fullLabel: formatDateTime(point.bucket_start),
    value: config.getValue(point),
  }));
  const hasTrends = data.trends.length > 0 && data.trends.some((p) => p.trace_count > 0 || p.run_count > 0);
  const gradientId = `trend-fill-${config.key}`;

  return (
    <Card data-testid="trend-panel">
      <CardHeader>
        <div>
          <CardTitle>Activity over time</CardTitle>
          <CardDescription>{config.summary(data.trends)}</CardDescription>
        </div>
        <div role="group" aria-label="Trend metric" className="flex max-w-full flex-wrap gap-1 rounded-xl border border-line bg-surface-2/60 p-1">
          {TREND_METRICS.map((m) => (
            <button
              key={m.key}
              type="button"
              onClick={() => setMetricKey(m.key)}
              aria-pressed={metricKey === m.key}
              data-testid={`trend-metric-${m.key}`}
              className={cn(
                'rounded-lg px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
                metricKey === m.key ? 'bg-surface text-ink shadow-[0_1px_2px_rgb(0_0_0/0.25)]' : 'text-muted hover:text-ink',
              )}
            >
              {m.short}
            </button>
          ))}
        </div>
      </CardHeader>
      <CardContent>
        {!hasTrends ? (
          <EmptyState
            compact
            icon={Activity}
            title="No activity in this window"
            description="Once traces are ingested, trace and run volume will appear here as a time series."
            testId="trend-empty"
          />
        ) : (
          <div className="h-[280px] w-full" role="img" aria-label={`${config.label} trend over the selected range`}>
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={chartData} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={config.color} stopOpacity={0.32} />
                    <stop offset="100%" stopColor={config.color} stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke="rgb(var(--line))" strokeDasharray="3 4" vertical={false} />
                <XAxis
                  dataKey="label"
                  tick={{ fill: 'rgb(var(--muted))', fontSize: 10.5 }}
                  tickLine={false}
                  axisLine={{ stroke: 'rgb(var(--line))' }}
                  minTickGap={26}
                  interval="preserveStartEnd"
                  dy={6}
                />
                <YAxis
                  tick={{ fill: 'rgb(var(--muted))', fontSize: 10.5 }}
                  tickLine={false}
                  axisLine={false}
                  width={54}
                  tickFormatter={(v: number) => config.axisFormat(v)}
                  allowDecimals={false}
                />
                <RechartsTooltip
                  content={<TrendTooltip config={config} />}
                  cursor={{ stroke: 'rgb(var(--line-strong))', strokeWidth: 1 }}
                />
                <Area
                  type="monotone"
                  dataKey="value"
                  name={config.label}
                  stroke={config.color}
                  strokeWidth={2}
                  fill={`url(#${gradientId})`}
                  connectNulls
                  dot={false}
                  activeDot={{ r: 3.5, strokeWidth: 2, stroke: 'rgb(var(--surface))', fill: config.color }}
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
        <p className="mt-2 text-2xs leading-relaxed text-faint">
          {config.description} Bucket size: <span className="font-mono">{bucket}</span>.
        </p>
      </CardContent>
    </Card>
  );
}

function ModelDistribution({ data }: { data: DashboardData }) {
  const maxRuns = Math.max(1, ...data.models.map((m) => m.run_count));
  return (
    <Card data-testid="models-panel">
      <CardHeader>
        <div>
          <CardTitle>Model distribution</CardTitle>
          <CardDescription>Run share by reported model in this range</CardDescription>
        </div>
        {data.models.length > 0 && <Badge tone="neutral">{data.models.length} model{data.models.length === 1 ? '' : 's'}</Badge>}
      </CardHeader>
      <CardContent>
        {data.models.length === 0 ? (
          <EmptyState compact icon={Gauge} title="No model usage recorded" description="Runs that report a model name will be broken down here." testId="models-empty" />
        ) : (
          <ul className="space-y-4">
            {data.models.map((m) => {
              const pct = Math.max(2, Math.round((m.run_count / maxRuns) * 100));
              return (
                <li key={`${m.model}-${m.provider ?? ''}`} data-testid="model-row">
                  <div className="flex items-baseline justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-2">
                      <span className="truncate font-mono text-xs font-medium text-ink" title={m.model}>
                        {m.model}
                      </span>
                      {m.provider && (
                        <span className="shrink-0 rounded border border-line bg-surface-2 px-1.5 py-px text-[10px] text-faint">
                          {m.provider}
                        </span>
                      )}
                    </div>
                    <span className="shrink-0 text-xs tabular text-muted">
                      {formatNumber(m.run_count)} run{m.run_count === 1 ? '' : 's'}
                    </span>
                  </div>
                  <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-accent-strong to-accent transition-[width] duration-500"
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-2xs text-faint">
                    <span className="tabular">{formatCompact(m.total_tokens)} tokens</span>
                    <span className="tabular">
                      {m.estimated_cost_usd !== null ? formatCost(m.estimated_cost_usd) : '—'}
                      {m.unpriced_run_count > 0 && (
                        <span className="text-warning"> · {formatNumber(m.unpriced_run_count)} unpriced</span>
                      )}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {data.run_types.length > 0 && (
          <div className="mt-5 border-t border-line pt-4">
            <p className="eyebrow mb-2">Run mix</p>
            <div className="flex flex-wrap gap-1.5">
              {data.run_types.map((rt) => (
                <span
                  key={rt.run_type}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface-2/60 px-2 py-1 text-2xs text-muted"
                >
                  <RunTypeGlyph type={rt.run_type} className="h-4 w-4 rounded border-0 bg-transparent" />
                  <span className="capitalize">{rt.run_type}</span>
                  <span className="tabular font-medium text-ink">{formatNumber(rt.run_count)}</span>
                </span>
              ))}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function shortBucket(leMs: number | null): string {
  if (leMs === null) return '>30s';
  if (leMs >= 1000) return `${leMs / 1000}s`;
  return `${leMs}ms`;
}

function HistogramTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: { name: string; count: number; le: number | null; label: string } }>;
}) {
  if (!active || !payload || payload.length === 0) return null;
  const p = payload[0]?.payload;
  if (!p) return null;
  return (
    <div className="rounded-xl border border-line-strong bg-surface-2/95 px-3 py-2 shadow-lift backdrop-blur">
      <p className="text-2xs text-faint">{p.le === null ? 'Overflow bucket' : 'Cumulative bucket'}</p>
      <p className="mt-0.5 text-xs font-medium text-ink">
        {p.label}: <span className="tabular">{formatNumber(p.count)}</span> run{p.count === 1 ? '' : 's'}
      </p>
    </div>
  );
}

function LatencyHistogram({ data }: { data: DashboardData }) {
  const histogram = data.latency_histogram;
  // API contract: `le_ms` buckets are cumulative (≤ threshold), while the
  // final `le_ms: null` bucket is the NON-cumulative overflow count (> 30s).
  // Therefore the sample total is the largest cumulative bucket plus the
  // overflow count — never the last array element (which is 0 in the common
  // case where no run exceeded 30s, and previously hid the whole chart).
  const cumulativeCounts = histogram.filter((bucket) => bucket.le_ms !== null).map((bucket) => bucket.count);
  const overflowCount = histogram.find((bucket) => bucket.le_ms === null)?.count ?? 0;
  const cumulativeTotal = cumulativeCounts.length > 0 ? Math.max(...cumulativeCounts) : 0;
  const totalSamples = cumulativeTotal + overflowCount;
  const chartData = histogram.map((b) => ({
    name: shortBucket(b.le_ms),
    label: formatLatencyBucket(b.le_ms),
    count: b.count,
    le: b.le_ms,
  }));
  return (
    <Card data-testid="latency-panel">
      <CardHeader>
        <div>
          <CardTitle>Latency distribution</CardTitle>
          <CardDescription>Cumulative buckets over terminal runs with timing ({formatNumber(totalSamples)} samples)</CardDescription>
        </div>
        <span className="rounded-lg border border-line bg-surface-2 px-2 py-1 font-mono text-2xs text-faint">P95 {formatLatency(data.metrics.p95_latency_ms)}</span>
      </CardHeader>
      <CardContent>
        {totalSamples === 0 ? (
          <EmptyState compact icon={Timer} title="No latency samples" description="Latency appears once terminal runs with start and end times are recorded." testId="latency-empty" />
        ) : (
          <div className="h-[240px] w-full" role="img" aria-label="Latency histogram of terminal runs">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData} margin={{ top: 8, right: 4, left: -18, bottom: 0 }} barCategoryGap="18%">
                <CartesianGrid stroke="rgb(var(--line))" strokeDasharray="3 4" vertical={false} />
                <XAxis
                  dataKey="name"
                  tick={{ fill: 'rgb(var(--muted))', fontSize: 9.5 }}
                  tickLine={false}
                  axisLine={{ stroke: 'rgb(var(--line))' }}
                  interval={0}
                  dy={6}
                />
                <YAxis
                  tick={{ fill: 'rgb(var(--muted))', fontSize: 10.5 }}
                  tickLine={false}
                  axisLine={false}
                  width={48}
                  allowDecimals={false}
                  tickFormatter={(v: number) => formatCompact(v)}
                />
                <RechartsTooltip content={<HistogramTooltip />} cursor={{ fill: 'rgb(var(--surface-3) / 0.5)' }} />
                <Bar dataKey="count" name="Runs" radius={[4, 4, 0, 0]} isAnimationActive={false} maxBarSize={38}>
                  {chartData.map((entry, index) => (
                    <Cell key={`${entry.name}-${index}`} fill={entry.le === null ? '#fbbf24' : '#34d399'} fillOpacity={0.88} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
        <p className="mt-2 flex items-start gap-1.5 text-2xs leading-relaxed text-faint">
          <Info aria-hidden="true" className="mt-px h-3 w-3 shrink-0" />
          Buckets are cumulative: each bar counts runs at or below that threshold. The final amber bar counts runs over 30s.
        </p>
      </CardContent>
    </Card>
  );
}

/* ------------------------------ Recent runs ------------------------------- */

function costLabel(run: { cost_estimate?: { status?: string; estimated_cost?: number | null; reason?: string | null } | null }): string {
  const cost = run.cost_estimate;
  if (!cost) return '—';
  if (cost.status === 'estimated' && typeof cost.estimated_cost === 'number') return formatCost(cost.estimated_cost);
  if (cost.status === 'unpriced') return 'unpriced';
  return '—';
}

function RecentRuns({ data }: { data: DashboardData }) {
  return (
    <Card data-testid="recent-runs-panel">
      <CardHeader>
        <div>
          <CardTitle>Recent runs</CardTitle>
          <CardDescription>Latest activity in this scope, newest first</CardDescription>
        </div>
        <Button asChild variant="ghost" size="sm" icon={<ArrowRight aria-hidden="true" className="h-3.5 w-3.5" />}>
          <Link to="/traces">View all traces</Link>
        </Button>
      </CardHeader>
      {data.recent_runs.length === 0 ? (
        <CardContent>
          <EmptyState
            compact
            icon={Layers}
            title="No runs recorded"
            description="Runs ingested through the SDK or OTLP will show up here as the worker persists them."
            testId="recent-runs-empty"
          />
        </CardContent>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-left" aria-label="Recent runs">
            <thead>
              <tr className="border-y border-line bg-surface-2/40 text-2xs uppercase tracking-[0.08em] text-faint">
                <th scope="col" className="px-4 py-2.5 font-medium sm:px-5">Run</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
                <th scope="col" className="px-3 py-2.5 font-medium">Model</th>
                <th scope="col" className="px-3 py-2.5 text-right font-medium">Duration</th>
                <th scope="col" className="px-3 py-2.5 text-right font-medium">Tokens</th>
                <th scope="col" className="px-3 py-2.5 text-right font-medium">Cost</th>
                <th scope="col" className="px-3 py-2.5 text-right font-medium sm:px-5">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {data.recent_runs.map((run) => (
                <tr key={run.id} className="group transition-colors hover:bg-surface-2/50" data-testid="recent-run-row">
                  <td className="px-4 py-2.5 sm:px-5">
                    <div className="flex items-center gap-2.5">
                      <RunTypeGlyph type={run.run_type} />
                      <div className="min-w-0">
                        <Link
                          to={tracePath(run.project_id, run.trace_id, run.id)}
                          className="block max-w-[260px] truncate text-xs font-medium text-ink transition-colors group-hover:text-accent hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 rounded"
                          title={run.name}
                        >
                          {run.name}
                        </Link>
                        <span className="mt-0.5 block font-mono text-[10px] text-faint" title={run.id}>
                          {shortId(run.id, 8, 4)}
                        </span>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-2.5">
                    <StatusBadge status={run.status} />
                  </td>
                  <td className="max-w-[160px] truncate px-3 py-2.5 font-mono text-[11px] text-muted" title={run.model ?? undefined}>
                    {run.model ?? '—'}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right text-xs tabular text-muted" title={run.duration_ms !== null ? `${run.duration_ms} ms` : undefined}>
                    {formatDuration(run.duration_ms)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right text-xs tabular text-muted">
                    {run.token_usage ? formatCompact(run.token_usage.total_tokens) : '—'}
                  </td>
                  <td
                    className={cn(
                      'whitespace-nowrap px-3 py-2.5 text-right text-xs tabular',
                      run.cost_estimate?.status === 'unpriced' ? 'text-warning' : 'text-muted',
                    )}
                    title={run.cost_estimate?.reason ?? run.cost_estimate?.basis ?? undefined}
                  >
                    {costLabel(run)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right text-xs text-muted sm:px-5" title={formatDateTime(run.start_time)}>
                    {run.start_time ? formatRelative(run.start_time) : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/* ------------------------------ Page skeleton ----------------------------- */

function DashboardSkeleton() {
  return (
    <div className="space-y-4" aria-hidden="true" data-testid="dashboard-loading">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 7 }).map((_, i) => (
          <div key={i} className={cn('panel p-5', i === 6 && 'xl:col-span-2')}>
            <Skeleton className="h-3 w-20" />
            <Skeleton className="mt-4 h-7 w-28" />
            <Skeleton className="mt-3 h-3 w-36" />
          </div>
        ))}
      </div>
      <div className="panel p-5">
        <Skeleton className="h-4 w-40" />
        <Skeleton className="mt-2 h-3 w-56" />
        <Skeleton className="mt-5 h-[230px] w-full" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="panel p-5">
          <Skeleton className="h-4 w-36" />
          <div className="mt-5 space-y-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-8 w-full" />
            ))}
          </div>
        </div>
        <div className="panel p-5">
          <Skeleton className="h-4 w-36" />
          <Skeleton className="mt-5 h-[200px] w-full" />
        </div>
      </div>
      <div className="panel overflow-hidden">
        <div className="p-5">
          <Skeleton className="h-4 w-32" />
        </div>
        <TableSkeleton rows={5} cols={6} />
      </div>
    </div>
  );
}

/* ---------------------------------- Page ---------------------------------- */

export default function DashboardPage() {
  useDocumentTitle('Dashboard');
  const [searchParams, setSearchParams] = useSearchParams();
  const { projects, selectedId, setSelectedId } = useProjects();
  const rangeParam = searchParams.get('range');
  const range: RangeValue = isRange(rangeParam) ? rangeParam : '24h';

  const setRange = (next: RangeValue) => {
    const params = new URLSearchParams(searchParams);
    if (next === '24h') params.delete('range');
    else params.set('range', next);
    setSearchParams(params, { replace: true });
  };

  const projectId = selectedId === 'all' ? undefined : selectedId;
  const queryKey = `dashboard:${selectedId}:${range}`;
  const query = useApiQuery(queryKey, (signal) =>
    api
      .get<unknown>('/dashboard', { query: { project_id: projectId, range }, signal })
      .then(normalizeDashboard),
  );
  const data = query.data;

  const totalTokenTitle = data
    ? `Input ${formatNumber(data.metrics.input_tokens)} · Output ${formatNumber(data.metrics.output_tokens)} · Cached ${formatNumber(data.metrics.cached_tokens)} · Reasoning ${formatNumber(data.metrics.reasoning_tokens)}`
    : undefined;

  return (
    <div>
      <PageHeader
        title="Dashboard"
        description="Trace volume, reliability, latency, token usage and estimated spend for the selected scope."
        actions={
          <>
            <label className="flex items-center gap-2 text-xs text-muted">
              <span className="hidden sm:inline">Project</span>
              <Select
                aria-label="Project filter"
                value={selectedId}
                onChange={(e) => setSelectedId(e.target.value)}
                className="h-9 min-w-[150px] text-xs"
                data-testid="dashboard-project-filter"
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
              size="md"
              onClick={query.reload}
              loading={query.loading && Boolean(data)}
              icon={!(query.loading && data) ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh dashboard"
              data-testid="dashboard-refresh"
            >
              <span className="hidden sm:inline">Refresh</span>
            </Button>
          </>
        }
      />

      {/* Controls row */}
      <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div role="group" aria-label="Time range" className="inline-flex w-fit items-center gap-0.5 rounded-xl border border-line bg-surface-2/60 p-1">
          {RANGE_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              onClick={() => setRange(opt.value)}
              aria-pressed={range === opt.value}
              aria-label={opt.full}
              data-testid={`range-${opt.value}`}
              className={cn(
                'rounded-lg px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
                range === opt.value ? 'bg-surface text-ink shadow-[0_1px_2px_rgb(0_0_0/0.25)]' : 'text-muted hover:text-ink',
              )}
            >
              {opt.label}
            </button>
          ))}
        </div>
        {data && (
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-faint" data-testid="dashboard-window">
            <Clock3 aria-hidden="true" className="h-3 w-3" />
            <span>
              {formatShortDateTime(data.range.from)} → {formatShortDateTime(data.range.to)}
            </span>
            <span aria-hidden="true">·</span>
            <span>
              generated <span title={formatDateTime(data.generated_at)}>{formatRelative(data.generated_at)}</span>
            </span>
            <span aria-hidden="true">·</span>
            <span className="font-mono">{data.range.bucket} buckets</span>
          </p>
        )}
      </div>

      {query.initialLoading && <DashboardSkeleton />}

      {query.error && !data && (
        <ErrorState
          title="Could not load the dashboard"
          message={getErrorMessage(query.error)}
          onRetry={query.reload}
          testId="dashboard-error"
        />
      )}

      {data && (
        <div className="space-y-4">
          {query.error && <InlineError message={`Refresh failed: ${getErrorMessage(query.error)}`} onRetry={query.reload} />}

          {/* Primary metrics */}
          <section aria-label="Key metrics" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard
              testId="metric-traces"
              label="Traces"
              value={formatNumber(data.metrics.trace_count)}
              hint={
                <span>
                  {formatNumber(data.metrics.run_count)} run{data.metrics.run_count === 1 ? '' : 's'} in range
                  {data.metrics.running_run_count > 0 && (
                    <>
                      {' '}
                      · <span className="text-info">{formatNumber(data.metrics.running_run_count)} active</span>
                    </>
                  )}
                </span>
              }
              icon={Waypoints}
              tone="accent"
            />
            <MetricCard
              testId="metric-runs"
              label="Runs"
              value={formatNumber(data.metrics.run_count)}
              hint={`${formatNumber(data.metrics.terminal_run_count)} terminal · ${formatNumber(data.metrics.running_run_count)} pending/running`}
              icon={Layers}
              tone="info"
            />
            <MetricCard
              testId="metric-success-rate"
              label="Success rate"
              value={formatPercent(data.metrics.success_rate)}
              hint={
                data.metrics.terminal_run_count === 0
                  ? 'No terminal runs in range'
                  : `${formatNumber(data.metrics.terminal_run_count)} terminal runs in the denominator`
              }
              icon={CheckCircle2}
              tone="accent"
              footer={
                data.metrics.success_rate !== null ? (
                  <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-surface-3" aria-hidden="true">
                    <div
                      className="h-full rounded-full bg-success transition-[width] duration-500"
                      style={{ width: `${Math.max(0, Math.min(100, data.metrics.success_rate * 100))}%` }}
                    />
                  </div>
                ) : undefined
              }
            />
            <MetricCard
              testId="metric-error-rate"
              label="Error rate"
              value={formatPercent(data.metrics.error_rate)}
              hint={
                data.metrics.terminal_run_count === 0
                  ? 'No terminal runs in range'
                  : 'Failed runs ÷ terminal runs; cancelled and interrupted are not errors'
              }
              icon={AlertTriangle}
              tone="danger"
            />
          </section>

          {/* Latency / token / cost */}
          <section aria-label="Latency, tokens and estimated cost" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard
              testId="metric-avg-latency"
              label="Avg latency"
              value={formatLatency(data.metrics.avg_latency_ms)}
              hint={
                <span className="flex flex-wrap gap-x-3 gap-y-0.5">
                  <span>
                    P50 <span className="tabular font-medium text-ink/80">{formatLatency(data.metrics.p50_latency_ms)}</span>
                  </span>
                  <span>
                    P95 <span className="tabular font-medium text-ink/80">{formatLatency(data.metrics.p95_latency_ms)}</span>
                  </span>
                </span>
              }
              icon={Gauge}
              tone="warning"
            />
            <MetricCard
              testId="metric-tokens"
              label="Total tokens"
              value={formatCompact(data.metrics.total_tokens)}
              hint={
                <span title={totalTokenTitle}>
                  {formatCompact(data.metrics.input_tokens)} in · {formatCompact(data.metrics.output_tokens)} out
                </span>
              }
              icon={Activity}
              tone="violet"
              footer={
                data.metrics.cached_tokens > 0 || data.metrics.reasoning_tokens > 0 ? (
                  <p className="mt-1.5 text-2xs text-faint">
                    {formatCompact(data.metrics.cached_tokens)} cached · {formatCompact(data.metrics.reasoning_tokens)} reasoning
                    (subsets, not added again)
                  </p>
                ) : undefined
              }
            />
            <MetricCard
              testId="metric-cost"
              className="sm:col-span-2"
              label="Estimated cost"
              value={formatCost(data.metrics.estimated_cost_usd)}
              suffix={<Badge tone="warning">estimate only</Badge>}
              hint={
                <span>
                  {formatNumber(data.metrics.priced_run_count)} priced run{data.metrics.priced_run_count === 1 ? '' : 's'}
                  {data.metrics.unpriced_run_count > 0 && (
                    <>
                      {' '}
                      · <span className="font-medium text-warning">{formatNumber(data.metrics.unpriced_run_count)} unpriced</span> excluded
                      from cost
                    </>
                  )}
                </span>
              }
              icon={CircleDollarSign}
              tone="accent"
              footer={
                <p className="mt-2 border-t border-line/70 pt-2 text-2xs leading-relaxed text-faint">
                  Sum of reference-price estimates for priced runs — an estimate, not a vendor bill. Unpriced runs are counted,
                  never silently treated as $0.
                </p>
              }
            />
          </section>

          {data.metrics.trace_count === 0 && (
            <div className="panel flex flex-col items-start gap-4 border-dashed p-5 sm:flex-row sm:items-center sm:justify-between" data-testid="dashboard-empty-hint">
              <div className="flex items-start gap-3">
                <span className="mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-accent/25 bg-accent-soft text-accent">
                  <Waypoints aria-hidden="true" className="h-4 w-4" />
                </span>
                <div>
                  <p className="text-sm font-medium text-ink">Nothing recorded in this window yet</p>
                  <p className="mt-1 max-w-2xl text-xs leading-relaxed text-muted">
                    Point an OpenSmith SDK or an OTLP exporter at this project to see traces, latency and spend here. If you
                    just sent data, the worker may still be persisting it — refresh in a moment.
                  </p>
                </div>
              </div>
              <div className="flex shrink-0 flex-wrap gap-2">
                <Button asChild variant="secondary" size="sm">
                  <Link to="/api-keys">Create an API key</Link>
                </Button>
                <Button asChild variant="ghost" size="sm" icon={<ArrowRight aria-hidden="true" className="h-3.5 w-3.5" />}>
                  <Link to="/settings?section=platform">Ingestion setup</Link>
                </Button>
              </div>
            </div>
          )}

          <TrendPanel data={data} />

          <div className="grid gap-4 lg:grid-cols-2">
            <ModelDistribution data={data} />
            <LatencyHistogram data={data} />
          </div>

          <RecentRuns data={data} />

          {/* Data quality / methodology */}
          <details className="panel group px-4 py-3 sm:px-5" data-testid="data-quality">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-3 rounded-lg py-1 text-xs font-medium text-muted transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-2">
                <Info aria-hidden="true" className="h-3.5 w-3.5 text-faint" />
                How these numbers are calculated
              </span>
              <span className="text-2xs text-faint group-open:hidden">Show definitions</span>
            </summary>
            <div className="mt-3 grid gap-3 border-t border-line pt-3.5 sm:grid-cols-3">
              {[
                { label: 'Rates', value: data.data_quality.rates_basis },
                { label: 'Latency', value: data.data_quality.latency_basis },
                { label: 'Cost', value: data.data_quality.cost_basis },
              ].map((item) => (
                <div key={item.label}>
                  <p className="eyebrow mb-1">{item.label}</p>
                  <p className="text-xs leading-relaxed text-muted">{item.value ?? 'Basis not reported by the API.'}</p>
                </div>
              ))}
            </div>
            {data.data_quality.notes && data.data_quality.notes.length > 0 && (
              <ul className="mt-4 space-y-1.5 border-t border-line pt-3.5">
                {data.data_quality.notes.map((note, i) => (
                  <li key={i} className="flex items-start gap-2 text-xs leading-relaxed text-muted">
                    <span aria-hidden="true" className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-faint" />
                    <span>{note}</span>
                  </li>
                ))}
              </ul>
            )}
            <p className="mt-3 text-2xs leading-relaxed text-faint">
              Trace data is eventually consistent while the ingestion worker persists queued runs. A trace may span beyond the
              selected window; counts and spend reflect runs whose start time falls inside it.
            </p>
          </details>
        </div>
      )}
    </div>
  );
}
