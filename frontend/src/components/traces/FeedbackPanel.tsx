import * as React from 'react';
import { AlertCircle, MessageSquare, Send, ThumbsDown, ThumbsUp, Trash2 } from 'lucide-react';
import { ApiError, api, getErrorMessage } from '@/lib/api';
import {
  EMPTY_FEEDBACK_DRAFT,
  feedbackTone,
  thumbsScore,
  validateFeedbackDraft,
  type FeedbackDraft,
} from '@/lib/feedback';
import { formatDateTime, formatRelative, humanize } from '@/lib/format';
import { normalizeFeedbackCreate } from '@/lib/normalize';
import type { Feedback } from '@/lib/types';
import { useAuth } from '@/context/auth';
import { useToast } from '@/components/ui/toast';
import { Button } from '@/components/ui/button';
import { Field, Input, Textarea } from '@/components/ui/input';
import { Badge } from '@/components/ui/badge';
import { ConfirmDialog } from '@/components/ui/dialog';
import { EmptyState, Spinner } from '@/components/ui/states';
import { cn } from '@/lib/cn';

export interface FeedbackPanelProps {
  projectId: string;
  runId: string;
  /** All feedback rows for the trace; filtered to this run for display. */
  feedback: Feedback[];
  canManage: boolean;
  onCreated: (feedback: Feedback) => void;
  onDeleted: (feedbackId: string) => void;
}

function makeIdempotencyKey(runId: string): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return `web-feedback-${runId}-${crypto.randomUUID()}`;
    }
  } catch {
    /* fall through */
  }
  return `web-feedback-${runId}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function scoreText(score: number | null): string {
  if (score === null) return '—';
  return score > 0 ? `+${score}` : String(score);
}

function sourceLabel(fb: Feedback): string {
  if (fb.created_by_label) return fb.created_by_label;
  switch (fb.source) {
    case 'user':
      return 'Web user';
    case 'human':
      return 'Human reviewer';
    case 'programmatic':
      return 'Programmatic';
    default:
      return humanize(fb.source);
  }
}

function FeedbackItem({
  fb,
  canManage,
  onRequestDelete,
}: {
  fb: Feedback;
  canManage: boolean;
  onRequestDelete: (fb: Feedback) => void;
}) {
  const tone = feedbackTone(fb.score);
  const toneClass =
    tone === 'success'
      ? 'border-success/30 bg-success-soft text-success'
      : tone === 'danger'
        ? 'border-danger/30 bg-danger-soft text-danger'
        : 'border-line bg-surface-2 text-muted';
  const Icon = tone === 'danger' ? ThumbsDown : tone === 'success' ? ThumbsUp : MessageSquare;
  return (
    <li className="rounded-xl border border-line bg-surface-2/40 p-3.5" data-testid="feedback-item" data-feedback-id={fb.id}>
      <div className="flex items-start gap-3">
        <span className={cn('mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border', toneClass)}>
          <Icon aria-hidden="true" className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral" className="font-mono">
              {fb.key}
            </Badge>
            {fb.score !== null && (
              <Badge tone={tone === 'success' ? 'success' : tone === 'danger' ? 'danger' : 'neutral'} data-testid="feedback-score">
                score {scoreText(fb.score)}
              </Badge>
            )}
            <span className="text-2xs text-faint">{sourceLabel(fb)}</span>
            <span className="text-2xs text-faint" aria-hidden="true">
              ·
            </span>
            <span className="text-2xs text-faint" title={formatDateTime(fb.created_at)}>
              {formatRelative(fb.created_at)}
            </span>
          </div>
          {fb.comment ? (
            <p className="mt-2 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink/90" data-testid="feedback-comment">
              {fb.comment}
            </p>
          ) : (
            <p className="mt-2 text-2xs italic text-faint">No comment provided.</p>
          )}
          {fb.metadata && Object.keys(fb.metadata).length > 0 && (
            <p className="mt-1.5 truncate font-mono text-[10px] text-faint" title={JSON.stringify(fb.metadata)}>
              metadata: {JSON.stringify(fb.metadata)}
            </p>
          )}
        </div>
        {canManage && (
          <button
            type="button"
            onClick={() => onRequestDelete(fb)}
            aria-label={`Delete feedback ${fb.id}`}
            title="Delete feedback"
            data-testid="feedback-delete"
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-faint transition-colors hover:bg-danger-soft hover:text-danger focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger/50"
          >
            <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
    </li>
  );
}

export function FeedbackPanel({ projectId, runId, feedback, canManage, onCreated, onDeleted }: FeedbackPanelProps) {
  const { user } = useAuth();
  const { toast } = useToast();
  const [thumb, setThumb] = React.useState<'up' | 'down' | null>(null);
  const [draft, setDraft] = React.useState<FeedbackDraft>({ ...EMPTY_FEEDBACK_DRAFT });
  const [errors, setErrors] = React.useState<Partial<Record<'key' | 'score' | 'comment', string>>>({});
  const [serverError, setServerError] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const [pendingDelete, setPendingDelete] = React.useState<Feedback | null>(null);
  const [deleting, setDeleting] = React.useState(false);
  const formRef = React.useRef<HTMLFormElement>(null);

  const runFeedback = React.useMemo(
    () =>
      feedback
        .filter((fb) => fb.run_id === runId)
        .slice()
        .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()),
    [feedback, runId],
  );

  const selectThumb = (next: 'up' | 'down') => {
    if (thumb === next) {
      setThumb(null);
      setDraft((d) => ({ ...d, score: '' }));
    } else {
      setThumb(next);
      setDraft((d) => ({ ...d, score: thumbsScore(next) }));
    }
    setErrors((e) => ({ ...e, score: undefined, comment: undefined }));
    setServerError(null);
  };

  const handleScoreChange = (value: string) => {
    setDraft((d) => ({ ...d, score: value }));
    const trimmed = value.trim();
    setThumb(trimmed === '1' ? 'up' : trimmed === '-1' ? 'down' : null);
    setErrors((e) => ({ ...e, score: undefined, comment: undefined }));
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    setServerError(null);
    const validation = validateFeedbackDraft(draft);
    setErrors(validation.errors);
    if (!validation.ok) return;
    setSubmitting(true);
    try {
      const raw = await api.post('/feedback', {
        project_id: projectId,
        run_id: runId,
        key: validation.payload.key,
        ...(validation.payload.score !== undefined ? { score: validation.payload.score } : {}),
        ...(validation.payload.comment ? { comment: validation.payload.comment } : {}),
        source: 'user',
        ...(user?.name ? { created_by_label: user.name } : {}),
        idempotency_key: makeIdempotencyKey(runId),
      });
      const { feedback: created, deduplicated } = normalizeFeedbackCreate(raw);
      if (!created) {
        setServerError('The feedback was accepted, but the server did not return the saved row. Refresh the trace to see it.');
        setSubmitting(false);
        return;
      }
      onCreated(created);
      setThumb(null);
      setDraft({ ...EMPTY_FEEDBACK_DRAFT });
      setErrors({});
      toast({
        title: deduplicated ? 'Feedback already recorded' : 'Feedback recorded',
        description: deduplicated ? 'An identical submission was matched to the existing feedback row.' : `Attached to run ${runId.slice(0, 8)}…`,
        variant: 'success',
      });
    } catch (err) {
      const message = getErrorMessage(err);
      setServerError(message);
      if (err instanceof ApiError && err.fields) {
        setErrors({ key: err.fields.key, score: err.fields.score, comment: err.fields.comment });
      }
    } finally {
      setSubmitting(false);
    }
  };

  const confirmDelete = async () => {
    if (!pendingDelete || deleting) return;
    setDeleting(true);
    try {
      await api.delete(`/feedback/${encodeURIComponent(pendingDelete.id)}`, { query: { project_id: projectId } });
      onDeleted(pendingDelete.id);
      toast({ title: 'Feedback deleted', description: 'The feedback row was removed from this run.', variant: 'success' });
      setPendingDelete(null);
    } catch (err) {
      toast({ title: 'Could not delete feedback', description: getErrorMessage(err), variant: 'error' });
    } finally {
      setDeleting(false);
    }
  };

  return (
    <div className="space-y-5" data-testid="feedback-panel">
      {/* Form */}
      <form ref={formRef} onSubmit={handleSubmit} noValidate className="rounded-xl border border-line bg-surface-2/40 p-3.5 sm:p-4" aria-label="Submit feedback for this run">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold text-ink">Add feedback</h3>
            <p className="mt-0.5 text-2xs leading-relaxed text-muted">
              Attach a rating or note to this run. Provide a score, a comment, or both.
            </p>
          </div>
          <div className="flex items-center gap-1.5" role="group" aria-label="Quick rating">
            <button
              type="button"
              onClick={() => selectThumb('up')}
              aria-pressed={thumb === 'up'}
              aria-label="Thumbs up"
              data-testid="feedback-thumb-up"
              className={cn(
                'inline-flex h-9 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
                thumb === 'up'
                  ? 'border-success/50 bg-success-soft text-success'
                  : 'border-line bg-surface-2 text-muted hover:border-line-strong hover:text-ink',
              )}
            >
              <ThumbsUp aria-hidden="true" className="h-3.5 w-3.5" />
              Good
            </button>
            <button
              type="button"
              onClick={() => selectThumb('down')}
              aria-pressed={thumb === 'down'}
              aria-label="Thumbs down"
              data-testid="feedback-thumb-down"
              className={cn(
                'inline-flex h-9 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
                thumb === 'down'
                  ? 'border-danger/50 bg-danger-soft text-danger'
                  : 'border-line bg-surface-2 text-muted hover:border-line-strong hover:text-ink',
              )}
            >
              <ThumbsDown aria-hidden="true" className="h-3.5 w-3.5" />
              Bad
            </button>
          </div>
        </div>

        {serverError && (
          <div role="alert" data-testid="feedback-error" className="mb-3 flex items-start gap-2 rounded-lg border border-danger/35 bg-danger-soft/70 px-3 py-2.5 text-xs leading-relaxed text-danger">
            <AlertCircle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="break-words">{serverError}</span>
          </div>
        )}

        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Score" htmlFor="feedback-score" optional error={errors.score} hint={thumb ? `Quick rating: ${thumb === 'up' ? '+1' : '−1'}` : 'Number, e.g. 1 or -1'}>
            <Input
              id="feedback-score"
              name="score"
              type="number"
              step="any"
              inputMode="decimal"
              placeholder="e.g. 1"
              value={draft.score}
              onChange={(e) => handleScoreChange(e.target.value)}
              invalid={Boolean(errors.score)}
              aria-describedby={errors.score ? 'feedback-score-error' : undefined}
              disabled={submitting}
              data-testid="feedback-score-input"
            />
          </Field>
          <Field label="Key" htmlFor="feedback-key" optional error={errors.key} hint="Groups feedback by dimension">
            <Input
              id="feedback-key"
              name="key"
              placeholder="quality"
              value={draft.key}
              onChange={(e) => setDraft((d) => ({ ...d, key: e.target.value }))}
              invalid={Boolean(errors.key)}
              aria-describedby={errors.key ? 'feedback-key-error' : undefined}
              disabled={submitting}
              data-testid="feedback-key-input"
            />
          </Field>
        </div>
        <Field label="Comment" htmlFor="feedback-comment" optional error={errors.comment} className="mt-3">
          <Textarea
            id="feedback-comment"
            name="comment"
            rows={3}
            placeholder="What was helpful or wrong? Add context your team will thank you for."
            value={draft.comment}
            onChange={(e) => {
              setDraft((d) => ({ ...d, comment: e.target.value }));
              setErrors((er) => ({ ...er, comment: undefined }));
            }}
            invalid={Boolean(errors.comment)}
            aria-describedby={errors.comment ? 'feedback-comment-error' : undefined}
            disabled={submitting}
            data-testid="feedback-comment-input"
          />
        </Field>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
          <p className="text-2xs text-faint">Stored against this run and trace. Visible to everyone in the project.</p>
          <Button
            type="submit"
            variant="primary"
            size="sm"
            loading={submitting}
            icon={!submitting ? <Send aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
            data-testid="feedback-submit"
          >
            {submitting ? 'Submitting…' : 'Submit feedback'}
          </Button>
        </div>
      </form>

      {/* Existing feedback */}
      <div>
        <div className="mb-2.5 flex items-center justify-between gap-2">
          <h3 className="flex items-center gap-2 text-xs font-semibold text-ink">
            Feedback for this run
            <Badge tone={runFeedback.length > 0 ? 'accent' : 'neutral'}>{runFeedback.length}</Badge>
          </h3>
          {submitting && <Spinner label="Submitting feedback" />}
        </div>
        {runFeedback.length === 0 ? (
          <EmptyState
            compact
            icon={MessageSquare}
            title="No feedback for this run yet"
            description="Use the form above to record a thumbs up/down, a numeric score, or a comment. API-key clients can also submit programmatic feedback."
            testId="feedback-empty"
          />
        ) : (
          <ul className="space-y-2.5" aria-label="Feedback for this run" data-testid="feedback-list">
            {runFeedback.map((fb) => (
              <FeedbackItem key={fb.id} fb={fb} canManage={canManage} onRequestDelete={setPendingDelete} />
            ))}
          </ul>
        )}
      </div>

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open && !deleting) setPendingDelete(null);
        }}
        title="Delete this feedback?"
        description={
          <>
            The feedback row on run <span className="font-mono text-ink">{pendingDelete ? pendingDelete.run_id.slice(0, 12) : ''}…</span> will be
            removed permanently. This cannot be undone.
          </>
        }
        confirmLabel="Delete feedback"
        onConfirm={confirmDelete}
        destructive
        loading={deleting}
        confirmTestId="feedback-delete-confirm"
      />
    </div>
  );
}
