export interface FeedbackDraft {
  key: string;
  score: string;
  comment: string;
}

export const EMPTY_FEEDBACK_DRAFT: FeedbackDraft = { key: 'quality', score: '', comment: '' };

export interface FeedbackValidation {
  ok: boolean;
  errors: Partial<Record<'key' | 'score' | 'comment', string>>;
  payload: { key: string; score?: number; comment?: string };
}

/**
 * Mirrors the API rule: a feedback row needs at least one of `score` or a
 * non-empty `comment`. `score` is optional but must be numeric when present.
 */
export function validateFeedbackDraft(draft: FeedbackDraft): FeedbackValidation {
  const errors: FeedbackValidation['errors'] = {};
  const key = draft.key.trim() || 'quality';
  const comment = draft.comment.trim();
  const rawScore = draft.score.trim();
  let score: number | undefined;

  if (rawScore !== '') {
    const parsed = Number(rawScore);
    if (!Number.isFinite(parsed)) {
      errors.score = 'Score must be a number (for example 1, -1, or 0.5).';
    } else {
      score = parsed;
    }
  }
  if (rawScore === '' && comment === '') {
    errors.comment = 'Add a score or a comment before submitting feedback.';
  }
  if (key.length > 100) {
    errors.key = 'Key must be 100 characters or fewer.';
  }
  if (comment.length > 4000) {
    errors.comment = 'Comment must be 4,000 characters or fewer.';
  }

  return {
    ok: Object.keys(errors).length === 0,
    errors,
    payload: { key, ...(score !== undefined ? { score } : {}), ...(comment ? { comment } : {}) },
  };
}

export function thumbsScore(thumb: 'up' | 'down' | null): string {
  if (thumb === 'up') return '1';
  if (thumb === 'down') return '-1';
  return '';
}

export function feedbackTone(score: number | null | undefined): 'success' | 'danger' | 'neutral' {
  if (typeof score !== 'number') return 'neutral';
  if (score > 0) return 'success';
  if (score < 0) return 'danger';
  return 'neutral';
}
