import {
  Bot,
  Box,
  Boxes,
  ListFilter,
  Search,
  Sparkles,
  Workflow,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import { cn } from '@/lib/cn';

interface RunTypeMeta {
  label: string;
  Icon: LucideIcon;
  className: string;
}

const META: Record<string, RunTypeMeta> = {
  llm: { label: 'LLM', Icon: Sparkles, className: 'text-violet' },
  tool: { label: 'Tool', Icon: Wrench, className: 'text-warning' },
  agent: { label: 'Agent', Icon: Bot, className: 'text-accent' },
  chain: { label: 'Chain', Icon: Workflow, className: 'text-info' },
  retriever: { label: 'Retriever', Icon: Search, className: 'text-info' },
  embedding: { label: 'Embedding', Icon: Boxes, className: 'text-violet' },
  reranker: { label: 'Reranker', Icon: ListFilter, className: 'text-warning' },
  custom: { label: 'Custom', Icon: Box, className: 'text-muted' },
};

export function runTypeMeta(type: string | null | undefined): RunTypeMeta {
  return META[(type ?? 'custom').toLowerCase()] ?? META.custom;
}

export function RunTypeGlyph({ type, className }: { type: string | null | undefined; className?: string }) {
  const meta = runTypeMeta(type);
  const Icon = meta.Icon;
  return (
    <span
      title={meta.label}
      aria-label={`Run type: ${meta.label}`}
      className={cn('inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2', meta.className, className)}
    >
      <Icon aria-hidden="true" className="h-3.5 w-3.5" />
    </span>
  );
}
