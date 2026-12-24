import * as React from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import { cn } from '@/lib/cn';

export interface PageHeaderProps {
  title: React.ReactNode;
  description?: React.ReactNode;
  eyebrow?: React.ReactNode;
  actions?: React.ReactNode;
  back?: { to: string; label: string };
  className?: string;
  /** Plain-text title used for document.title and data-page-title. */
  documentTitle?: string;
}

export function PageHeader({ title, description, eyebrow, actions, back, className, documentTitle }: PageHeaderProps) {
  return (
    <div className={cn('mb-6 flex flex-col gap-4 sm:mb-7 sm:flex-row sm:items-end sm:justify-between', className)}>
      <div className="min-w-0">
        {back && (
          <Link
            to={back.to}
            className="mb-2.5 inline-flex items-center gap-1.5 text-xs font-medium text-muted transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 focus-visible:ring-offset-2 focus-visible:ring-offset-canvas rounded"
          >
            <ArrowLeft aria-hidden="true" className="h-3.5 w-3.5" />
            {back.label}
          </Link>
        )}
        {eyebrow && <div className="eyebrow mb-1.5">{eyebrow}</div>}
        <h1
          className="text-xl font-semibold tracking-[-0.025em] text-ink sm:text-[1.65rem] sm:leading-tight"
          data-testid="page-title"
          data-page-title={documentTitle}
        >
          {title}
        </h1>
        {description && <div className="mt-1.5 max-w-2xl text-sm leading-relaxed text-muted">{description}</div>}
      </div>
      {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
