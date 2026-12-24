import * as React from 'react';
import { ChevronDown, ChevronRight, GitBranch, ListTree, UnfoldVertical, FoldVertical } from 'lucide-react';
import { cn } from '@/lib/cn';
import { formatDateTime, formatDuration, formatLatency, shortId } from '@/lib/format';
import {
  buildRunTree,
  computeRunTimings,
  descendantCount,
  runStatusTone,
  visibleRunNodes,
  type RunTiming,
} from '@/lib/trace-tree';
import type { Run } from '@/lib/types';
import { StatusBadge } from '@/components/ui/badge';
import { RunTypeGlyph, runTypeMeta } from '@/components/ui/run-type';
import { Button } from '@/components/ui/button';
import { EmptyState } from '@/components/ui/states';

const BAR_TONE: Record<string, string> = {
  success: 'bg-success',
  danger: 'bg-danger',
  info: 'bg-info',
  warning: 'bg-warning',
  neutral: 'bg-faint',
};

export interface RunTreeProps {
  runs: Run[];
  selectedRunId: string | null;
  onSelect: (run: Run) => void;
}

/**
 * Nested run tree built client-side from flat runs + parent_run_id.
 * Keyboard: ↑/↓ move, → expand or enter first child, ← collapse or go to parent,
 * Home/End jump, Enter/Space selects.
 */
export function RunTree({ runs, selectedRunId, onSelect }: RunTreeProps) {
  const tree = React.useMemo(() => buildRunTree(runs), [runs]);
  const timings = React.useMemo(() => computeRunTimings(runs), [runs]);
  const [collapsed, setCollapsed] = React.useState<Set<string>>(() => new Set());
  const rowRefs = React.useRef(new Map<string, HTMLDivElement>());
  const listRef = React.useRef<HTMLDivElement>(null);

  // Keep selected runs visible: expand all ancestors when selection changes.
  React.useEffect(() => {
    if (!selectedRunId) return;
    const node = tree.byId.get(selectedRunId);
    if (!node) return;
    const ancestors: string[] = [];
    let parentId = node.run.parent_run_id;
    const guard = new Set<string>();
    while (parentId && !guard.has(parentId)) {
      guard.add(parentId);
      const parent = tree.byId.get(parentId);
      if (!parent) break;
      ancestors.push(parentId);
      parentId = parent.run.parent_run_id;
    }
    setCollapsed((prev) => {
      if (ancestors.every((id) => !prev.has(id))) return prev;
      const next = new Set(prev);
      for (const id of ancestors) next.delete(id);
      return next;
    });
  }, [selectedRunId, tree]);

  const visible = React.useMemo(() => visibleRunNodes(tree, collapsed), [tree, collapsed]);

  const toggle = React.useCallback((id: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const focusNode = (id: string | undefined) => {
    if (!id) return;
    const node = tree.byId.get(id);
    if (!node) return;
    onSelect(node.run);
    const el = rowRefs.current.get(id);
    el?.focus();
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (visible.length === 0) return;
    const index = visible.findIndex((n) => n.run.id === selectedRunId);
    const current = index >= 0 ? visible[index] : visible[0];
    const currentIndex = index >= 0 ? index : 0;
    switch (event.key) {
      case 'ArrowDown': {
        event.preventDefault();
        focusNode(visible[Math.min(visible.length - 1, currentIndex + 1)]?.run.id);
        break;
      }
      case 'ArrowUp': {
        event.preventDefault();
        focusNode(visible[Math.max(0, currentIndex - 1)]?.run.id);
        break;
      }
      case 'ArrowRight': {
        event.preventDefault();
        if (current.children.length > 0) {
          if (collapsed.has(current.run.id)) {
            toggle(current.run.id);
          } else {
            focusNode(current.children[0].run.id);
          }
        }
        break;
      }
      case 'ArrowLeft': {
        event.preventDefault();
        if (current.children.length > 0 && !collapsed.has(current.run.id)) {
          toggle(current.run.id);
        } else if (current.run.parent_run_id && tree.byId.has(current.run.parent_run_id)) {
          focusNode(current.run.parent_run_id);
        }
        break;
      }
      case 'Home': {
        event.preventDefault();
        focusNode(visible[0]?.run.id);
        break;
      }
      case 'End': {
        event.preventDefault();
        focusNode(visible[visible.length - 1]?.run.id);
        break;
      }
      case 'Enter':
      case ' ': {
        event.preventDefault();
        focusNode(current.run.id);
        break;
      }
      default:
        break;
    }
  };

  const collapseAll = () => {
    const next = new Set<string>();
    for (const node of tree.flat) {
      if (node.children.length > 0 && node.depth >= 0) next.add(node.run.id);
    }
    setCollapsed(next);
  };

  if (runs.length === 0) {
    return (
      <EmptyState
        compact
        icon={ListTree}
        title="No runs recorded"
        description="This trace has no persisted runs yet. The ingestion worker may still be processing them."
        testId="run-tree-empty"
      />
    );
  }

  const spanMs = Math.max(0, timings.traceEnd - timings.traceStart);

  return (
    <div className="flex min-h-0 flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2 sm:px-4">
        <p className="text-2xs leading-relaxed text-faint">
          {tree.total} run{tree.total === 1 ? '' : 's'}
          {tree.orphanCount > 0 && (
            <>
              {' '}
              · <span className="text-warning">{tree.orphanCount} orphan{tree.orphanCount === 1 ? '' : 's'}</span>
            </>
          )}
          <span className="hidden sm:inline"> · bars relative to trace window ({formatDuration(spanMs)})</span>
        </p>
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-2xs"
            onClick={() => setCollapsed(new Set())}
            icon={<UnfoldVertical aria-hidden="true" className="h-3 w-3" />}
            data-testid="run-tree-expand-all"
          >
            Expand all
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-2xs"
            onClick={collapseAll}
            icon={<FoldVertical aria-hidden="true" className="h-3 w-3" />}
            data-testid="run-tree-collapse-all"
          >
            Collapse all
          </Button>
        </div>
      </div>

      {tree.orphanCount > 0 && (
        <div
          role="note"
          data-testid="orphan-notice"
          className="mx-3 mt-3 flex items-start gap-2 rounded-lg border border-warning/30 bg-warning-soft/60 px-2.5 py-2 text-2xs leading-relaxed text-warning sm:mx-4"
        >
          <GitBranch aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            {tree.orphanCount} run{tree.orphanCount === 1 ? '' : 's'} reference a parent that hasn&apos;t been received yet. They are
            shown as roots with an <span className="font-medium">orphan</span> marker and will nest automatically once the parent
            arrives.
          </span>
        </div>
      )}

      <div
        ref={listRef}
        role="tree"
        aria-label="Run tree"
        aria-multiselectable="false"
        onKeyDown={handleKeyDown}
        className="min-h-0 flex-1 overflow-y-auto py-2"
        data-testid="run-tree"
      >
        {visible.map((node) => {
          const { run } = node;
          const selected = run.id === selectedRunId;
          const hasChildren = node.children.length > 0;
          const isCollapsed = collapsed.has(run.id);
          const timing: RunTiming | undefined = timings.byId.get(run.id);
          const meta = runTypeMeta(run.run_type);
          const tone = runStatusTone(run.status);
          const descendants = hasChildren ? descendantCount(node) : 0;
          return (
            <div
              key={run.id}
              ref={(el) => {
                if (el) rowRefs.current.set(run.id, el);
                else rowRefs.current.delete(run.id);
              }}
              role="treeitem"
              aria-level={node.depth + 1}
              aria-selected={selected}
              aria-expanded={hasChildren ? !isCollapsed : undefined}
              aria-label={`${run.name}, ${run.status}, ${meta.label}${node.orphan ? ', orphan, parent not received' : ''}`}
              tabIndex={selected || (!selectedRunId && node === visible[0]) ? 0 : -1}
              data-testid="run-tree-node"
              data-run-id={run.id}
              data-depth={node.depth}
              data-orphan={node.orphan || undefined}
              data-selected={selected || undefined}
              onClick={() => onSelect(run)}
              onFocus={() => {
                if (!selected) onSelect(run);
              }}
              className={cn(
                'relative cursor-pointer border-l-2 border-transparent pr-2 outline-none transition-colors focus-visible:bg-surface-2 focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent/60',
                selected ? 'border-l-accent bg-accent/[0.08]' : 'hover:bg-surface-2/60',
              )}
              // Structural indentation: margin shifts the node itself (not just
              // its content), so nested rows are measurably and visibly nested.
              style={{ marginLeft: `${node.depth * 18}px`, paddingLeft: '10px' }}
            >
              <div className="flex items-center gap-1.5 py-1.5">
                {hasChildren ? (
                  <span
                    role="presentation"
                    data-testid="run-toggle"
                    title={isCollapsed ? 'Expand children' : 'Collapse children'}
                    onClick={(event) => {
                      event.stopPropagation();
                      toggle(run.id);
                    }}
                    className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-faint transition-colors hover:bg-surface-3 hover:text-ink"
                  >
                    {isCollapsed ? <ChevronRight aria-hidden="true" className="h-3.5 w-3.5" /> : <ChevronDown aria-hidden="true" className="h-3.5 w-3.5" />}
                  </span>
                ) : (
                  <span aria-hidden="true" className="inline-flex h-5 w-5 shrink-0 items-center justify-center">
                    <span className="h-1 w-1 rounded-full bg-line-strong" />
                  </span>
                )}
                <RunTypeGlyph type={run.run_type} className="h-5 w-5 rounded" />
                <span className={cn('min-w-0 flex-1 truncate text-xs font-medium', selected ? 'text-ink' : 'text-ink/90')} title={run.name}>
                  {run.name}
                </span>
                <span className="hidden shrink-0 font-mono text-[10px] text-faint sm:inline">{meta.label}</span>
                <StatusBadge status={run.status} className="shrink-0" />
                {node.orphan && (
                  <span
                    className="shrink-0 rounded-full border border-warning/35 bg-warning-soft px-1.5 py-px text-[9px] font-medium uppercase tracking-wide text-warning"
                    title="parent_run_id points to a run that is not in this trace response"
                    data-testid="orphan-marker"
                  >
                    orphan
                  </span>
                )}
                {node.cycle && (
                  <span className="shrink-0 rounded-full border border-danger/35 bg-danger-soft px-1.5 py-px text-[9px] font-medium uppercase tracking-wide text-danger" title="Parent cycle detected">
                    cycle
                  </span>
                )}
                {hasChildren && (
                  <span className="hidden shrink-0 rounded border border-line bg-surface-2 px-1 text-[9px] tabular text-faint sm:inline" title={`${descendants} descendant${descendants === 1 ? '' : 's'}`}>
                    {descendants}
                  </span>
                )}
                <span className="w-[58px] shrink-0 text-right font-mono text-[10px] tabular text-muted" title={run.duration_ms !== null ? `${run.duration_ms} ms` : undefined}>
                  {formatDuration(run.duration_ms)}
                </span>
              </div>
              <div className="flex items-center gap-2 pb-2 pl-[26px] pr-1">
                <div className="relative h-[5px] flex-1 overflow-hidden rounded-full bg-surface-3/80" title={timing ? `${formatLatency(timing.end - timing.start)} from trace start +${formatLatency(timing.start - timing.traceStart)}` : 'No timing recorded'}>
                  {timing ? (
                    <div
                      className={cn('absolute inset-y-0 rounded-full opacity-90', BAR_TONE[tone])}
                      style={{ left: `${timing.offsetPct}%`, width: `${timing.widthPct}%` }}
                    />
                  ) : null}
                </div>
                {run.model && (
                  <span className="hidden max-w-[110px] shrink-0 truncate font-mono text-[9px] text-faint md:inline" title={run.model}>
                    {run.model}
                  </span>
                )}
                <span className="hidden shrink-0 font-mono text-[9px] text-faint/80 lg:inline" title={`${formatDateTime(run.start_time)} · run ${run.id}`}>
                  {shortId(run.id, 6, 4)}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
