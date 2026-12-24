import { test, expect } from '../helpers/fixtures';
import type { Page } from '@playwright/test';
import * as crypto from 'node:crypto';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { ROOT, browserDir } from '../helpers/paths';

/**
 * OpenSmith v0.1.1 — dedicated cross-browser states spec (C01–C03).
 *
 * The 9-case acceptance spec covers the happy paths, filters, run tree,
 * feedback and settings. This spec adds the states that acceptance does not
 * cover in depth, in every real browser:
 *   C01  error states: dashboard 500 -> error + "Try again" recovers;
 *        trace explorer 500 -> error + retry; trace detail 500 -> error + retry;
 *        unknown trace -> "Trace not found in this project" (real 404).
 *   C02  empty states: fresh empty project -> dashboard hints (trend/models/
 *        latency/recent runs), Trace Explorer empty, Threads empty; no-match
 *        search empty states for traces and threads; reset restores the rows.
 *   C03  data refresh: ingest via the real API key -> dashboard Refresh shows
 *        the new run; trace list Refresh shows a second trace; trace detail
 *        Refresh picks up API-created feedback without a page reload.
 *
 * C02/C03 create their own temporary projects via the real admin API
 * (session cookie + CSRF) so they never perturb the seeded acceptance project
 * counts that T02/T03/T08 assert. No success-path API mocking: only C01 uses
 * page.route to inject HTTP 500 for the error-state probe; every retry hits the
 * real backend.
 */

const fixture = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'ui-fixture.json'), 'utf8'));
const creds = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json'), 'utf8'));
const ADMIN_EMAIL: string = process.env.OPENSMITH_ADMIN_EMAIL || creds.email;
const ADMIN_PASSWORD: string = process.env.OPENSMITH_ADMIN_PASSWORD || creds.password;
const F = fixture.traces;
const P: string = fixture.project_id;
const RUN_TAG = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

function shotsDir(projectName: string): string {
  const d = path.join(browserDir(projectName), 'screenshots');
  fs.mkdirSync(d, { recursive: true });
  return d;
}

async function shot(page: Page, name: string) {
  await page.waitForTimeout(300);
  await page.screenshot({ path: path.join(shotsDir(test.info().project.name), name), animations: 'disabled' });
}

async function login(page: Page, email: string = ADMIN_EMAIL, password: string = ADMIN_PASSWORD) {
  await page.goto('/login');
  await expect(page.getByTestId('login-form')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('login-email').fill(email);
  await page.getByTestId('login-password').fill(password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((url) => !url.pathname.startsWith('/login'), { timeout: 30_000 });
  await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });
}

async function scopeProject(page: Page, projectId: string, projectName: string) {
  await page.getByTestId('project-switcher').click();
  await page.getByTestId(`project-option-${projectId}`).click();
  await expect(page.getByTestId('project-switcher')).toContainText(projectName, { timeout: 20_000 });
}

/**
 * Switch project scope when the target is not reachable in the project-switcher
 * viewport (the shared stack accumulates many projects, and newly API-created
 * projects sit at the bottom of the Radix menu). Uses the app's own persisted
 * scope mechanism (localStorage `opensmith.project`, the same key the switcher
 * writes) and reloads, then verifies the switcher displays the project.
 * The project-switcher UI itself is still exercised by acceptance T02–T05.
 */
async function setProjectScope(page: Page, projectId: string, projectName: string) {
  await page.evaluate((id) => {
    try {
      window.localStorage.setItem('opensmith.project', id);
    } catch {
      /* ignore */
    }
  }, projectId);
  await page.reload();
  await expect(page.getByTestId('project-switcher')).toContainText(projectName, { timeout: 30_000 });
}

async function csrfHeaders(page: Page): Promise<Record<string, string>> {
  const cookies = await page.context().cookies();
  const token = cookies.find((c) => c.name === 'opensmith_csrf')?.value;
  if (!token) throw new Error('opensmith_csrf cookie missing after login');
  return { 'X-CSRF-Token': token };
}

async function archiveProject(page: Page, projectId: string): Promise<void> {
  try {
    const headers = await csrfHeaders(page);
    await page.request.patch(`/api/v1/projects/${projectId}`, { headers, data: { status: 'archived' } });
  } catch {
    /* best-effort cleanup; not part of the assertions */
  }
}

interface FreshProject {
  id: string;
  name: string;
  slug: string;
  key: string;
}

async function createFreshProject(page: Page, label: string): Promise<FreshProject> {
  const name = `QA Cross-Browser ${label} ${RUN_TAG}`;
  const headers = await csrfHeaders(page);
  const res = await page.request.post('/api/v1/projects', {
    headers,
    data: { name, description: 'Temporary project for cross-browser empty/refresh state checks' },
  });
  const text = await res.text();
  expect(res.ok(), `POST /api/v1/projects -> ${res.status()} ${text.slice(0, 200)}`).toBeTruthy();
  const body = JSON.parse(text);
  const project = body.project ?? body;
  expect(project.id, 'created project id').toBeTruthy();

  const keyRes = await page.request.post(`/api/v1/projects/${project.id}/api-keys`, {
    headers,
    data: { name: `cross-browser-${label}-${RUN_TAG}`, scopes: ['ingest'] },
  });
  const keyText = await keyRes.text();
  expect(keyRes.ok(), `POST api-keys -> ${keyRes.status()} ${keyText.slice(0, 200)}`).toBeTruthy();
  const keyBody = JSON.parse(keyText);
  const key: string = keyBody.key ?? keyBody.api_key ?? keyBody.full_key;
  expect(key, 'created API key full value').toMatch(/^osm_live_/);
  return { id: project.id, name: project.name ?? name, slug: project.slug ?? '', key };
}

function newRunId(): string {
  return crypto.randomBytes(16).toString('hex');
}

async function ingestRun(page: Page, key: string, runId: string, name: string): Promise<void> {
  const end = Date.now();
  const res = await page.request.post('/api/v1/runs', {
    headers: { Authorization: `Bearer ${key}` },
    data: {
      id: runId,
      name,
      run_type: 'llm',
      status: 'succeeded',
      start_time: new Date(end - 1500).toISOString(),
      end_time: new Date(end).toISOString(),
      model: 'gpt-4o-mini',
      provider: 'openai',
      token_usage: { input_tokens: 100, output_tokens: 20 },
      inputs: { question: `cross-browser refresh input for ${name}` },
      outputs: { text: `cross-browser refresh output for ${name}` },
      tags: ['qa-cross-browser'],
    },
  });
  const text = await res.text();
  expect(res.status(), `POST /api/v1/runs (${name}) -> ${res.status()} ${text.slice(0, 200)}`).toBe(202);
}

async function waitForTrace(page: Page, projectId: string, runName: string, timeout = 75_000): Promise<string> {
  let last: any = null;
  await expect
    .poll(
      async () => {
        const res = await page.request.get('/api/v1/traces', {
          params: { project_id: projectId, search: runName, page_size: 10 },
        });
        if (!res.ok()) return -1;
        last = await res.json();
        return last.total ?? 0;
      },
      { timeout, intervals: [300, 500, 750, 1000] },
    )
    .toBeGreaterThanOrEqual(1);
  const item = (last.items ?? []).find((t: any) => t.name === runName) ?? last.items[0];
  expect(item, `trace for ${runName} returned by GET /traces`).toBeTruthy();
  return item.id as string;
}

test('C01 error states: dashboard / trace explorer / trace detail 500 -> error UI -> Try again recovers; unknown trace 404', async ({ page }) => {
  test.setTimeout(180_000);
  const SIM = 'Simulated backend failure (cross-browser error-state probe)';

  // ---- dashboard: inject HTTP 500 on the very first dashboard request after login
  await page.goto('/login');
  await expect(page.getByTestId('login-form')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('login-email').fill(ADMIN_EMAIL);
  await page.getByTestId('login-password').fill(ADMIN_PASSWORD);
  let failDashboard = true;
  await page.route(/\/api\/v1\/dashboard(\?|$)/, (route) => {
    if (failDashboard) {
      failDashboard = false;
      return route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ detail: SIM }),
      });
    }
    return route.continue();
  });
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 30_000 });
  await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });

  await expect(page.getByTestId('dashboard-error')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('dashboard-error')).toContainText('Could not load the dashboard');
  await expect(page.getByTestId('dashboard-error')).toContainText(SIM);
  await expect(page.getByRole('alert').filter({ hasText: 'Could not load the dashboard' })).toBeVisible();
  await shot(page, 'cross-dashboard-error.png');

  await page.unroute(/\/api\/v1\/dashboard(\?|$)/);
  await page.getByTestId('dashboard-error').getByRole('button', { name: /Try again/i }).click();
  await expect(page.getByTestId('dashboard-error')).toHaveCount(0, { timeout: 20_000 });
  await expect(page.getByTestId('metric-traces')).toBeVisible({ timeout: 30_000 });
  // real recovery: scope to the seeded acceptance project and compare with the real API
  await scopeProject(page, P, fixture.project_name);
  await page.getByTestId('range-30d').click();
  await expect(page.getByTestId('metric-traces')).toContainText('31', { timeout: 20_000 });
  await expect(page.getByTestId('recent-run-row').first()).toBeVisible({ timeout: 20_000 });

  // ---- trace explorer: 500 -> error -> Try again -> real rows
  let failTraces = true;
  const tracesRoute = /\/api\/v1\/traces(\?|$)/;
  await page.route(tracesRoute, (route) => {
    if (failTraces) {
      failTraces = false;
      return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: SIM }) });
    }
    return route.continue();
  });
  await page.getByTestId('nav-traces').click();
  await page.waitForURL(/\/traces/, { timeout: 20_000 });
  await expect(page.getByTestId('traces-error')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('traces-error')).toContainText('Could not load traces');
  await expect(page.getByTestId('traces-error')).toContainText(SIM);
  await shot(page, 'cross-traces-error.png');

  await page.unroute(tracesRoute);
  await page.getByTestId('traces-error').getByRole('button', { name: /Try again/i }).click();
  await expect(page.getByTestId('traces-error')).toHaveCount(0, { timeout: 20_000 });
  await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 30_000 });
  await expect(page.getByTestId('trace-total')).toHaveText('31 traces');

  // ---- trace detail: 500 -> error -> Try again -> real run tree
  let failDetail = true;
  const detailRoute = /\/api\/v1\/traces\/[0-9a-f]+(\?|$)/;
  await page.route(detailRoute, (route) => {
    if (failDetail) {
      failDetail = false;
      return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ detail: SIM }) });
    }
    return route.continue();
  });
  await page.goto(`/traces/${F.success.trace_id}`);
  await expect(page.getByTestId('trace-error')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('trace-error')).toContainText('Could not load this trace');
  await expect(page.getByTestId('trace-error')).toContainText(SIM);
  await shot(page, 'cross-trace-detail-error.png');

  await page.unroute(detailRoute);
  await page.getByTestId('trace-error').getByRole('button', { name: /Try again/i }).click();
  await expect(page.getByTestId('trace-error')).toHaveCount(0, { timeout: 20_000 });
  await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('trace-name')).toHaveText('qa.research.agent');
  await expect(page.getByTestId('run-tree-node')).toHaveCount(4, { timeout: 30_000 });

  // ---- unknown trace: real 404 -> not-found empty/error state (no fault injection)
  await page.goto(`/traces/${'f'.repeat(32)}`);
  await expect(page.getByTestId('trace-error')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('trace-error')).toContainText('Trace not found in this project');
  await expect(page.getByTestId('trace-error').getByRole('link', { name: /Back to trace explorer/i })).toBeVisible();
  await shot(page, 'cross-trace-not-found.png');
});

test('C02 empty states: fresh project dashboard/traces/threads empty + no-match searches and reset', async ({ page }) => {
  test.setTimeout(180_000);
  await login(page);
  const fresh = await createFreshProject(page, 'empty');
  try {
    await setProjectScope(page, fresh.id, fresh.name);

    // ---- dashboard: empty in every panel
    await expect(page.getByTestId('dashboard-empty-hint')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('metric-traces')).toContainText('0');
    await expect(page.getByTestId('metric-runs')).toContainText('0');
    await expect(page.getByTestId('trend-empty')).toBeVisible();
    await expect(page.getByTestId('trend-empty')).toContainText('No activity in this window');
    await expect(page.getByTestId('models-empty')).toBeVisible();
    await expect(page.getByTestId('latency-empty')).toBeVisible();
    await expect(page.getByTestId('recent-runs-empty')).toBeVisible();
    await expect(page.getByTestId('recent-run-row')).toHaveCount(0);
    await shot(page, 'cross-dashboard-empty.png');

    // ---- trace explorer: "No traces yet" (not the filtered empty state)
    await page.getByTestId('nav-traces').click();
    await page.waitForURL(/\/traces/, { timeout: 20_000 });
    await expect(page.getByTestId('trace-results')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('traces-empty')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('traces-empty')).toContainText('No traces yet');
    await expect(page.getByTestId('traces-empty-filtered')).toHaveCount(0);
    await expect(page.getByTestId('trace-total')).toHaveText('0 traces');
    await expect(page.getByTestId('trace-row')).toHaveCount(0);
    await shot(page, 'cross-traces-empty.png');

    // ---- threads: "No threads yet", then no-match search empty state
    await page.getByTestId('nav-threads').click();
    await page.waitForURL(/\/threads/, { timeout: 20_000 });
    await expect(page.getByTestId('threads-empty')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('threads-empty')).toContainText('No threads yet');
    await expect(page.getByTestId('thread-card')).toHaveCount(0);
    await page.getByTestId('thread-search').fill('zzz-no-such-thread-crossbrowser');
    await expect(page.getByTestId('threads-empty-search')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('threads-empty-search')).toContainText('No threads match your search');
    await shot(page, 'cross-threads-empty-search.png');
    await page.getByTestId('threads-empty-search').getByRole('button', { name: /Clear search/i }).click();
    await expect(page.getByTestId('threads-empty')).toBeVisible({ timeout: 20_000 });

    // ---- seeded project: no-match trace search -> filtered empty -> Reset filters restores 25 rows
    await setProjectScope(page, P, fixture.project_name);
    await expect(page.getByTestId('thread-card').first()).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('nav-traces').click();
    await page.waitForURL(/\/traces/, { timeout: 20_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 30_000 });
    await page.getByTestId('trace-search').fill('zzz-no-such-trace-crossbrowser');
    await expect(page.getByTestId('trace-total')).toHaveText('0 traces', { timeout: 20_000 });
    await expect(page.getByTestId('traces-empty-filtered')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('traces-empty-filtered')).toContainText('No traces match these filters');
    await expect(page.getByTestId('trace-row')).toHaveCount(0);
    await shot(page, 'cross-traces-empty-filtered.png');
    await page.getByTestId('traces-empty-filtered').getByRole('button', { name: /Reset filters/i }).click();
    await expect(page.getByTestId('trace-total')).toHaveText('31 traces', { timeout: 20_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 20_000 });

    // ---- seeded project: no-match thread search -> empty-search -> Clear search restores cards
    await page.getByTestId('nav-threads').click();
    await page.waitForURL(/\/threads/, { timeout: 20_000 });
    await expect(page.getByTestId('thread-card').first()).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('thread-search').fill('zzz-no-such-thread-crossbrowser');
    await expect(page.getByTestId('threads-empty-search')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('thread-card')).toHaveCount(0);
    await page.getByTestId('threads-empty-search').getByRole('button', { name: /Clear search/i }).click();
    await expect(page.getByTestId('thread-card').first()).toBeVisible({ timeout: 20_000 });

    // ---- custom time range via the datetime-local inputs (future window -> empty filtered state)
    await page.getByTestId('nav-traces').click();
    await page.waitForURL(/\/traces/, { timeout: 20_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 30_000 });
    await page.getByTestId('filter-range').selectOption('custom');
    await expect(page.getByTestId('filter-from')).toBeVisible({ timeout: 10_000 });
    const fromInput = page.getByTestId('filter-from');
    const toInput = page.getByTestId('filter-to');
    // Playwright WebKit on Windows has no native datetime-local picker, so the
    // input falls back to type=text. Fast fill()/pressSequentially garbles the
    // controlled React value there (test-harness artifact); human-speed typing
    // works (see helpers/probe-webkit-datetime2-slow.mjs evidence). Chromium and
    // Firefox expose a native datetime-local input and are filled directly.
    const textFallback = (await fromInput.evaluate((el) => (el as HTMLInputElement).type)) === 'text';
    if (textFallback) {
      await fromInput.click();
      await fromInput.pressSequentially('2035-01-01T00:00', { delay: 120 });
      await toInput.click();
      await toInput.pressSequentially('2035-01-02T00:00', { delay: 120 });
    } else {
      await fromInput.fill('2035-01-01T00:00');
      await toInput.fill('2035-01-02T00:00');
    }
    expect(page.url()).toContain('range=custom');
    expect(page.url()).toContain('from=2035-01-01T00');
    await expect(page.getByTestId('trace-total')).toHaveText('0 traces', { timeout: 20_000 });
    await expect(page.getByTestId('traces-empty-filtered')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(0);
    await shot(page, 'cross-traces-custom-range-empty.png');
    await page.getByTestId('traces-empty-filtered').getByRole('button', { name: /Reset filters/i }).click();
    await expect(page.getByTestId('trace-total')).toHaveText('31 traces', { timeout: 20_000 });
    await expect(page.getByTestId('filter-from')).toHaveCount(0);
  } finally {
    await archiveProject(page, fresh.id);
  }
});

test('C03 data refresh: dashboard, trace list and trace detail pick up newly ingested data / feedback', async ({ page }) => {
  test.setTimeout(240_000);
  await login(page);
  const fresh = await createFreshProject(page, 'refresh');
  const run1 = { id: newRunId(), name: 'qa.cross.refresh.one' };
  const run2 = { id: newRunId(), name: 'qa.cross.refresh.two' };
  try {
    await setProjectScope(page, fresh.id, fresh.name);
    await expect(page.getByTestId('dashboard-empty-hint')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('metric-runs')).toContainText('0');

    // ---- ingest run 1 through the real API key, wait until the worker persisted it
    await ingestRun(page, fresh.key, run1.id, run1.name);
    await waitForTrace(page, fresh.id, run1.name);

    const dashResp = page.waitForResponse(
      (r) => r.request().method() === 'GET' && /\/api\/v1\/dashboard(\?|$)/.test(r.url()),
      { timeout: 20_000 },
    );
    await page.getByTestId('dashboard-refresh').click();
    expect((await dashResp).status()).toBe(200);
    await expect(page.getByTestId('metric-runs')).toContainText('1', { timeout: 20_000 });
    await expect(page.getByTestId('dashboard-empty-hint')).toHaveCount(0);
    await expect(page.getByTestId('recent-run-row').first()).toContainText(run1.name, { timeout: 20_000 });
    await shot(page, 'cross-dashboard-refreshed.png');

    // ---- trace explorer: sees run 1, then its Refresh picks up run 2
    await page.getByTestId('nav-traces').click();
    await page.waitForURL(/\/traces/, { timeout: 20_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(1, { timeout: 30_000 });
    await expect(page.getByTestId('trace-total')).toHaveText('1 trace');
    await expect(page.getByTestId('trace-row')).toContainText(run1.name);

    await ingestRun(page, fresh.key, run2.id, run2.name);
    await waitForTrace(page, fresh.id, run2.name);

    const listResp = page.waitForResponse(
      (r) => r.request().method() === 'GET' && /\/api\/v1\/traces(\?|$)/.test(r.url()),
      { timeout: 20_000 },
    );
    await page.getByTestId('traces-refresh').click();
    expect((await listResp).status()).toBe(200);
    await expect(page.getByTestId('trace-row')).toHaveCount(2, { timeout: 20_000 });
    await expect(page.getByTestId('trace-total')).toHaveText('2 traces');
    await expect(page.getByTestId('trace-row').filter({ hasText: run2.name })).toHaveCount(1);
    await shot(page, 'cross-traces-refreshed.png');

    // ---- trace detail: open run 1's trace, verify no feedback, add feedback via API, Refresh updates the inspector
    const trace1 = await waitForTrace(page, fresh.id, run1.name);
    await page.getByTestId('trace-row').filter({ hasText: run1.name }).getByTestId('trace-link').click();
    await page.waitForURL(new RegExp(`/traces/${trace1}`), { timeout: 20_000 });
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('run-tree-node')).toHaveCount(1, { timeout: 30_000 });
    await expect(page.getByTestId('run-inspector-title')).toHaveText(run1.name);
    await page.getByTestId('run-tab-feedback').click();
    await expect(page.getByTestId('feedback-panel')).toBeVisible();
    await expect(page.getByTestId('feedback-item')).toHaveCount(0);
    await expect(page.getByTestId('feedback-panel')).toContainText('No feedback for this run yet');
    await shot(page, 'cross-trace-detail-before-refresh.png');

    const comment = `Cross-browser refresh feedback (${RUN_TAG})`;
    const fbRes = await page.request.post('/api/v1/feedback', {
      headers: { Authorization: `Bearer ${fresh.key}` },
      data: {
        run_id: run1.id,
        project_id: fresh.id,
        key: 'quality',
        score: 1,
        comment,
        source: 'programmatic',
        created_by_label: 'cross-browser-qa',
      },
    });
    const fbText = await fbRes.text();
    expect(fbRes.ok(), `POST /api/v1/feedback -> ${fbRes.status()} ${fbText.slice(0, 200)}`).toBeTruthy();

    const detailResp = page.waitForResponse(
      (r) =>
        r.request().method() === 'GET' &&
        new RegExp(`/api/v1/traces/${trace1}(\\?|$)`).test(r.url()),
      { timeout: 20_000 },
    );
    await page.getByTestId('trace-refresh').click();
    expect((await detailResp).status()).toBe(200);
    await expect(page.getByTestId('feedback-item')).toHaveCount(1, { timeout: 20_000 });
    await expect(page.getByTestId('feedback-item')).toContainText(comment);
    await expect(page.getByTestId('feedback-item')).toContainText('+1');
    await shot(page, 'cross-trace-detail-refreshed.png');

    // reload without any client state proves the feedback is server-side and Refresh was a real re-fetch
    await page.reload();
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('run-tab-feedback').click();
    await expect(page.getByTestId('feedback-item')).toHaveCount(1, { timeout: 20_000 });
    await expect(page.getByTestId('feedback-item')).toContainText(comment);
  } finally {
    await archiveProject(page, fresh.id);
  }
});
