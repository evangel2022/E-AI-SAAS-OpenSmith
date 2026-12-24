import * as React from 'react';
import { cn } from '@/lib/cn';

export type BadgeTone = 'neutral' | 'accent' | 'success' | 'danger' | 'warning' | 'info' | 'violet';

const toneClasses: Record<BadgeTone, string> = {
  neutral: 'border-line bg-surface-2 text-muted',
  accent: 'border-accent/30 bg-accent-soft text-accent',
  success: 'border-success/30 bg-success-soft text-success',
  danger: 'border-danger/35 bg-danger-soft text-danger',
  warning: 'border-warning/35 bg-warning-soft text-warning',
  info: 'border-info/35 bg-info-soft text-info',
  violet: 'border-violet/35 bg-violet-soft text-violet',
};

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  tone?: BadgeTone;
  dot?: boolean;
  pulse?: boolean;
}

export function Badge({ tone = 'neutral', dot = false, pulse = false, className, children, ...props }: BadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex max-w-full items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-2xs font-medium leading-4',
        toneClasses[tone],
        className,
      )}
      {...props}
    >
      {dot && <span aria-hidden="true" className={cn('h-1.5 w-1.5 shrink-0 rounded-full bg-current', pulse && 'animate-pulse-dot')} />}
      {children}
    </span>
  );
}

export interface StatusBadgeProps {
  status: string;
  className?: string;
  /** Use a larger size for page headers. */
  size?: 'sm' | 'md';
  'data-testid'?: string;
}

const statusTone: Record<string, BadgeTone> = {
  succeeded: 'success',
  failed: 'danger',
  running: 'info',
  pending: 'info',
  interrupted: 'warning',
  cancelled: 'neutral',
  active: 'success',
  archived: 'neutral',
  revoked: 'danger',
};

const statusLabel: Record<string, string> = {
  succeeded: 'succeeded',
  failed: 'failed',
  running: 'running',
  pending: 'pending',
  interrupted: 'interrupted',
  cancelled: 'cancelled',
  active: 'active',
  archived: 'archived',
  revoked: 'revoked',
};

export function StatusBadge({ status, className, size = 'sm', 'data-testid': testId }: StatusBadgeProps) {
  const normalized = (status || 'unknown').toLowerCase();
  const tone = statusTone[normalized] ?? 'neutral';
  const label = statusLabel[normalized] ?? normalized.replace(/[_-]/g, ' ');
  return (
    <Badge
      tone={tone}
      dot
      pulse={normalized === 'running' || normalized === 'pending'}
      data-testid={testId}
      data-status={normalized}
      className={cn(size === 'md' && 'px-2.5 py-1 text-xs', className)}
    >
      {label}
    </Badge>
  );
}
