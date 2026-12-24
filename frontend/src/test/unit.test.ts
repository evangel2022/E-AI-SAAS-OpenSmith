import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  api,
  buildCsrfHeaders,
  buildQuery,
  downloadFile,
  getCookie,
  getCsrfToken,
  isAbortError,
  parseFilenameFromDisposition,
  setUnauthorizedHandler,
} from '@/lib/api';
import {
  buildRunTree,
  computeRunTimings,
  descendantCount,
  runStatusTone,
  visibleRunNodes,
} from '@/lib/trace-tree';
import {
  activeFilterCount,
  buildTraceQueryParams,
  parseTraceFilters,
  resolveTraceTimeBounds,
  serializeTraceFilters,
  type TraceFilterState,
} from '@/lib/trace-filters';
import { EMPTY_FEEDBACK_DRAFT, feedbackTone, thumbsScore, validateFeedbackDraft } from '@/lib/feedback';
import { canManage, canManageProject, highestRole, isManagerRole, roleForOrg, roleLabel } from '@/lib/permissions';
import {
  extractKeyMaterial,
  normalizeApiKey,
  normalizeDashboard,
  normalizeFeedbackCreate,
  normalizeItems,
  normalizeMe,
  normalizePagination,
  normalizeProject,
  normalizeRun,
  normalizeThread,
  normalizeTrace,
  normalizeTraceDetail,
} from '@/lib/normalize';
import {
  RUN_IDS,
  TEST_CSRF_TOKEN,
  TRACE_IDS,
  makeFeedback,
  makeMemberships,
  makeProjects,
  makeRuns,
  makeTraces,
} from './fixtures';

afterEach(() => {
  setUnauthorizedHandler(null);
});

describe('CSRF + API wrapper helpers', () => {
  it('injects X-CSRF-Token only for unsafe methods and only when the cookie exists', () => {
    const cookies = 'theme=dark; opensmith_csrf=token-123%2Fabc; other=1';
    expect(buildCsrfHeaders('GET', cookies)).toEqual({});
    expect(buildCsrfHeaders('HEAD', cookies)).toEqual({});
    expect(buildCsrfHeaders('POST', cookies)).toEqual({ 'X-CSRF-Token': 'token-123/abc' });
    expect(buildCsrfHeaders('patch', cookies)).toEqual({ 'X-CSRF-Token': 'token-123/abc' });
    expect(buildCsrfHeaders('PUT', cookies)).toEqual({ 'X-CSRF-Token': 'token-123/abc' });
    expect(buildCsrfHeaders('DELETE', cookies)).toEqual({ 'X-CSRF-Token': 'token-123/abc' });
    expect(buildCsrfHeaders('POST', 'theme=dark')).toEqual({});
    expect(buildCsrfHeaders('POST', '')).toEqual({});
  });

  it('reads cookies and the CSRF token from document.cookie', () => {
    document.cookie = `opensmith_csrf=${TEST_CSRF_TOKEN}; path=/`;
    document.cookie = 'opensmith.theme=light; path=/';
    expect(getCsrfToken()).toBe(TEST_CSRF_TOKEN);
    expect(getCookie('opensmith.theme')).toBe('light');
    expect(getCookie('missing')).toBeNull();
    expect(getCookie('opensmith_csrf', 'a=1; opensmith_csrf=xyz')).toBe('xyz');
  });

  it('builds query strings, skipping empty values but keeping false and zero', () => {
    expect(buildQuery({ a: 1, b: undefined, c: null, d: '', e: false, f: 0, g: 'x y' })).toBe('?a=1&e=false&f=0&g=x+y');
    expect(buildQuery({})).toBe('');
    expect(buildQuery(undefined)).toBe('');
  });

  it('parses Content-Disposition filenames (plain and RFC 5987)', () => {
    expect(parseFilenameFromDisposition('attachment; filename="opensmith-support-20260101.ndjson"', 'fallback')).toBe(
      'opensmith-support-20260101.ndjson',
    );
    expect(parseFilenameFromDisposition("attachment; filename*=UTF-8''open%20smith.ndjson", 'fallback')).toBe('open smith.ndjson');
    expect(parseFilenameFromDisposition(null, 'fallback')).toBe('fallback');
    expect(parseFilenameFromDisposition('inline', 'fallback')).toBe('fallback');
  });
});

describe('apiRequest behaviour against a mocked fetch', () => {
  it('sends credentials, JSON body, CSRF header and parses a JSON response', async () => {
    document.cookie = `opensmith_csrf=${TEST_CSRF_TOKEN}; path=/`;
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ project: { id: 'p1' } }), { status: 201, headers: { 'content-type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    const result = await api.post<{ project: { id: string } }>('/projects', { name: 'Demo' });
    expect(result).toEqual({ project: { id: 'p1' } });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/v1/projects');
    expect(init.method).toBe('POST');
    expect(init.credentials).toBe('include');
    expect(init.body).toBe(JSON.stringify({ name: 'Demo' }));
    const headers = init.headers as Record<string, string>;
    expect(headers['X-CSRF-Token']).toBe(TEST_CSRF_TOKEN);
    expect(headers['Content-Type']).toBe('application/json');
    expect(headers.Accept).toBe('application/json');
  });

  it('does not send CSRF on GET and appends query params', async () => {
    document.cookie = `opensmith_csrf=${TEST_CSRF_TOKEN}; path=/`;
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200, headers: { 'content-type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    await api.get('/traces', { query: { status: 'failed', page: 2, empty: '' } });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/v1/traces?status=failed&page=2');
    expect(init.method).toBe('GET');
    expect((init.headers as Record<string, string>)['X-CSRF-Token']).toBeUndefined();
  });

  it('normalizes the error envelope and exposes fields', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ error: { code: 'validation_error', message: 'Some fields need attention', fields: { email: 'Already in use' } } }), { status: 422, headers: { 'content-type': 'application/json' } })),
    );
    await expect(api.post('/auth/bootstrap', {})).rejects.toMatchObject({
      name: 'ApiError',
      status: 422,
      code: 'validation_error',
      message: 'Some fields need attention',
      fields: { email: 'Already in use' },
    });
  });

  it('falls back to a sensible message for non-JSON error responses', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('<html>bad gateway</html>', { status: 502, headers: { 'content-type': 'text/html' } })));
    await expect(api.get('/projects')).rejects.toMatchObject({ status: 502, code: 'http_502' });
  });

  it('maps network failures to ApiError(0, network_error)', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))));
    let caught: unknown;
    try {
      await api.get('/meta');
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as ApiError).status).toBe(0);
    expect((caught as ApiError).code).toBe('network_error');
    expect((caught as ApiError).message).toMatch(/Unable to reach the OpenSmith API/);
  });

  it('calls the global 401 handler unless skipAuthHandler is set', async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ error: { code: 'unauthorized', message: 'Session expired' } }), { status: 401, headers: { 'content-type': 'application/json' } })),
    );
    await expect(api.get('/projects')).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);
    await expect(api.get('/projects', { skipAuthHandler: true })).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);
  });

  it('returns undefined for 204 and rethrows AbortError untouched', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(null, { status: 204 })));
    await expect(api.delete('/feedback/x')).resolves.toBeUndefined();
    const abort = new DOMException('Aborted', 'AbortError');
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(abort)));
    await expect(api.get('/projects')).rejects.toBe(abort);
    expect(isAbortError(abort)).toBe(true);
    expect(isAbortError(new Error('nope'))).toBe(false);
  });

  it('downloads an authenticated blob and parses the server filename', async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response('{"type":"export_meta"}\n', {
          status: 200,
          headers: { 'content-type': 'application/x-ndjson', 'content-disposition': 'attachment; filename="opensmith-demo-20260101.ndjson"' },
        }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const result = await downloadFile('/projects/p1/export', 'fallback.ndjson');
    expect(result.filename).toBe('opensmith-demo-20260101.ndjson');
    expect(result.bytes).toBeGreaterThan(0);
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled();
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/v1/projects/p1/export');
    expect(init.credentials).toBe('include');
  });

  it('surfaces API errors from downloadFile as ApiError', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: { code: 'forbidden', message: 'Not allowed' } }), { status: 403, headers: { 'content-type': 'application/json' } })));
    await expect(downloadFile('/projects/p1/export', 'fallback')).rejects.toMatchObject({ status: 403, code: 'forbidden', message: 'Not allowed' });
  });
});

describe('run tree construction', () => {
  const t1Runs = makeRuns().filter((r) => r.trace_id === TRACE_IDS.support);
  const t2Runs = makeRuns().filter((r) => r.trace_id === TRACE_IDS.refund);

  it('nests children under their parent using parent_run_id', () => {
    const tree = buildRunTree(t1Runs);
    expect(tree.roots).toHaveLength(1);
    expect(tree.total).toBe(4);
    expect(tree.orphanCount).toBe(0);
    const root = tree.roots[0];
    expect(root.run.id).toBe(RUN_IDS.root);
    expect(root.depth).toBe(0);
    expect(root.children.map((c) => c.run.id)).toEqual([RUN_IDS.plan, RUN_IDS.tool, RUN_IDS.draft]);
    expect(root.children.every((c) => c.depth === 1 && !c.orphan)).toBe(true);
    expect(descendantCount(root)).toBe(3);
    expect(tree.byId.get(RUN_IDS.draft)?.run.parent_run_id).toBe(RUN_IDS.root);
  });

  it('promotes runs with a missing parent to roots and marks them orphan', () => {
    const tree = buildRunTree(t2Runs);
    expect(tree.total).toBe(3);
    expect(tree.orphanCount).toBe(1);
    expect(tree.roots).toHaveLength(2);
    const orphan = tree.roots.find((n) => n.orphan);
    expect(orphan?.run.id).toBe(RUN_IDS.refundOrphan);
    expect(orphan?.depth).toBe(0);
    const failedRoot = tree.roots.find((n) => n.run.id === RUN_IDS.refundRoot);
    expect(failedRoot?.children.map((c) => c.run.id)).toEqual([RUN_IDS.refundChild]);
    expect(failedRoot?.orphan).toBe(false);
  });

  it('never loses runs when parent references form a cycle', () => {
    const runs = makeRuns().slice(0, 3).map((run, i) => ({
      ...run,
      id: `cycle-${i}`,
      trace_id: 'cycle-trace',
      parent_run_id: i === 0 ? 'cycle-1' : i === 1 ? 'cycle-0' : null,
    }));
    const tree = buildRunTree(runs);
    expect(tree.total).toBe(3);
    expect(tree.byId.size).toBe(3);
    expect(tree.flat.some((n) => n.cycle)).toBe(true);
  });

  it('handles empty and duplicate run lists safely', () => {
    expect(buildRunTree([]).roots).toEqual([]);
    const dup = [t1Runs[0], t1Runs[0], t1Runs[1]];
    const tree = buildRunTree(dup);
    expect(tree.total).toBe(2);
    expect(tree.byId.size).toBe(2);
  });

  it('hides descendants of collapsed nodes while keeping the node visible', () => {
    const tree = buildRunTree(t1Runs);
    expect(visibleRunNodes(tree, new Set()).map((n) => n.run.id)).toEqual([RUN_IDS.root, RUN_IDS.plan, RUN_IDS.tool, RUN_IDS.draft]);
    expect(visibleRunNodes(tree, new Set([RUN_IDS.root])).map((n) => n.run.id)).toEqual([RUN_IDS.root]);
  });

  it('computes timing bars relative to the trace window', () => {
    const { traceStart, traceEnd, byId } = computeRunTimings(t1Runs);
    const root = byId.get(RUN_IDS.root)!;
    expect(root.offsetPct).toBe(0);
    expect(root.widthPct).toBeCloseTo(100, 2);
    const tool = byId.get(RUN_IDS.tool)!;
    expect(tool.offsetPct).toBeGreaterThan(50);
    expect(tool.offsetPct).toBeLessThan(60);
    expect(tool.widthPct).toBeGreaterThan(10);
    expect(tool.widthPct).toBeLessThan(14);
    expect(traceEnd).toBeGreaterThan(traceStart);
    expect(root.traceStart).toBe(traceStart);
    expect(runStatusTone('failed')).toBe('danger');
    expect(runStatusTone('succeeded')).toBe('success');
    expect(runStatusTone('cancelled')).toBe('neutral');
  });
});

describe('trace filter URL state', () => {
  it('parses defaults and ignores invalid values', () => {
    const parsed = parseTraceFilters(new URLSearchParams(''));
    expect(parsed).toMatchObject({ q: '', status: '', runType: '', model: '', thread: '', range: 'any', page: 1, pageSize: 25 });
    const invalid = parseTraceFilters(new URLSearchParams('status=bogus&type=bogus&range=decade&page=-2&page_size=999'));
    expect(invalid.status).toBe('');
    expect(invalid.runType).toBe('');
    expect(invalid.range).toBe('any');
    expect(invalid.page).toBe(1);
    expect(invalid.pageSize).toBe(25);
  });

  it('round-trips custom filters through a clean URL and omits defaults', () => {
    const filters: TraceFilterState = {
      q: ' support ',
      status: 'failed',
      runType: 'agent',
      model: 'gpt-4o-mini',
      thread: 'thread-support-001',
      range: 'custom',
      from: '2026-12-01T00:00',
      to: '2026-12-24T00:00',
      page: 3,
      pageSize: 50,
    };
    const qs = serializeTraceFilters(filters);
    expect(qs.get('search')).toBe('support');
    expect(qs.get('status')).toBe('failed');
    expect(qs.get('type')).toBe('agent');
    expect(qs.get('range')).toBe('custom');
    expect(qs.get('from')).toBe('2026-12-01T00:00');
    expect(qs.get('page')).toBe('3');
    expect(qs.get('page_size')).toBe('50');
    expect(parseTraceFilters(qs)).toEqual({ ...filters, q: 'support' });
    expect(serializeTraceFilters({ ...filters, q: '', status: '', runType: '', model: '', thread: '', range: 'any', from: '', to: '', page: 1, pageSize: 25 }).toString()).toBe('');
    expect(activeFilterCount(filters)).toBe(6);
  });

  it('resolves preset time bounds and custom bounds to ISO strings', () => {
    const now = Date.parse('2026-12-24T12:00:00Z');
    expect(resolveTraceTimeBounds('any', '', '', now)).toEqual({});
    expect(resolveTraceTimeBounds('24h', '', '', now)).toEqual({ from: '2026-12-23T12:00:00.000Z' });
    expect(resolveTraceTimeBounds('7d', '', '', now)).toEqual({ from: '2026-12-17T12:00:00.000Z' });
    const custom = resolveTraceTimeBounds('custom', '2026-12-01T10:00', '2026-12-02T10:00', now);
    expect(custom.from).toBe(new Date('2026-12-01T10:00').toISOString());
    expect(custom.to).toBe(new Date('2026-12-02T10:00').toISOString());
    expect(resolveTraceTimeBounds('custom', '', '', now)).toEqual({ from: undefined, to: undefined });
  });

  it('builds API query params from filters + project scope', () => {
    const filters = { ...parseTraceFilters(new URLSearchParams('')), q: 'refund', status: 'failed', range: '1h' as const };
    const params = buildTraceQueryParams(filters, 'project-1', Date.parse('2026-12-24T12:00:00Z'));
    expect(params).toMatchObject({
      project_id: 'project-1',
      search: 'refund',
      status: 'failed',
      page: 1,
      page_size: 25,
      from: '2026-12-24T11:00:00.000Z',
    });
    expect(params.model).toBeUndefined();
    const all = buildTraceQueryParams(parseTraceFilters(new URLSearchParams('')), undefined);
    expect(all.project_id).toBeUndefined();
    expect(all.from).toBeUndefined();
  });
});

describe('feedback validation rules', () => {
  it('requires at least one of score or comment', () => {
    const result = validateFeedbackDraft({ ...EMPTY_FEEDBACK_DRAFT });
    expect(result.ok).toBe(false);
    expect(result.errors.comment).toMatch(/score or a comment/i);
  });

  it('accepts a score-only submission with default key', () => {
    const result = validateFeedbackDraft({ key: '  ', score: '1', comment: '' });
    expect(result.ok).toBe(true);
    expect(result.payload).toEqual({ key: 'quality', score: 1 });
  });

  it('accepts a comment-only submission', () => {
    const result = validateFeedbackDraft({ key: 'quality', score: '', comment: '  Helpful  ' });
    expect(result.ok).toBe(true);
    expect(result.payload).toEqual({ key: 'quality', comment: 'Helpful' });
    expect(result.payload.score).toBeUndefined();
  });

  it('rejects non-numeric scores and over-long values', () => {
    expect(validateFeedbackDraft({ key: 'quality', score: 'abc', comment: 'x' }).errors.score).toMatch(/number/i);
    expect(validateFeedbackDraft({ key: 'quality', score: '1', comment: 'x'.repeat(4001) }).errors.comment).toMatch(/4,000/);
    expect(validateFeedbackDraft({ key: 'k'.repeat(101), score: '1', comment: '' }).errors.key).toMatch(/100/);
    expect(validateFeedbackDraft({ key: 'quality', score: '-1', comment: '' }).payload).toEqual({ key: 'quality', score: -1 });
    expect(validateFeedbackDraft({ key: 'quality', score: '0.5', comment: '' }).payload.score).toBe(0.5);
  });

  it('maps thumbs to scores and scores to tones', () => {
    expect(thumbsScore('up')).toBe('1');
    expect(thumbsScore('down')).toBe('-1');
    expect(thumbsScore(null)).toBe('');
    expect(feedbackTone(1)).toBe('success');
    expect(feedbackTone(-1)).toBe('danger');
    expect(feedbackTone(0)).toBe('neutral');
    expect(feedbackTone(null)).toBe('neutral');
  });
});

describe('permissions', () => {
  const owner = makeMemberships();
  const admin = owner.map((m) => ({ ...m, role: 'admin' as const }));
  const member = owner.map((m) => ({ ...m, role: 'member' as const }));

  it('lets owners and admins manage and keeps members read-only', () => {
    expect(canManage(owner)).toBe(true);
    expect(canManage(admin)).toBe(true);
    expect(canManage(member)).toBe(false);
    expect(isManagerRole('owner')).toBe(true);
    expect(isManagerRole('admin')).toBe(true);
    expect(isManagerRole('member')).toBe(false);
    expect(isManagerRole(undefined)).toBe(false);
    expect(highestRole(member)).toBe('member');
    expect(highestRole([...member, ...admin])).toBe('admin');
    expect(roleLabel('owner')).toBe('Owner');
  });

  it('resolves the role for a project organization with a safe fallback', () => {
    const project = { ...makeProjects()[0], organization_id: owner[0].organization_id };
    expect(canManageProject(project, owner)).toBe(true);
    expect(canManageProject(project, member)).toBe(false);
    expect(roleForOrg(member, 'unknown-org')).toBe('member');
    expect(canManageProject(null, owner)).toBe(true);
  });
});

describe('wire normalizers tolerate envelope variants without inventing data', () => {
  it('normalizes a trace summary that only provides trace_id', () => {
    const raw = { ...makeTraces()[0] };
    delete (raw as { id?: string }).id;
    const normalized = normalizeTrace(raw);
    expect(normalized.id).toBe(TRACE_IDS.support);
    expect(normalized.project_id).toBe(raw.project_id);
    expect(normalized.run_count).toBe(4);
    expect(normalized.models).toEqual(['gpt-4o-mini']);
    expect(normalized.cost_estimate?.estimated_cost).toBeCloseTo(0.00042);
  });

  it('accepts wrapper envelopes for project/thread/key/trace and fills safe defaults', () => {
    expect(normalizeProject({ project: makeProjects()[0] }).slug).toBe('support-copilot');
    expect(normalizeThread({ thread: { id: 't1', project_id: 'p1', title: null, trace_count: 0, run_count: 0, last_activity_at: null, created_at: '2026-01-01T00:00:00Z' } }).title).toBeNull();
    expect(normalizeApiKey({ api_key: { id: 'k1', project_id: 'p1', name: 'n', prefix: 'p', last4: '1234', scopes: ['ingest'], status: 'active', created_at: '2026-01-01T00:00:00Z', last_used_at: null } }).id).toBe('k1');
    expect(extractKeyMaterial({ api_key: { id: 'k1', project_id: 'p1', name: 'n', prefix: 'p', last4: '1234', scopes: ['ingest'], status: 'active', created_at: 'x', last_used_at: null }, key: 'osm_live_secret', revoked_key_id: 'old' })).toMatchObject({ key: 'osm_live_secret', revokedKeyId: 'old' });
    expect(normalizeFeedbackCreate({ feedback: makeFeedback()[0], deduplicated: true }).deduplicated).toBe(true);
    expect(normalizeFeedbackCreate({}).feedback).toBeNull();
  });

  it('normalizes list envelopes, pagination and me responses', () => {
    expect(normalizeItems({ items: makeProjects() }, 'projects', normalizeProject)).toHaveLength(3);
    expect(normalizeItems({ projects: makeProjects() }, 'projects', normalizeProject)).toHaveLength(3);
    expect(normalizeItems(makeProjects(), 'projects', normalizeProject)).toHaveLength(3);
    expect(normalizeItems({}, 'items', normalizeProject)).toEqual([]);
    const page = normalizePagination({ items: makeTraces().slice(0, 2), total: 30, page: 2, page_size: 25, pages: 2 }, normalizeTrace);
    expect(page).toMatchObject({ total: 30, page: 2, page_size: 25, pages: 2 });
    expect(page.items).toHaveLength(2);
    const me = normalizeMe({ user: { id: 'u', email: 'a@b.c', name: 'A' }, memberships: [{ organization_id: 'o', organization_name: 'Org', role: 'owner' }] });
    expect(me.memberships[0]).toMatchObject({ organization_id: 'o', role: 'owner' });
    expect(normalizeMe({ id: 'u', email: 'a@b.c', name: 'A' }).user.id).toBe('u');
  });

  it('normalizes trace detail and preserves run order + feedback', () => {
    const runs = makeRuns().filter((r) => r.trace_id === TRACE_IDS.support);
    const raw = normalizingTraceDetailFixture(runs);
    const detail = normalizeTraceDetail(raw, 'fallback-project');
    expect(detail.trace.id).toBe(TRACE_IDS.support);
    expect(detail.runs).toHaveLength(4);
    expect(detail.feedback).toHaveLength(1);
    expect(detail.thread?.id).toBe('thread-support-001');
    expect(normalizeTraceDetail({ trace: makeTraces()[0] }, 'fallback').runs).toEqual([]);
  });

  it('normalizes dashboard payloads and treats missing data as null/empty, not fabricated', () => {
    const empty = normalizeDashboard({
      generated_at: '2026-01-01T00:00:00Z',
      project_id: null,
      range: { preset: '24h', from: 'x', to: 'y', bucket: 'hour' },
      metrics: { trace_count: 0, run_count: 0, terminal_run_count: 0, success_rate: null, error_rate: null, running_run_count: 0, avg_latency_ms: null, p50_latency_ms: null, p95_latency_ms: null, input_tokens: 0, output_tokens: 0, total_tokens: 0, cached_tokens: 0, reasoning_tokens: 0, estimated_cost_usd: 0, priced_run_count: 0, unpriced_run_count: 0 },
      trends: [],
      models: [],
      run_types: [],
      latency_histogram: [],
      recent_runs: [],
      data_quality: { notes: ['n1'] },
    });
    expect(empty.metrics.success_rate).toBeNull();
    expect(empty.metrics.avg_latency_ms).toBeNull();
    expect(empty.trends).toEqual([]);
    expect(empty.data_quality.notes).toEqual(['n1']);
    expect(normalizeRun({ id: 'r', trace_id: 't', project_id: 'p', name: 'n', run_type: 'llm', status: 'succeeded' }).tags).toEqual([]);
  });
});

function normalizingTraceDetailFixture(runs: ReturnType<typeof makeRuns>) {
  return {
    trace: makeTraces()[0],
    runs,
    feedback: makeFeedback().filter((f) => f.trace_id === TRACE_IDS.support),
    thread: { id: 'thread-support-001', project_id: '11111111-1111-4111-8111-111111111111', title: 'Order status conversation', metadata: {}, trace_count: 2, run_count: 7, last_activity_at: null, created_at: '2026-12-23T10:00:00Z' },
  };
}
