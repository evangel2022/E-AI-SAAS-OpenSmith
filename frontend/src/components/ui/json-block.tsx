import * as React from 'react';
import { cn } from '@/lib/cn';
import { isEmptyValue } from '@/lib/format';
import { CopyButton } from './copy-button';

const TOKEN_RE = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

/** Lightweight JSON syntax highlighter that renders React text nodes only. */
function highlightJson(text: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  TOKEN_RE.lastIndex = 0;
  while ((match = TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) nodes.push(text.slice(lastIndex, match.index));
    if (match[1] !== undefined) {
      if (match[2] !== undefined) {
        nodes.push(
          <span key={key++}>
            <span className="text-info">{match[1]}</span>
            <span className="text-faint">{match[2]}</span>
          </span>,
        );
      } else {
        nodes.push(
          <span key={key++} className="text-accent">
            {match[1]}
          </span>,
        );
      }
    } else if (match[3] !== undefined) {
      const isLiteral = match[3] === 'true' || match[3] === 'false';
      nodes.push(
        <span key={key++} className={isLiteral ? 'text-violet' : 'text-faint'}>
          {match[3]}
        </span>,
      );
    } else if (match[4] !== undefined) {
      nodes.push(
        <span key={key++} className="text-warning">
          {match[4]}
        </span>,
      );
    }
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < text.length) nodes.push(text.slice(lastIndex));
  return nodes;
}

export interface JsonBlockProps {
  value: unknown;
  label?: string;
  emptyLabel?: string;
  copyLabel?: string;
  className?: string;
  maxHeightClass?: string;
  testId?: string;
}

export function JsonBlock({
  value,
  label,
  emptyLabel = 'Nothing recorded.',
  copyLabel,
  className,
  maxHeightClass = 'max-h-[440px]',
  testId,
}: JsonBlockProps) {
  const isEmpty = isEmptyValue(value);
  const text = React.useMemo(() => {
    if (isEmpty) return '';
    if (typeof value === 'string') return value;
    try {
      return JSON.stringify(value, null, 2) ?? String(value);
    } catch {
      return String(value);
    }
  }, [value, isEmpty]);
  const isJson = typeof value !== 'string';

  if (isEmpty) {
    return (
      <div
        className={cn('rounded-xl border border-dashed border-line-strong/70 bg-surface-2/40 px-4 py-6 text-center text-xs text-faint', className)}
        data-testid={testId}
      >
        {emptyLabel}
      </div>
    );
  }

  return (
    <div className={cn('overflow-hidden rounded-xl border border-line bg-surface-2/50', className)} data-testid={testId}>
      <div className="flex items-center justify-between gap-2 border-b border-line bg-surface-2/80 px-3 py-1.5">
        <span className="mono-label">{label ?? (isJson ? 'JSON' : 'Text')}</span>
        <div className="flex items-center gap-2">
          <span className="hidden font-mono text-2xs text-faint sm:inline">{text.length.toLocaleString()} chars</span>
          <CopyButton value={text} label={copyLabel ?? label ?? 'JSON'} showLabel testId={testId ? `${testId}-copy` : undefined} />
        </div>
      </div>
      <pre
        className={cn(
          'code-scroll overflow-auto whitespace-pre-wrap break-words px-4 py-3 font-mono text-[11.5px] leading-[1.7] text-ink/90',
          maxHeightClass,
        )}
      >
        {isJson ? highlightJson(text) : text}
      </pre>
    </div>
  );
}
