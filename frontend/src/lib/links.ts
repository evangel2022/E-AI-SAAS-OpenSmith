/** Route builders that keep project context in the URL so detail pages can fetch by project. */

export function tracePath(projectId: string | null | undefined, traceId: string, runId?: string | null): string {
  const params = new URLSearchParams();
  if (projectId) params.set('project_id', projectId);
  if (runId) params.set('run', runId);
  const qs = params.toString();
  return `/traces/${encodeURIComponent(traceId)}${qs ? `?${qs}` : ''}`;
}

export function threadPath(projectId: string | null | undefined, threadId: string): string {
  const params = new URLSearchParams();
  if (projectId) params.set('project_id', projectId);
  const qs = params.toString();
  return `/threads/${encodeURIComponent(threadId)}${qs ? `?${qs}` : ''}`;
}

/** Project-scoped trace explorer link (used from project cards). */
export function tracesPathForProject(projectId: string): string {
  return `/traces?project=${encodeURIComponent(projectId)}`;
}
