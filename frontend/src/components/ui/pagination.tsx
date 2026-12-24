import { ChevronLeft, ChevronRight } from 'lucide-react';
import { cn } from '@/lib/cn';
import { formatNumber } from '@/lib/format';
import { Button } from './button';
import { Select } from './input';

export interface PaginationProps {
  page: number;
  pages: number;
  total: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange?: (pageSize: number) => void;
  pageSizeOptions?: number[];
  itemLabel?: string;
  disabled?: boolean;
  className?: string;
  testId?: string;
}

function getPageWindow(page: number, pages: number): (number | 'ellipsis')[] {
  if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
  const out: (number | 'ellipsis')[] = [1];
  const start = Math.max(2, Math.min(page - 1, pages - 4));
  const end = Math.min(pages - 1, Math.max(page + 1, 5));
  if (start > 2) out.push('ellipsis');
  for (let p = start; p <= end; p += 1) out.push(p);
  if (end < pages - 1) out.push('ellipsis');
  out.push(pages);
  return out;
}

export function Pagination({
  page,
  pages,
  total,
  pageSize,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = [25, 50, 100],
  itemLabel = 'items',
  disabled = false,
  className,
  testId = 'pagination',
}: PaginationProps) {
  const safePages = Math.max(1, pages);
  const current = Math.min(Math.max(1, page), safePages);
  const start = total === 0 ? 0 : (current - 1) * pageSize + 1;
  const end = Math.min(total, current * pageSize);
  const windowed = getPageWindow(current, safePages);

  return (
    <nav
      aria-label="Pagination"
      data-testid={testId}
      className={cn('flex flex-col-reverse items-center justify-between gap-3 border-t border-line px-4 py-3 sm:flex-row sm:px-5', className)}
    >
      <p className="text-xs text-muted tabular" data-testid="pagination-summary">
        {total === 0 ? (
          <>No {itemLabel}</>
        ) : (
          <>
            Showing <span className="font-medium text-ink">{formatNumber(start)}</span>–
            <span className="font-medium text-ink">{formatNumber(end)}</span> of{' '}
            <span className="font-medium text-ink">{formatNumber(total)}</span> {itemLabel}
          </>
        )}
      </p>
      <div className="flex flex-wrap items-center justify-center gap-2">
        {onPageSizeChange && (
          <label className="flex items-center gap-2 text-xs text-muted">
            <span className="hidden sm:inline">Rows</span>
            <Select
              aria-label="Rows per page"
              value={String(pageSize)}
              onChange={(e) => onPageSizeChange(Number(e.target.value))}
              disabled={disabled || total === 0}
              className="h-8 w-[76px] text-xs"
              data-testid="page-size"
            >
              {pageSizeOptions.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </Select>
          </label>
        )}
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Previous page"
            data-testid="pagination-prev"
            disabled={disabled || current <= 1}
            onClick={() => onPageChange(current - 1)}
          >
            <ChevronLeft aria-hidden="true" className="h-4 w-4" />
          </Button>
          <div className="hidden items-center gap-0.5 sm:flex">
            {windowed.map((p, i) =>
              p === 'ellipsis' ? (
                <span key={`e-${i}`} className="px-1 text-xs text-faint" aria-hidden="true">
                  …
                </span>
              ) : (
                <button
                  key={p}
                  type="button"
                  onClick={() => onPageChange(p)}
                  disabled={disabled}
                  aria-label={`Page ${p}`}
                  aria-current={p === current ? 'page' : undefined}
                  data-testid={`pagination-page-${p}`}
                  className={cn(
                    'inline-flex h-7 min-w-7 items-center justify-center rounded-md px-1.5 font-mono text-xs tabular transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 disabled:opacity-50',
                    p === current ? 'bg-accent/15 font-semibold text-accent' : 'text-muted hover:bg-surface-2 hover:text-ink',
                  )}
                >
                  {p}
                </button>
              ),
            )}
          </div>
          <span className="px-1 text-xs text-muted sm:hidden" data-testid="pagination-mobile-indicator">
            {current} / {safePages}
          </span>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label="Next page"
            data-testid="pagination-next"
            disabled={disabled || current >= safePages}
            onClick={() => onPageChange(current + 1)}
          >
            <ChevronRight aria-hidden="true" className="h-4 w-4" />
          </Button>
        </div>
      </div>
    </nav>
  );
}
