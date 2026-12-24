import * as React from 'react';
import { AlertTriangle, Inbox, Loader2, RefreshCw, type LucideIcon } from 'lucide-react';
import { cn } from '@/lib/cn';
import { Button } from './button';

export function Spinner({ className, label = 'Loading' }: { className?: string; label?: string }) {
  return <Loader2 role="status" aria-label={label} className={cn('h-4 w-4 animate-spin text-accent', className)} />;
}

export function PageLoader({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="flex min-h-[320px] flex-col items-center justify-center gap-3" role="status" aria-live="polite">
      <Loader2 aria-hidden="true" className="h-6 w-6 animate-spin text-accent" />
      <p className="text-xs text-muted">{label}…</p>
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden="true" className={cn('skeleton', className)} />;
}

export function TableSkeleton({ rows = 6, cols = 6, className }: { rows?: number; cols?: number; className?: string }) {
  return (
    <div className={cn('divide-y divide-line', className)} aria-hidden="true" data-testid="table-skeleton">
      {Array.from({ length: rows }).map((_, r) => (
        <div key={r} className="flex items-center gap-4 px-4 py-3 sm:px-5">
          {Array.from({ length: cols }).map((__, c) => (
            <Skeleton key={c} className={cn('h-3.5', c === 0 ? 'w-[28%]' : c === cols - 1 ? 'ml-auto w-[12%]' : 'w-[10%]')} />
          ))}
        </div>
      ))}
    </div>
  );
}

export interface EmptyStateProps {
  icon?: LucideIcon;
  title: string;
  description?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
  compact?: boolean;
  testId?: string;
}

export function EmptyState({ icon: Icon = Inbox, title, description, action, className, compact = false, testId }: EmptyStateProps) {
  return (
    <div
      className={cn(
        'flex flex-col items-center justify-center rounded-2xl border border-dashed border-line-strong/70 bg-surface-2/25 px-6 text-center',
        compact ? 'py-8' : 'py-14',
        className,
      )}
      data-testid={testId ?? 'empty-state'}
    >
      <span className="mb-3 inline-flex h-11 w-11 items-center justify-center rounded-xl border border-line bg-surface-2 text-muted">
        <Icon aria-hidden="true" className="h-5 w-5" />
      </span>
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      {description && <p className="mt-1.5 max-w-md text-xs leading-relaxed text-muted">{description}</p>}
      {action && <div className="mt-4 flex flex-wrap items-center justify-center gap-2">{action}</div>}
    </div>
  );
}

export interface ErrorStateProps {
  title?: string;
  message?: string;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
  compact?: boolean;
  testId?: string;
  children?: React.ReactNode;
}

export function ErrorState({
  title = 'Unable to load this view',
  message = 'Something went wrong while talking to the OpenSmith API.',
  onRetry,
  retryLabel = 'Try again',
  className,
  compact = false,
  testId = 'error-state',
  children,
}: ErrorStateProps) {
  return (
    <div
      role="alert"
      data-testid={testId}
      className={cn(
        'flex flex-col items-center justify-center rounded-2xl border border-danger/25 bg-danger-soft/40 px-6 text-center',
        compact ? 'py-7' : 'py-12',
        className,
      )}
    >
      <span className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl border border-danger/25 bg-danger-soft text-danger">
        <AlertTriangle aria-hidden="true" className="h-5 w-5" />
      </span>
      <h3 className="text-sm font-semibold text-ink">{title}</h3>
      <p className="mt-1.5 max-w-md break-words text-xs leading-relaxed text-muted">{message}</p>
      {children}
      {onRetry && (
        <Button variant="secondary" size="sm" onClick={onRetry} icon={<RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />} className="mt-4">
          {retryLabel}
        </Button>
      )}
    </div>
  );
}

/** Inline, non-blocking error strip for refresh failures on top of existing data. */
export function InlineError({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-danger/30 bg-danger-soft/50 px-3.5 py-2.5 text-xs text-danger">
      <span className="flex min-w-0 items-center gap-2">
        <AlertTriangle aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
        <span className="break-words">{message}</span>
      </span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="shrink-0 font-medium underline underline-offset-2 hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/50">
          Retry
        </button>
      )}
    </div>
  );
}
