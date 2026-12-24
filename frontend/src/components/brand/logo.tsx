import * as React from 'react';
import { cn } from '@/lib/cn';

export function LogoMark({ className, size = 28 }: { className?: string; size?: number }) {
  const rawId = React.useId();
  const gradId = `osm-grad-${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
      className={cn('shrink-0', className)}
    >
      <defs>
        <linearGradient id={gradId} x1="6" y1="4" x2="34" y2="36" gradientUnits="userSpaceOnUse">
          <stop stopColor="#7ff3d4" />
          <stop offset="0.52" stopColor="#2dd4a7" />
          <stop offset="1" stopColor="#059669" />
        </linearGradient>
      </defs>
      {/* Open hexagonal forge ring */}
      <path
        d="M20 3.5 34.4 11.85v16.4L20 36.5 5.6 28.25v-16.4L20 3.5Z"
        stroke={`url(#${gradId})`}
        strokeWidth="2.5"
        strokeLinejoin="round"
      />
      {/* Inner smithed diamond + aperture */}
      <path d="M20 10.1 27.3 14.35v8.5L20 27.1l-7.3-4.25v-8.5L20 10.1Z" fill={`url(#${gradId})`} fillOpacity="0.94" />
      <path d="M20 15.3 23.5 17.35v4.05L20 23.5l-3.5-2.1v-4.05L20 15.3Z" fill="rgb(var(--canvas))" />
      {/* Spark */}
      <circle cx="33.4" cy="8.4" r="2.3" fill="#a7f3d0" />
    </svg>
  );
}

export function Logo({
  className,
  markSize = 28,
  showVersion = false,
}: {
  className?: string;
  markSize?: number;
  showVersion?: boolean;
}) {
  return (
    <span className={cn('inline-flex items-center gap-2.5', className)}>
      <LogoMark size={markSize} />
      <span className="inline-flex items-baseline gap-1.5">
        <span className="text-[15px] font-semibold leading-none tracking-[-0.02em] text-ink" data-testid="brand-wordmark">
          Open<span className="font-medium text-accent">Smith</span>
        </span>
        {showVersion && (
          <span className="rounded border border-line bg-surface-2 px-1 py-px font-mono text-[9px] font-medium leading-none text-faint">
            v0.1
          </span>
        )}
      </span>
    </span>
  );
}
