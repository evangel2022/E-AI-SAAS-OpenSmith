import type { Run, RunStatus } from './types';

export interface RunTreeNode {
  run: Run;
  children: RunTreeNode[];
  depth: number;
  /** True when `parent_run_id` points at a run that is not present in the response. */
  orphan: boolean;
  /** True when the run could not be attached due to a parent cycle (defensive). */
  cycle: boolean;
}

export interface RunTree {
  roots: RunTreeNode[];
  /** Number of runs in the input set. */
  total: number;
  orphanCount: number;
  /** Depth-first flattened list (all nodes, regardless of expand state). */
  flat: RunTreeNode[];
  byId: Map<string, RunTreeNode>;
}

function timeValue(value: string | null | undefined): number {
  if (!value) return Number.POSITIVE_INFINITY;
  const t = new Date(value).getTime();
  return Number.isNaN(t) ? Number.POSITIVE_INFINITY : t;
}

/**
 * Build a forest from the flat run list returned by GET /traces/{trace_id}.
 *
 * - Runs with `parent_run_id === null` are roots.
 * - Runs whose parent is missing are roots marked `orphan` ("parent not
 *   received"), which is expected while ingestion is still in flight.
 * - Children are ordered by start_time, matching the API's run ordering.
 * - Cycles or self-parenting never lose runs: the first unvisited node becomes
 *   a root and is marked `cycle`.
 */
export function buildRunTree(input: Run[]): RunTree {
  const runs = [...input];
  const byId = new Map<string, Run>();
  for (const run of runs) {
    if (run.id && !byId.has(run.id)) byId.set(run.id, run);
  }

  const childrenByParent = new Map<string, Run[]>();
  const rootRuns: { run: Run; orphan: boolean }[] = [];

  for (const run of runs) {
    if (!run.id || byId.get(run.id) !== run) continue; // skip duplicate ids
    const parentId = run.parent_run_id;
    if (parentId && parentId !== run.id && byId.has(parentId)) {
      const siblings = childrenByParent.get(parentId) ?? [];
      siblings.push(run);
      childrenByParent.set(parentId, siblings);
    } else {
      rootRuns.push({ run, orphan: Boolean(parentId && !byId.has(parentId)) });
    }
  }

  const sortRuns = (list: Run[]): Run[] =>
    [...list].sort((a, b) => {
      const delta = timeValue(a.start_time) - timeValue(b.start_time);
      if (delta !== 0 && Number.isFinite(delta)) return delta;
      const createdDelta = timeValue(a.created_at) - timeValue(b.created_at);
      if (createdDelta !== 0 && Number.isFinite(createdDelta)) return createdDelta;
      return a.id.localeCompare(b.id);
    });

  rootRuns.sort((a, b) => {
    const delta = timeValue(a.run.start_time) - timeValue(b.run.start_time);
    if (delta !== 0 && Number.isFinite(delta)) return delta;
    return a.run.id.localeCompare(b.run.id);
  });

  const visited = new Set<string>();
  const nodeById = new Map<string, RunTreeNode>();
  const flat: RunTreeNode[] = [];

  const build = (run: Run, depth: number, orphan: boolean, cycle: boolean): RunTreeNode => {
    visited.add(run.id);
    const node: RunTreeNode = { run, children: [], depth, orphan, cycle };
    nodeById.set(run.id, node);
    flat.push(node);
    const childRuns = sortRuns(childrenByParent.get(run.id) ?? []);
    for (const child of childRuns) {
      if (visited.has(child.id)) continue; // cycle guard
      node.children.push(build(child, depth + 1, false, false));
    }
    return node;
  };

  const roots: RunTreeNode[] = [];
  for (const { run, orphan } of rootRuns) {
    if (visited.has(run.id)) continue;
    roots.push(build(run, 0, orphan, false));
  }
  // Any run not reached from a declared root belongs to a parent cycle. Promote
  // the earliest one so every run remains inspectable.
  const remaining = sortRuns(runs.filter((r) => r.id && !visited.has(r.id)));
  for (const run of remaining) {
    if (visited.has(run.id)) continue;
    roots.push(build(run, 0, false, true));
  }

  const orphanCount = flat.filter((n) => n.orphan).length;
  return { roots, total: flat.length, orphanCount, flat, byId: nodeById };
}

/** Depth-first list of nodes that are visible given a set of collapsed run ids. */
export function visibleRunNodes(tree: RunTree, collapsed: ReadonlySet<string>): RunTreeNode[] {
  const out: RunTreeNode[] = [];
  const walk = (nodes: RunTreeNode[]) => {
    for (const node of nodes) {
      out.push(node);
      if (!collapsed.has(node.run.id)) walk(node.children);
    }
  };
  walk(tree.roots);
  return out;
}

export function descendantCount(node: RunTreeNode): number {
  let count = 0;
  for (const child of node.children) count += 1 + descendantCount(child);
  return count;
}

export type RunStatusTone = 'success' | 'danger' | 'info' | 'warning' | 'neutral';

export function runStatusTone(status: string): RunStatusTone {
  switch (status) {
    case 'succeeded':
      return 'success';
    case 'failed':
      return 'danger';
    case 'running':
    case 'pending':
      return 'info';
    case 'interrupted':
      return 'warning';
    case 'cancelled':
    default:
      return 'neutral';
  }
}

export function isTerminalStatus(status: string): boolean {
  return status === 'succeeded' || status === 'failed' || status === 'cancelled' || status === 'interrupted';
}

export const RUN_STATUSES: RunStatus[] = ['pending', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted'];

export interface RunTiming {
  start: number;
  end: number;
  traceStart: number;
  traceEnd: number;
  total: number;
  offsetPct: number;
  widthPct: number;
}

/** Compute a Gantt-style offset/width (percent of trace window) for each run. */
export function computeRunTimings(runs: Run[]): { traceStart: number; traceEnd: number; byId: Map<string, RunTiming> } {
  let traceStart = Number.POSITIVE_INFINITY;
  let traceEnd = Number.NEGATIVE_INFINITY;
  const parsed = new Map<string, { start: number | null; end: number | null }>();
  const asTime = (v: string | null | undefined): number | null => {
    if (!v) return null;
    const t = new Date(v).getTime();
    return Number.isNaN(t) ? null : t;
  };
  for (const run of runs) {
    const start = asTime(run.start_time);
    const end = asTime(run.end_time);
    parsed.set(run.id, { start, end });
    if (start !== null) {
      traceStart = Math.min(traceStart, start);
      traceEnd = Math.max(traceEnd, start);
    }
    if (end !== null) traceEnd = Math.max(traceEnd, end);
  }
  if (!Number.isFinite(traceStart)) traceStart = Date.now();
  if (!Number.isFinite(traceEnd) || traceEnd < traceStart) traceEnd = traceStart;
  const total = Math.max(1, traceEnd - traceStart);
  const byId = new Map<string, RunTiming>();
  for (const run of runs) {
    const p = parsed.get(run.id);
    if (!p || p.start === null) continue;
    const start = p.start;
    let end = p.end;
    if (end === null) {
      // Running runs: infer from reported duration if present, otherwise a tiny bar.
      end = typeof run.duration_ms === 'number' && run.duration_ms > 0 ? start + run.duration_ms : start;
    }
    const clampedStart = Math.min(Math.max(start, traceStart), traceEnd);
    const clampedEnd = Math.min(Math.max(end, clampedStart), traceEnd);
    const offsetPct = ((clampedStart - traceStart) / total) * 100;
    const rawWidthPct = ((clampedEnd - clampedStart) / total) * 100;
    byId.set(run.id, {
      start,
      end,
      traceStart,
      traceEnd,
      total,
      offsetPct: Math.max(0, Math.min(100, offsetPct)),
      // Minimum visible sliver for very short runs.
      widthPct: Math.max(1.25, Math.min(100 - Math.max(0, Math.min(100, offsetPct)), rawWidthPct)),
    });
  }
  return { traceStart, traceEnd, byId };
}
