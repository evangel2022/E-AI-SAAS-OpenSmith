/**
 * In-memory fake of the OpenSmith HTTP API, installed at the `fetch` layer for
 * integration tests. It mirrors docs/API.md + the canonical response shapes
 * agreed with the backend, validates CSRF on unsafe cookie-auth requests, and
 * exposes its state so tests can assert real requests and mutations.
 *
 * Test-only: never imported by production code.
 */
import { vi } from 'vitest';
import type {
  ApiKey,
  DashboardData,
  Feedback,
  Membership,
  OrganizationMember,
  Project,
  Role,
  Run,
  ThreadSummary,
  TraceSummary,
  User,
} from '@/lib/types';
import {
  ORG_ID,
  TEST_CSRF_TOKEN,
  TEST_EMAIL,
  TEST_PASSWORD,
  USER_ID,
  makeApiKeys,
  makeDashboardFixture,
  makeFeedback,
  makeMembers,
  makeMemberships,
  makeProjects,
  makeRuns,
  makeThreads,
  makeTraces,
  makeUser,
} from './fixtures';

export interface RecordedRequest {
  method: string;
  path: string;
  query: Record<string, string>;
  headers: Record<string, string>;
  body: unknown;
}

interface Failure {
  method: string;
  path: string;
  status: number;
  code: string;
  message: string;
}

export interface FakeApi {
  authenticated: boolean;
  bootstrapRequired: boolean;
  credentials: { email: string; password: string };
  user: User | null;
  memberships: Membership[];
  members: OrganizationMember[];
  organization: { id: string; name: string; slug: string; created_at: string; updated_at: string };
  projects: Project[];
  keys: ApiKey[];
  traces: TraceSummary[];
  runs: Run[];
  feedback: Feedback[];
  threads: ThreadSummary[];
  requests: RecordedRequest[];
  issuedKeys: string[];
  dashboardEmpty: boolean;
  readonly exportCount: number;
  lastExportProjectId: string | null;
  lastExportFilename: string | null;
  fetch: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
  requestsTo: (method: string, path: string) => RecordedRequest[];
  failNextRequest: (method: string, path: string, status?: number, code?: string, message?: string) => void;
  expireSession: () => void;
  signIn: () => void;
  signOut: () => void;
  setRole: (role: Role) => void;
}

function clearCsrfCookie(): void {
  document.cookie = 'opensmith_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
}

function setCsrfCookie(value = TEST_CSRF_TOKEN): void {
  document.cookie = `opensmith_csrf=${value}; path=/`;
}

function readCookie(name: string): string | null {
  for (const part of document.cookie.split(';')) {
    const [k, ...rest] = part.trim().split('=');
    if (k === name) return decodeURIComponent(rest.join('='));
  }
  return null;
}

function slugify(value: string): string {
  return (
    value
      .toLowerCase()
      .trim()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'project'
  );
}

export function createFakeApi(options: { bootstrap?: boolean; authenticated?: boolean; role?: Role } = {}): FakeApi {
  const initialRole: Role = options.role ?? 'owner';
  const memberships = makeMemberships().map((m) => ({ ...m, role: initialRole }));
  const members = makeMembers().map((m) => (m.user_id === USER_ID ? { ...m, role: initialRole } : m));
  const organization = {
    id: ORG_ID,
    name: 'Acme Labs',
    slug: 'acme-labs',
    created_at: '2026-12-01T09:00:00Z',
    updated_at: '2026-12-01T09:00:00Z',
  };

  const state: {
    authenticated: boolean;
    bootstrapRequired: boolean;
    credentials: { email: string; password: string };
    user: User | null;
    memberships: Membership[];
    members: OrganizationMember[];
    projects: Project[];
    keys: ApiKey[];
    traces: TraceSummary[];
    runs: Run[];
    feedback: Feedback[];
    threads: ThreadSummary[];
  } = {
    authenticated: options.bootstrap ? false : options.authenticated !== false,
    bootstrapRequired: Boolean(options.bootstrap),
    credentials: { email: TEST_EMAIL, password: TEST_PASSWORD },
    user: options.bootstrap ? null : makeUser(),
    memberships,
    members,
    projects: makeProjects(),
    keys: makeApiKeys(),
    traces: makeTraces(),
    runs: makeRuns(),
    feedback: makeFeedback(),
    threads: makeThreads(),
  };

  const requests: RecordedRequest[] = [];
  const issuedKeys: string[] = [];
  const failures: Failure[] = [];
  let keySeq = 0;
  let feedbackSeq = 0;
  let projectSeq = 0;
  let exportCount = 0;
  let dashboardEmpty = false;
  let lastExportProjectId: string | null = null;
  let lastExportFilename: string | null = null;

  const json = (status: number, body: unknown, headers: Record<string, string> = {}): Response =>
    new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json', ...headers },
    });

  const fail = (status: number, code: string, message: string, fields?: Record<string, string>): Response =>
    json(status, { error: { code, message, ...(fields ? { fields } : {}) } });

  const manager = (): boolean => state.memberships.some((m) => m.role === 'owner' || m.role === 'admin');

  const makeKeyMaterial = (): { full: string; prefix: string; last4: string } => {
    keySeq += 1;
    const hex = ((keySeq * 0x9e3779b1 + 0x12345678) >>> 0).toString(16).padStart(8, '0');
    const tail = ((keySeq * 0x85ebca6b + 0xc2b2ae35) >>> 0).toString(16).padStart(8, '0');
    const full = `osm_live_${(hex + tail).slice(0, 16)}`;
    issuedKeys.push(full);
    return { full, prefix: full.slice(0, 17), last4: full.slice(-4) };
  };

  const zeroDashboard = (range: string, projectId: string | null): DashboardData => {
    const base = makeDashboardFixture();
    return {
      ...base,
      project_id: projectId,
      range: { ...base.range, preset: range, bucket: range === '7d' || range === '30d' ? 'day' : 'hour' },
      metrics: {
        trace_count: 0,
        run_count: 0,
        terminal_run_count: 0,
        success_rate: null,
        error_rate: null,
        running_run_count: 0,
        avg_latency_ms: null,
        p50_latency_ms: null,
        p95_latency_ms: null,
        input_tokens: 0,
        output_tokens: 0,
        total_tokens: 0,
        cached_tokens: 0,
        reasoning_tokens: 0,
        estimated_cost_usd: 0,
        priced_run_count: 0,
        unpriced_run_count: 0,
      },
      trends: [],
      models: [],
      run_types: [],
      latency_histogram: [],
      recent_runs: [],
    };
  };

  const paginate = <T,>(items: T[], params: URLSearchParams): { items: T[]; total: number; page: number; page_size: number; pages: number } => {
    const pageRaw = Number(params.get('page') ?? '1');
    const sizeRaw = Number(params.get('page_size') ?? '25');
    const page = Number.isFinite(pageRaw) && pageRaw >= 1 ? Math.floor(pageRaw) : 1;
    const pageSize = Number.isFinite(sizeRaw) && sizeRaw >= 1 ? Math.min(100, Math.floor(sizeRaw)) : 25;
    const total = items.length;
    const pages = Math.max(1, Math.ceil(total / pageSize));
    const start = (page - 1) * pageSize;
    return { items: items.slice(start, start + pageSize), total, page, page_size: pageSize, pages };
  };

  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const rawUrl = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(rawUrl, 'http://localhost');
    const method = (init?.method ?? 'GET').toUpperCase();
    const headers = new Headers(init?.headers);
    const headerRecord: Record<string, string> = {};
    headers.forEach((value, key) => {
      headerRecord[key.toLowerCase()] = value;
    });
    let body: unknown = undefined;
    if (typeof init?.body === 'string') {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    const pathname = url.pathname;
    const apiPath = pathname.startsWith('/api/v1') ? pathname.slice('/api/v1'.length) || '/' : pathname;
    const query = Object.fromEntries(url.searchParams.entries());
    const recorded: RecordedRequest = { method, path: apiPath, query, headers: headerRecord, body };
    requests.push(recorded);
    await Promise.resolve();

    // Injected one-shot failures (for error-state tests).
    const failureIndex = failures.findIndex((f) => f.method === method && f.path === apiPath);
    if (failureIndex >= 0) {
      const f = failures.splice(failureIndex, 1)[0];
      return fail(f.status, f.code, f.message);
    }

    // CSRF: every unsafe cookie-authenticated request must echo the cookie.
    const csrfExempt = apiPath === '/auth/login' || apiPath === '/auth/bootstrap';
    if (!csrfExempt && ['POST', 'PATCH', 'PUT', 'DELETE'].includes(method) && state.authenticated) {
      const cookie = readCookie('opensmith_csrf');
      if (!cookie || headerRecord['x-csrf-token'] !== cookie) {
        return fail(403, 'csrf_failed', 'Missing or invalid CSRF token');
      }
    }

    const segments = apiPath.split('/').filter(Boolean).map((s) => decodeURIComponent(s));
    const now = new Date().toISOString();

    // ---------------------------------------------------------------- public
    if (method === 'GET' && apiPath === '/meta') {
      return json(200, {
        version: '0.1.1',
        data_format_version: '1',
        bootstrap_required: state.bootstrapRequired,
        otlp: {
          transport: 'http',
          protocols: ['http/protobuf', 'http/json'],
          endpoint: '/api/v1/otlp/v1/traces',
          endpoint_base: '/api/v1/otlp',
        },
        limits: {
          max_payload_bytes: 262144,
          max_batch_bytes: 1048576,
          max_batch_events: 500,
          max_string_chars: 65536,
          otlp_max_body_bytes: 4194304,
        },
      });
    }

    if (method === 'POST' && apiPath === '/auth/bootstrap') {
      if (!state.bootstrapRequired || state.user) {
        return fail(409, 'bootstrap_completed', 'This instance has already been initialized.');
      }
      const b = (body ?? {}) as Record<string, string>;
      const fields: Record<string, string> = {};
      if (!b.email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(b.email)) fields.email = 'Enter a valid email address.';
      if (!b.name || !b.name.trim()) fields.name = 'Name is required.';
      if (!b.organization_name || !b.organization_name.trim()) fields.organization_name = 'Organization name is required.';
      if (!b.password || b.password.length < 10) fields.password = 'Password must be at least 10 characters.';
      if (Object.keys(fields).length > 0) return fail(422, 'validation_error', 'Some fields are invalid.', fields);
      const role: Role = 'owner';
      state.user = { ...makeUser(), email: b.email, name: b.name.trim(), is_instance_admin: true, created_at: now, updated_at: now };
      state.credentials = { email: b.email, password: b.password };
      state.memberships = [
        {
          organization_id: ORG_ID,
          organization_name: b.organization_name.trim(),
          organization_slug: slugify(b.organization_name),
          role,
          user_id: USER_ID,
        },
      ];
      state.members = [
        { user_id: USER_ID, email: b.email, name: b.name.trim(), role, joined_at: now },
        ...members.filter((m) => m.user_id !== USER_ID),
      ];
      state.bootstrapRequired = false;
      return json(201, {
        user: state.user,
        organization: { ...organization, name: b.organization_name.trim(), slug: slugify(b.organization_name) },
        workspace: { id: 'ws-default-0001', name: 'Default workspace' },
      });
    }

    if (method === 'POST' && apiPath === '/auth/login') {
      const b = (body ?? {}) as Record<string, string>;
      if (!state.user || b.email !== state.credentials.email || b.password !== state.credentials.password) {
        return fail(401, 'unauthorized', 'Invalid email or password.');
      }
      state.authenticated = true;
      setCsrfCookie();
      return json(200, { user: state.user, memberships: state.memberships }, { 'set-cookie': `opensmith_csrf=${TEST_CSRF_TOKEN}; Path=/` });
    }

    if (method === 'POST' && apiPath === '/auth/logout') {
      state.authenticated = false;
      clearCsrfCookie();
      return new Response(null, { status: 204 });
    }

    // ------------------------------------------------------------- auth gate
    if (apiPath.startsWith('/auth/') || apiPath === '/auth/me') {
      if (!state.authenticated || !state.user) return fail(401, 'unauthorized', 'Authentication required.');
    }

    if (method === 'GET' && apiPath === '/auth/me') {
      return json(200, { user: state.user, memberships: state.memberships });
    }

    if (method === 'PATCH' && apiPath === '/auth/me') {
      const b = (body ?? {}) as { name?: string };
      const name = (b.name ?? '').trim();
      if (!name || name.length > 120) return fail(422, 'validation_error', 'Display name is invalid.', { name: 'Enter a name between 1 and 120 characters.' });
      state.user = { ...state.user!, name, updated_at: now };
      state.members = state.members.map((m) => (m.user_id === USER_ID ? { ...m, name } : m));
      return json(200, { user: state.user });
    }

    if (method === 'POST' && apiPath === '/auth/change-password') {
      const b = (body ?? {}) as { current_password?: string; new_password?: string };
      if (b.current_password !== state.credentials.password) {
        return fail(400, 'validation_error', 'Current password is incorrect.', { current_password: 'Current password is incorrect.' });
      }
      if (!b.new_password || b.new_password.length < 10 || b.new_password.length > 200) {
        return fail(422, 'validation_error', 'New password must be 10–200 characters.', { new_password: 'New password must be 10–200 characters.' });
      }
      if (b.new_password === b.current_password) {
        return fail(422, 'validation_error', 'New password must differ from the current password.', { new_password: 'Choose a password different from your current one.' });
      }
      state.credentials.password = b.new_password;
      return new Response(null, { status: 204 });
    }

    if (!state.authenticated) return fail(401, 'unauthorized', 'Authentication required.');

    // ------------------------------------------------------------- dashboard
    if (method === 'GET' && apiPath === '/dashboard') {
      const projectId = query.project_id ?? null;
      const range = query.range ?? '24h';
      if (dashboardEmpty) return json(200, zeroDashboard(range, projectId));
      const data = makeDashboardFixture();
      data.generated_at = now;
      data.project_id = projectId;
      data.range = {
        ...data.range,
        preset: range,
        bucket: range === '7d' || range === '30d' || range === 'all' ? 'day' : 'hour',
      };
      data.recent_runs = data.recent_runs.filter((r) => !projectId || r.project_id === projectId);
      return json(200, data);
    }

    // --------------------------------------------------------------- projects
    if (method === 'GET' && apiPath === '/projects') {
      return json(200, { items: state.projects });
    }

    if (method === 'POST' && apiPath === '/projects') {
      if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
      const b = (body ?? {}) as { name?: string; description?: string; retention_days?: number | null };
      const name = (b.name ?? '').trim();
      if (!name) return fail(422, 'validation_error', 'Project name is required.', { name: 'Enter a project name.' });
      projectSeq += 1;
      const project: Project = {
        id: `99999999-9999-4999-8999-${String(projectSeq).padStart(12, '0')}`,
        workspace_id: 'ws-default-0001',
        name,
        slug: slugify(name),
        description: (b.description ?? '').trim(),
        status: 'active',
        retention_days: b.retention_days === undefined ? null : b.retention_days,
        created_at: now,
        updated_at: now,
      };
      state.projects.push(project);
      return json(201, { project });
    }

    if (segments[0] === 'projects' && segments.length === 2) {
      const project = state.projects.find((p) => p.id === segments[1]);
      if (!project) return fail(404, 'project_not_found', 'Project not found.');
      if (method === 'GET') return json(200, { project });
      if (method === 'PATCH') {
        if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
        const b = (body ?? {}) as Partial<Project>;
        if (b.name !== undefined) {
          const name = String(b.name).trim();
          if (!name) return fail(422, 'validation_error', 'Project name is required.', { name: 'Enter a project name.' });
          project.name = name;
          project.slug = slugify(name);
        }
        if (b.description !== undefined) project.description = String(b.description);
        if (b.status !== undefined) project.status = b.status === 'archived' ? 'archived' : 'active';
        if (b.retention_days !== undefined) project.retention_days = b.retention_days === null ? null : Number(b.retention_days);
        project.updated_at = now;
        return json(200, { project });
      }
    }

    // --------------------------------------------------------------- api keys
    if (segments[0] === 'projects' && segments[2] === 'api-keys') {
      const project = state.projects.find((p) => p.id === segments[1]);
      if (!project) return fail(404, 'project_not_found', 'Project not found.');
      if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
      if (segments.length === 3 && method === 'GET') {
        return json(200, { items: state.keys.filter((k) => k.project_id === project.id) });
      }
      if (segments.length === 3 && method === 'POST') {
        const b = (body ?? {}) as { name?: string; scopes?: string[] };
        const name = (b.name ?? '').trim();
        if (!name) return fail(422, 'validation_error', 'Key name is required.', { name: 'Enter a key name.' });
        const material = makeKeyMaterial();
        const apiKey: ApiKey = {
          id: `key-new-${keySeq}`,
          project_id: project.id,
          name,
          prefix: material.prefix,
          last4: material.last4,
          scopes: Array.isArray(b.scopes) && b.scopes.length > 0 ? b.scopes : ['ingest'],
          status: 'active',
          rotated_from_id: null,
          created_at: now,
          last_used_at: null,
          revoked_at: null,
        };
        state.keys.push(apiKey);
        return json(201, { api_key: apiKey, key: material.full });
      }
      if (segments.length === 5 && segments[4] === 'rotate' && method === 'POST') {
        const old = state.keys.find((k) => k.id === segments[3] && k.project_id === project.id);
        if (!old) return fail(404, 'api_key_not_found', 'API key not found.');
        if (old.status === 'revoked') return fail(409, 'invalid_transition', 'A revoked key cannot be rotated.');
        const material = makeKeyMaterial();
        const replacement: ApiKey = {
          id: `key-new-${keySeq}`,
          project_id: project.id,
          name: old.name,
          prefix: material.prefix,
          last4: material.last4,
          scopes: old.scopes,
          status: 'active',
          rotated_from_id: old.id,
          created_at: now,
          last_used_at: null,
          revoked_at: null,
        };
        old.status = 'revoked';
        old.revoked_at = now;
        state.keys.push(replacement);
        return json(200, { api_key: replacement, key: material.full, revoked_key_id: old.id });
      }
      if (segments.length === 4 && method === 'DELETE') {
        const key = state.keys.find((k) => k.id === segments[3] && k.project_id === project.id);
        if (!key) return fail(404, 'api_key_not_found', 'API key not found.');
        key.status = 'revoked';
        key.revoked_at = now;
        return json(200, { api_key: key });
      }
    }

    // ----------------------------------------------------------------- export
    if (segments[0] === 'projects' && segments[2] === 'export' && method === 'GET') {
      const project = state.projects.find((p) => p.id === segments[1]);
      if (!project) return fail(404, 'project_not_found', 'Project not found.');
      exportCount += 1;
      lastExportProjectId = project.id;
      const filename = `opensmith-${project.slug}-20261224T000000Z.ndjson`;
      lastExportFilename = filename;
      const projectTraces = state.traces.filter((t) => t.project_id === project.id);
      const traceIds = new Set(projectTraces.map((t) => t.id));
      const lines: string[] = [
        JSON.stringify({ type: 'export_meta', data_format_version: '1', project_id: project.id, exported_at: now, counts: { traces: projectTraces.length } }),
        ...projectTraces.map((t) => JSON.stringify({ type: 'trace', data: t })),
        ...state.runs.filter((r) => traceIds.has(r.trace_id)).map((r) => JSON.stringify({ type: 'run', data: r })),
        ...state.threads.filter((t) => t.project_id === project.id).map((t) => JSON.stringify({ type: 'thread', data: t })),
        ...state.feedback.filter((f) => f.project_id === project.id).map((f) => JSON.stringify({ type: 'feedback', data: f })),
      ];
      return new Response(lines.join('\n') + '\n', {
        status: 200,
        headers: {
          'content-type': 'application/x-ndjson',
          'content-disposition': `attachment; filename="${filename}"`,
        },
      });
    }

    // ------------------------------------------------------- delete project data
    if (segments[0] === 'projects' && segments[2] === 'data' && method === 'DELETE') {
      if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
      const project = state.projects.find((p) => p.id === segments[1]);
      if (!project) return fail(404, 'project_not_found', 'Project not found.');
      if ((query.confirm ?? '') !== project.slug) {
        return fail(400, 'validation_error', 'Confirmation slug does not match the project slug.', { confirm: `Expected project slug “${project.slug}”.` });
      }
      const traceIds = new Set(state.traces.filter((t) => t.project_id === project.id).map((t) => t.id));
      const deleted = {
        traces: traceIds.size,
        runs: state.runs.filter((r) => traceIds.has(r.trace_id)).length,
        threads: state.threads.filter((t) => t.project_id === project.id).length,
        feedback: state.feedback.filter((f) => f.project_id === project.id || traceIds.has(f.trace_id)).length,
        jobs: traceIds.size,
        batches: traceIds.size,
      };
      state.traces = state.traces.filter((t) => t.project_id !== project.id);
      state.runs = state.runs.filter((r) => !traceIds.has(r.trace_id));
      state.feedback = state.feedback.filter((f) => f.project_id !== project.id && !traceIds.has(f.trace_id));
      state.threads = state.threads.filter((t) => t.project_id !== project.id);
      return json(200, { deleted, project_id: project.id, deleted_at: now });
    }

    // ----------------------------------------------------------------- traces
    if (method === 'GET' && apiPath === '/traces') {
      let items = [...state.traces];
      const projectId = query.project_id;
      if (projectId) items = items.filter((t) => t.project_id === projectId);
      const search = (query.search ?? '').trim().toLowerCase();
      if (search) {
        items = items.filter((t) => {
          const traceRuns = state.runs.filter((r) => r.trace_id === t.id);
          const haystack = [t.id, t.trace_id ?? '', t.name, t.thread_id ?? '', ...t.tags, ...traceRuns.map((r) => r.name)].join('\n').toLowerCase();
          return haystack.includes(search);
        });
      }
      if (query.status) items = items.filter((t) => t.status === query.status);
      if (query.run_type) {
        items = items.filter(
          (t) => t.run_types.includes(query.run_type) || state.runs.some((r) => r.trace_id === t.id && r.run_type === query.run_type),
        );
      }
      if (query.model) {
        const model = query.model.trim().toLowerCase();
        items = items.filter(
          (t) =>
            t.models.some((m) => m.toLowerCase() === model) ||
            state.runs.some((r) => r.trace_id === t.id && (r.model ?? '').toLowerCase() === model),
        );
      }
      if (query.thread_id) items = items.filter((t) => t.thread_id === query.thread_id);
      if (query.from) items = items.filter((t) => (t.start_time ?? '') >= query.from);
      if (query.to) items = items.filter((t) => (t.start_time ?? '') <= query.to);
      items.sort((a, b) => (b.start_time ?? '').localeCompare(a.start_time ?? '') || b.id.localeCompare(a.id));
      return json(200, paginate(items, new URLSearchParams(query)));
    }

    if (segments[0] === 'traces' && segments.length === 2 && method === 'GET') {
      const projectId = query.project_id;
      if (!projectId) return fail(422, 'validation_error', 'project_id is required for trace detail.', { project_id: 'project_id is required.' });
      const trace = state.traces.find((t) => (t.id === segments[1] || t.trace_id === segments[1]) && t.project_id === projectId);
      if (!trace) return fail(404, 'trace_not_found', 'Trace not found.');
      const traceRuns = state.runs
        .filter((r) => r.trace_id === trace.id)
        .sort((a, b) => (a.start_time ?? '').localeCompare(b.start_time ?? '') || a.id.localeCompare(b.id));
      const thread = state.threads.find((t) => t.id === trace.thread_id && t.project_id === projectId) ?? null;
      return json(200, {
        trace,
        runs: traceRuns,
        feedback: state.feedback.filter((f) => f.trace_id === trace.id),
        thread,
      });
    }

    // ---------------------------------------------------------------- threads
    if (method === 'GET' && apiPath === '/threads') {
      let items = [...state.threads];
      if (query.project_id) items = items.filter((t) => t.project_id === query.project_id);
      const search = (query.search ?? '').trim().toLowerCase();
      if (search) items = items.filter((t) => t.id.toLowerCase().includes(search) || (t.title ?? '').toLowerCase().includes(search));
      items.sort((a, b) => (b.last_activity_at ?? '').localeCompare(a.last_activity_at ?? ''));
      const total = items.length;
      const page = paginate(items, new URLSearchParams(query));
      return json(200, {
        ...page,
        thread_count: total,
        items: page.items.map((t) => ({ ...t, thread_count: total })),
      });
    }

    if (segments[0] === 'threads' && segments.length === 2 && method === 'GET') {
      const projectId = query.project_id;
      if (!projectId) return fail(422, 'validation_error', 'project_id is required for thread detail.', { project_id: 'project_id is required.' });
      const thread = state.threads.find((t) => t.id === segments[1] && t.project_id === projectId);
      if (!thread) return fail(404, 'thread_not_found', 'Thread not found.');
      const traces = state.traces
        .filter((t) => t.thread_id === thread.id && t.project_id === projectId)
        .sort((a, b) => (a.start_time ?? '').localeCompare(b.start_time ?? ''));
      const traceIds = new Set(traces.map((t) => t.id));
      const runs = state.runs
        .filter((r) => traceIds.has(r.trace_id))
        .sort((a, b) => (a.start_time ?? '').localeCompare(b.start_time ?? ''));
      return json(200, {
        thread,
        traces,
        runs,
        feedback: state.feedback.filter((f) => traceIds.has(f.trace_id)),
      });
    }

    // --------------------------------------------------------------- feedback
    if (method === 'POST' && apiPath === '/feedback') {
      const b = (body ?? {}) as Record<string, unknown>;
      const runId = typeof b.run_id === 'string' ? b.run_id : '';
      const run = state.runs.find((r) => r.id === runId);
      if (!run) return fail(404, 'run_not_found', 'Run not found.');
      if (b.project_id && b.project_id !== run.project_id) return fail(404, 'run_not_found', 'Run not found.');
      const hasScore = typeof b.score === 'number' && Number.isFinite(b.score);
      const comment = typeof b.comment === 'string' ? b.comment.trim() : '';
      if (b.score !== undefined && b.score !== null && typeof b.score !== 'number') {
        return fail(422, 'validation_error', 'Score must be a number.', { score: 'Score must be a number.' });
      }
      if (!hasScore && !comment) {
        return fail(422, 'validation_error', 'At least one of score or comment is required.', { comment: 'At least one of score or comment is required.' });
      }
      feedbackSeq += 1;
      const created: Feedback = {
        id: `fb-new-${feedbackSeq}`,
        project_id: run.project_id,
        run_id: run.id,
        trace_id: run.trace_id,
        key: typeof b.key === 'string' && b.key.trim() ? b.key.trim() : 'quality',
        score: hasScore ? (b.score as number) : null,
        comment: comment || null,
        source: b.source === 'human' ? 'human' : 'user',
        created_by_user_id: state.user?.id ?? null,
        created_by_label: typeof b.created_by_label === 'string' ? b.created_by_label : (state.user?.name ?? null),
        metadata: (b.metadata as Record<string, unknown>) ?? {},
        created_at: now,
      };
      state.feedback.push(created);
      return json(201, { feedback: created, deduplicated: false });
    }

    if (segments[0] === 'feedback' && segments.length === 2 && method === 'DELETE') {
      if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
      const index = state.feedback.findIndex((f) => f.id === segments[1]);
      if (index < 0) return fail(404, 'feedback_not_found', 'Feedback not found.');
      state.feedback.splice(index, 1);
      return new Response(null, { status: 204 });
    }

    // ----------------------------------------------------------- organizations
    if (segments[0] === 'organizations' && segments.length === 3 && segments[2] === 'members' && method === 'GET') {
      if (!state.memberships.some((m) => m.organization_id === segments[1])) {
        return fail(404, 'organization_not_found', 'Organization not found.');
      }
      return json(200, { items: state.members });
    }

    if (segments[0] === 'organizations' && segments.length === 2 && method === 'PATCH') {
      if (!state.memberships.some((m) => m.organization_id === segments[1])) {
        return fail(404, 'organization_not_found', 'Organization not found.');
      }
      if (!manager()) return fail(403, 'forbidden', 'Owner or admin role required.');
      const b = (body ?? {}) as { name?: string };
      const name = (b.name ?? '').trim();
      if (!name || name.length > 120) return fail(422, 'validation_error', 'Organization name is invalid.', { name: 'Enter an organization name.' });
      organization.name = name;
      organization.slug = slugify(name);
      organization.updated_at = now;
      state.memberships = state.memberships.map((m) => ({ ...m, organization_name: name, organization_slug: organization.slug }));
      return json(200, { organization });
    }

    return fail(404, 'not_found', `Fake API has no route for ${method} ${apiPath}`);
  };

  const api: FakeApi = {
    get authenticated() {
      return state.authenticated;
    },
    set authenticated(value: boolean) {
      state.authenticated = value;
    },
    get bootstrapRequired() {
      return state.bootstrapRequired;
    },
    set bootstrapRequired(value: boolean) {
      state.bootstrapRequired = value;
    },
    get credentials() {
      return state.credentials;
    },
    set credentials(value) {
      state.credentials = value;
    },
    get user() {
      return state.user;
    },
    set user(value) {
      state.user = value;
    },
    get memberships() {
      return state.memberships;
    },
    get members() {
      return state.members;
    },
    organization,
    get projects() {
      return state.projects;
    },
    get keys() {
      return state.keys;
    },
    get traces() {
      return state.traces;
    },
    get runs() {
      return state.runs;
    },
    get feedback() {
      return state.feedback;
    },
    get threads() {
      return state.threads;
    },
    requests,
    issuedKeys,
    get dashboardEmpty() {
      return dashboardEmpty;
    },
    set dashboardEmpty(value: boolean) {
      dashboardEmpty = value;
    },
    get lastExportProjectId() {
      return lastExportProjectId;
    },
    get lastExportFilename() {
      return lastExportFilename;
    },
    get exportCount() {
      return exportCount;
    },
    fetch: fetchImpl,
    requestsTo: (method: string, path: string) => requests.filter((r) => r.method === method.toUpperCase() && r.path === path),
    failNextRequest: (method, path, status = 500, code = 'internal_error', message = 'The server hit an unexpected error.') => {
      failures.push({ method: method.toUpperCase(), path, status, code, message });
    },
    expireSession: () => {
      state.authenticated = false;
      clearCsrfCookie();
    },
    signIn: () => {
      state.authenticated = true;
      setCsrfCookie();
    },
    signOut: () => {
      state.authenticated = false;
      clearCsrfCookie();
    },
    setRole: (role: Role) => {
      state.memberships = state.memberships.map((m) => ({ ...m, role }));
      state.members = state.members.map((m) => (m.user_id === USER_ID ? { ...m, role } : m));
    },
  } as FakeApi;

  return api;
}

/** Install the fake API at the global fetch layer and set up the CSRF cookie when signed in. */
export function installFakeApi(api: FakeApi = createFakeApi()): FakeApi {
  vi.stubGlobal('fetch', api.fetch);
  if (api.authenticated) setCsrfCookie();
  else clearCsrfCookie();
  return api;
}

export { clearCsrfCookie, setCsrfCookie, readCookie };
