import { test, expect, attachPageDiagnostics } from '../helpers/fixtures';
import type { Page } from '@playwright/test';
import { browserKey } from '../helpers/paths';
import * as fs from 'node:fs';
import * as path from 'node:path';

/**
 * OpenSmith v0.1.1 — real-stack browser acceptance (independent QA).
 *
 * Runs against the real Compose stack through the Web origin. No API mocks.
 * Seed data is created by tests/qa/seed_ui.py via real HTTP ingestion; the
 * fixture below only records IDs/expected counts (it is NOT served to the UI).
 *
 * Prereqs: stack healthy, Playwright `chrome` channel installed.
 * Run: cd tests/e2e && npx playwright test specs/acceptance.spec.ts
 */

const ROOT = path.resolve(__dirname, '..', '..', '..');
const LEGACY_SHOTS = path.join(ROOT, 'docs', 'screenshots');
const FIXTURE_PATH = path.join(ROOT, 'artifacts', 'qa', 'ui-fixture.json');
const CREDS_PATH = path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json');
const LEGACY_EVIDENCE_DIR = path.join(ROOT, 'artifacts', 'e2e');

/**
 * v0.1.1 cross-browser mode (set by playwright.cross-browser.config.ts and the
 * run-cross-browser runner): screenshots and evidence go to
 * artifacts/v0.1.1/browser/<chromium|firefox|webkit>/ and docs/screenshots is
 * never written. The legacy Chrome flow (default config) keeps its original
 * docs/screenshots + artifacts/e2e locations unchanged.
 */
const CROSS_BROWSER = process.env.OPENSMITH_CROSS_BROWSER === '1';

function loadJson<T = any>(p: string): T {
  return JSON.parse(fs.readFileSync(p, 'utf8')) as T;
}

const fixture = loadJson(FIXTURE_PATH);
const creds = loadJson(CREDS_PATH);
const ADMIN_EMAIL: string = process.env.OPENSMITH_ADMIN_EMAIL || creds.email;
const ADMIN_PASSWORD: string = process.env.OPENSMITH_ADMIN_PASSWORD || creds.password;

const F = fixture.traces;
const P = fixture.project_id;
const STAMP = fixture.marker.replace(/^qa-ui-/, '');

function ensureDir(p: string) {
  fs.mkdirSync(p, { recursive: true });
}

function currentBrowserKey(): string {
  try {
    return browserKey(test.info().project.name);
  } catch {
    return process.env.OPENSMITH_BROWSER_KEY || 'chromium';
  }
}

function shotsDir(): string {
  const dir = CROSS_BROWSER ? path.join(ROOT, 'artifacts', 'v0.1.1', 'browser', currentBrowserKey(), 'screenshots') : LEGACY_SHOTS;
  ensureDir(dir);
  return dir;
}

function evidenceDir(): string {
  const dir = CROSS_BROWSER ? path.join(ROOT, 'artifacts', 'v0.1.1', 'browser', currentBrowserKey(), 'e2e') : LEGACY_EVIDENCE_DIR;
  ensureDir(dir);
  return dir;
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

async function scopeProject(page: Page, projectId: string = P, projectName: string = fixture.project_name) {
  await page.getByTestId('project-switcher').click();
  await page.getByTestId(`project-option-${projectId}`).click();
  await expect(page.getByTestId('project-switcher')).toContainText(projectName, { timeout: 20_000 });
}

async function openTraces(page: Page) {
  await page.getByTestId('nav-traces').click();
  await page.waitForURL(/\/traces/);
  await expect(page.getByTestId('trace-results')).toBeVisible({ timeout: 20_000 });
}

async function searchTraces(page: Page, text: string, expected: number) {
  const input = page.getByTestId('trace-search');
  await input.fill(text);
  await expect(page.getByTestId('trace-row')).toHaveCount(expected, { timeout: 15_000 });
}

async function shot(page: Page, name: string, fullPage = false) {
  await page.waitForTimeout(350);
  await page.screenshot({ path: path.join(shotsDir(), name), fullPage, animations: 'disabled' });
}

async function apiGet(page: Page, url: string, params?: Record<string, string | number>) {
  const res = await page.request.get(url, { params });
  expect(res.ok(), `GET ${url} -> ${res.status()}`).toBeTruthy();
  return await res.json();
}

test.describe('OpenSmith v0.1.1 browser acceptance', () => {
  test('T01 login: page renders, wrong password rejected, admin login, logout, deep-link guard, re-login', async ({ page }) => {
    await page.goto('/login');
    await expect(page.getByTestId('login-form')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible();
    // Screenshot of the real login page (no credentials in the DOM).
    await shot(page, 'login.png');

    // invalid credentials -> inline error, no session
    await page.getByTestId('login-email').fill(ADMIN_EMAIL);
    await page.getByTestId('login-password').fill('wrong-password-qa');
    await page.getByTestId('login-submit').click();
    await expect(page.getByTestId('login-error')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId('login-error')).toContainText('Incorrect email or password');
    expect(new URL(page.url()).pathname).toBe('/login');

    // valid login -> dashboard shell
    await page.getByTestId('login-password').fill(ADMIN_PASSWORD);
    await page.getByTestId('login-submit').click();
    await page.waitForURL((u) => u.pathname === '/', { timeout: 30_000 });
    await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('nav-dashboard')).toBeVisible();

    // logout via the account menu
    await page.getByTestId('user-menu').click();
    await page.getByTestId('user-menu-logout').click();
    await page.waitForURL(/\/login/, { timeout: 20_000 });
    await expect(page.getByTestId('login-form')).toBeVisible();

    // protected deep link redirects to login
    await page.goto('/traces');
    await page.waitForURL(/\/login/, { timeout: 20_000 });
    await expect(page.getByTestId('login-form')).toBeVisible();

    // re-login and land back on the originally requested page
    await page.getByTestId('login-email').fill(ADMIN_EMAIL);
    await page.getByTestId('login-password').fill(ADMIN_PASSWORD);
    await page.getByTestId('login-submit').click();
    await page.waitForURL(/\/traces/, { timeout: 30_000 });
    await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });
  });

  test('T02 dashboard: real metrics, trends, models, latency histogram and recent runs from seeded ingestion', async ({ page }) => {
    await login(page);
    await scopeProject(page);

    await expect(page.getByTestId('trend-panel')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('metric-traces')).toBeVisible();
    await expect(page.getByTestId('recent-run-row').first()).toBeVisible({ timeout: 30_000 });

    // Seed spans 10 days back, so switch the UI to the 30-day window, then compare
    // the rendered metrics with the real API for the same window.
    const resp30 = page.waitForResponse((r) => r.url().includes('/api/v1/dashboard') && r.url().includes('range=30d'));
    await page.getByTestId('range-30d').click();
    expect((await resp30).status()).toBe(200);

    const api = await apiGet(page, '/api/v1/dashboard', { project_id: P, range: '30d' });
    const m = api.metrics;
    expect(m.trace_count).toBe(31);
    expect(m.run_count).toBe(36);
    expect(m.terminal_run_count).toBe(36);
    expect(m.success_rate).toBeCloseTo(35 / 36, 6);
    expect(m.error_rate).toBeCloseTo(1 / 36, 6);
    expect(m.total_tokens).toBe(3805);
    expect(m.input_tokens).toBe(3070);
    expect(m.output_tokens).toBe(735);
    expect(m.estimated_cost_usd).toBeCloseTo(0.007055, 9);
    // 36 runs: 5 have no model/token breakdown (2 root agent runs, tool child,
    // orphan, retriever child) → unpriced; the other 31 are priced.
    expect(m.priced_run_count).toBe(31);
    expect(m.unpriced_run_count).toBe(5);
    expect(m.avg_latency_ms).toBeCloseTo(22910 / 36, 1);
    expect(api.trends.length).toBeGreaterThanOrEqual(1);
    expect(api.models.map((x: any) => x.model).sort()).toEqual(['gpt-4o', 'gpt-4o-mini', 'mock-llm-v1']);
    expect(api.recent_runs.length).toBeGreaterThanOrEqual(5);
    expect(api.data_quality.rates_basis).toBeTruthy();

    // UI shows the real API values (not placeholders / mock data).
    await expect(page.getByTestId('metric-traces')).toContainText('31');
    await expect(page.getByTestId('metric-runs')).toContainText('36');
    await expect(page.getByTestId('metric-success-rate')).toContainText('97.2%');
    await expect(page.getByTestId('metric-error-rate')).toContainText('2.8%');
    await expect(page.getByTestId('metric-tokens')).toContainText('3.8K');
    await expect(page.getByTestId('metric-tokens')).toContainText('3.1K in');
    await expect(page.getByTestId('metric-cost')).toContainText('$0.007055');
    await expect(page.getByTestId('metric-cost')).toContainText('31 priced runs');
    await expect(page.getByTestId('metric-cost')).toContainText('5 unpriced');
    await expect(page.getByTestId('metric-avg-latency')).toContainText('636 ms');
    await expect(page.getByTestId('metric-avg-latency')).toContainText('P95');

    // trends: real buckets, not empty state
    await expect(page.getByTestId('trend-panel')).not.toContainText('No activity in this window');
    // models distribution contains all three seeded models
    const modelsText = await page.getByTestId('models-panel').innerText();
    expect(modelsText).toContain('gpt-4o-mini');
    expect(modelsText).toContain('gpt-4o');
    expect(modelsText).toContain('mock-llm-v1');
    await expect(page.getByTestId('model-row')).toHaveCount(3, { timeout: 15_000 });
    // latency histogram has samples
    await expect(page.getByTestId('latency-panel')).not.toContainText('No latency samples');
    await expect(page.getByRole('img', { name: 'Latency histogram of terminal runs' })).toBeVisible();
    // recent runs show real seeded run names
    const recentText = await page.getByTestId('recent-runs-panel').innerText();
    expect(recentText).toContain('qa.research.agent');
    expect(recentText).toContain('qa.research.llm');
    expect(recentText).toContain('qa.support.triage');
    // data quality notes surfaced
    await expect(page.getByTestId('data-quality')).toBeVisible();

    await page.evaluate(() => window.scrollTo(0, 0));
    // Full-page capture so the Activity, Models, Latency distribution and Recent runs
    // panels (below the 960px fold) are visible in the README screenshot.
    await shot(page, 'dashboard.png', true);
  });

  test('T03 trace explorer: real list + pagination + search + status/run_type/model/thread/time filters', async ({ page }) => {
    await login(page);
    await scopeProject(page);
    await openTraces(page);

    // page 1 of 31 traces at 25/page
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 30_000 });
    await expect(page.getByTestId('trace-total')).toHaveText('31 traces');
    await expect(page.getByTestId('traces-pagination')).toBeVisible();
    await expect(page.getByTestId('pagination-summary')).toContainText('Showing 1–25 of 31 traces');
    // real seeded trace name visible on page 1
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.research.agent' }).first()).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot(page, 'trace-explorer.png');

    // pagination next / prev
    await page.getByTestId('pagination-next').click();
    await expect(page.getByTestId('pagination-summary')).toContainText('Showing 26–31 of 31 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(6);
    expect(new URL(page.url()).search).toContain('page=2');
    // page 2 holds the older (3d / 10d) bulk traces
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.bulk.job.' }).first()).toBeVisible();
    await page.getByTestId('pagination-prev').click();
    await expect(page.getByTestId('pagination-summary')).toContainText('Showing 1–25 of 31 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25);

    // search by a run name that exists only in the success trace
    await searchTraces(page, 'qa.research.llm.synthesize', 1);
    await expect(page.getByTestId('trace-total')).toHaveText('1 trace');
    await expect(page.getByTestId('trace-row')).toContainText('qa.research.agent');
    await expect(page.getByTestId('trace-row')).toContainText('succeeded');
    expect(new URL(page.url()).search).toContain('search=qa.research.llm.synthesize');
    await page.getByTestId('trace-search').fill('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // status filter -> only the failed trace
    await page.getByTestId('filter-status').selectOption('failed');
    await expect(page.getByTestId('trace-row')).toHaveCount(1, { timeout: 15_000 });
    await expect(page.getByTestId('trace-total')).toHaveText('1 trace');
    await expect(page.getByTestId('trace-row')).toContainText('qa.research.agent.retry');
    await expect(page.getByTestId('trace-row')).toContainText('failed');
    await page.getByTestId('filter-status').selectOption('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // run_type filter -> tool appears in the success trace and the orphan trace
    await page.getByTestId('filter-run-type').selectOption('tool');
    await expect(page.getByTestId('trace-total')).toHaveText('2 traces', { timeout: 15_000 });
    const toolRows = await page.getByTestId('trace-row').allInnerTexts();
    expect(toolRows.some((t) => t.includes('qa.research.agent'))).toBeTruthy();
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.research.agent' })).toHaveCount(1);
    await page.getByTestId('filter-run-type').selectOption('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // model filter (exact) -> gpt-4o in success trace + other thread trace
    await page.getByTestId('filter-model').fill('gpt-4o');
    await expect(page.getByTestId('trace-total')).toHaveText('2 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.research.agent' })).toHaveCount(1);
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.support.triage' })).toHaveCount(1);
    await page.getByTestId('filter-model').fill('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // thread filter -> exactly the two traces in the seeded conversation
    await page.getByTestId('filter-thread').fill(fixture.thread_id);
    await expect(page.getByTestId('trace-total')).toHaveText('2 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row').filter({ hasText: 'qa.research.agent.retry' })).toHaveCount(1);
    await page.getByTestId('filter-thread').fill('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // time-range filter: last hour = 24 (4 targeted + 20 fresh bulk), last 7 days = 29, any = 31
    await page.getByTestId('filter-range').selectOption('1h');
    await expect(page.getByTestId('trace-total')).toHaveText('24 traces', { timeout: 15_000 });
    await expect(page.getByTestId('pagination-summary')).toContainText('Showing 1–24 of 24 traces');
    await page.getByTestId('filter-range').selectOption('7d');
    await expect(page.getByTestId('trace-total')).toHaveText('29 traces', { timeout: 15_000 });
    await page.getByTestId('filter-range').selectOption('any');
    await expect(page.getByTestId('trace-total')).toHaveText('31 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // reset button clears filters and restores full list
    await page.getByTestId('filter-status').selectOption('failed');
    await expect(page.getByTestId('trace-total')).toHaveText('1 trace', { timeout: 15_000 });
    await page.getByTestId('trace-reset').click();
    await expect(page.getByTestId('trace-total')).toHaveText('31 traces', { timeout: 15_000 });
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });

    // search "no match" empty state is real, not fabricated rows
    await searchTraces(page, 'zzz-no-such-trace-qa', 0);
    await expect(page.getByTestId('traces-empty-filtered')).toBeVisible();
    await page.getByTestId('trace-search').fill('');
    await expect(page.getByTestId('trace-row')).toHaveCount(25, { timeout: 15_000 });
  });

  test('T04 trace detail: run tree, inspector inputs/outputs/events/metadata/usage/cost, feedback submit + persistence, failure error, orphan marker', async ({ page }) => {
    await login(page);
    await scopeProject(page);
    await openTraces(page);

    // ---- success trace, nested tree
    await searchTraces(page, 'qa.research.llm.synthesize', 1);
    await page.getByTestId('trace-row').getByTestId('trace-link').click();
    await page.waitForURL(new RegExp(`/traces/${F.success.trace_id}`), { timeout: 20_000 });
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('trace-name')).toHaveText('qa.research.agent');
    await expect(page.getByTestId('trace-id')).toContainText(F.success.trace_id);
    await expect(page.getByTestId('trace-status')).toContainText('succeeded');
    await expect(page.getByTestId('run-tree-node')).toHaveCount(4, { timeout: 30_000 });

    // nested hierarchy: root agent with 3 children (one llm, one tool, one llm)
    const treeText = await page.getByTestId('run-tree').innerText();
    for (const n of ['qa.research.agent', 'qa.research.llm.plan', 'qa.research.tool.search', 'qa.research.llm.synthesize']) {
      expect(treeText, `run tree missing ${n}`).toContain(n);
    }
    // children are indented relative to the root (tree depth)
    const indents = await page.getByTestId('run-tree-node').evaluateAll((nodes) =>
      nodes.map((n) => {
        const el = n.querySelector('button') ?? n;
        return Math.round(el.getBoundingClientRect().left);
      }),
    );
    expect(Math.min(...indents)).toBeLessThan(Math.max(...indents));
    await expect(page.getByTestId('trace-thread-link')).toBeVisible();

    // select the planning LLM run -> inspector
    await page.getByTestId('run-tree-node').filter({ hasText: 'qa.research.llm.plan' }).click();
    await expect(page.getByTestId('run-inspector-title')).toHaveText('qa.research.llm.plan');
    await expect(page.getByTestId('run-inspector-status')).toContainText('succeeded');
    const overview = page.getByTestId('run-tab-panel-overview');
    await expect(overview).toContainText('gpt-4o-mini');
    await expect(overview).toContainText('openai');
    await expect(overview).toContainText('1,500');
    await expect(page.getByTestId('cost-value')).toContainText('$0.000345');
    await expect(page.getByTestId('cost-panel')).toContainText('Estimated');
    await expect(page.getByTestId('cost-panel')).toContainText('opensmith-reference-2025-05-v1');

    // screenshot with nested run tree + selected LLM run inspector (cost/tokens visible)
    await shot(page, 'trace-detail.png');

    // inputs tab
    await page.getByTestId('run-tab-inputs').click();
    await expect(page.getByTestId('run-tab-panel-inputs')).toContainText('Plan how to answer the Q3 revenue question');
    // outputs tab
    await page.getByTestId('run-tab-outputs').click();
    await expect(page.getByTestId('run-tab-panel-outputs')).toContainText('Search finance docs, then summarize with a citation.');
    // events tab
    await page.getByTestId('run-tab-events').click();
    await expect(page.getByTestId('run-tab-panel-events')).toContainText('llm.response');
    await expect(page.getByTestId('run-event')).toHaveCount(1);
    await expect(page.getByTestId('run-event-name')).toContainText('llm.response');
    // metadata tab
    await page.getByTestId('run-tab-metadata').click();
    await expect(page.getByTestId('run-tab-panel-metadata')).toContainText('purpose');
    await expect(page.getByTestId('run-tab-panel-metadata')).toContainText('planning');
    // usage tab
    await page.getByTestId('run-tab-usage').click();
    await expect(page.getByTestId('run-tab-panel-usage')).toContainText('1,500');
    await expect(page.getByTestId('usage-input')).toContainText('1,200');
    await expect(page.getByTestId('usage-output')).toContainText('300');
    await expect(page.getByTestId('usage-cached')).toContainText('200');
    await expect(page.getByTestId('usage-total')).toContainText('1,500');

    // feedback: seeded programmatic row visible; submit a web-user thumbs-up + comment
    await page.getByTestId('run-tab-feedback').click();
    await expect(page.getByTestId('feedback-panel')).toBeVisible();
    await expect(page.getByTestId('feedback-item')).toHaveCount(1, { timeout: 15_000 });
    await expect(page.getByTestId('feedback-item')).toContainText('Seeded programmatic feedback: grounded answer with a citation.');
    await page.getByTestId('feedback-thumb-up').click();
    await expect(page.getByTestId('feedback-score-input')).toHaveValue('1');
    await page.getByTestId('feedback-comment-input').fill('UI acceptance: accurate answer with a clear citation.');
    await page.getByTestId('feedback-submit').click();
    await expect(page.getByTestId('feedback-item')).toHaveCount(2, { timeout: 15_000 });
    await expect(page.getByTestId('feedback-item').filter({ hasText: 'UI acceptance: accurate answer with a clear citation.' })).toBeVisible();
    await expect(page.getByTestId('feedback-item').filter({ hasText: 'UI acceptance' })).toContainText('+1');

    // reload -> feedback persisted (server-side), not just local state
    await page.reload();
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('run-tree-node')).toHaveCount(4, { timeout: 30_000 });
    await page.getByTestId('run-tree-node').filter({ hasText: 'qa.research.llm.plan' }).click();
    await page.getByTestId('run-tab-feedback').click();
    await expect(page.getByTestId('feedback-item')).toHaveCount(2, { timeout: 15_000 });
    await expect(page.getByTestId('feedback-item').filter({ hasText: 'UI acceptance: accurate answer with a clear citation.' })).toBeVisible();

    // persistence independently confirmed via API: feedback row has source=user + comment
    const runDetail = await apiGet(page, `/api/v1/runs/${F.success.run_ids.llm1}`, { project_id: P });
    const fb = (runDetail.feedback || []).find((f: any) => (f.comment || '').includes('UI acceptance'));
    expect(fb, 'submitted feedback not returned by GET /runs/{id}').toBeTruthy();
    expect(fb.score).toBe(1);
    expect(fb.key).toBe('quality');
    expect(fb.source).toBe('user');
    expect(fb.run_id).toBe(F.success.run_ids.llm1);
    fs.writeFileSync(path.join(evidenceDir(), 'feedback-created-via-ui.json'), JSON.stringify(fb, null, 2));

    // redaction visible on the real root run (inputs + metadata)
    await page.getByTestId('run-tree-node').filter({ hasText: 'qa.research.agent' }).first().click();
    await page.getByTestId('run-tab-inputs').click();
    // v0.1.1 redaction (docs/API.md §8) now redacts PII field names too: `email`
    // and `password` both become "[REDACTED]". The non-sensitive question text
    // stays readable. (v0.1.0 only redacted secret-like keys.)
    await expect(page.getByTestId('run-tab-panel-inputs')).toContainText('What was Q3 revenue?');
    await expect(page.getByTestId('run-tab-panel-inputs')).toContainText('[REDACTED]');
    await expect(page.getByTestId('run-tab-panel-inputs')).not.toContainText('buyer@example.test');
    await expect(page.getByTestId('run-tab-panel-inputs')).not.toContainText('ui-secret-password-123');
    await page.getByTestId('run-tab-metadata').click();
    await expect(page.getByTestId('run-tab-panel-metadata')).toContainText('[REDACTED]');
    await expect(page.getByTestId('run-tab-panel-metadata')).not.toContainText('sk-ui-metadata-secret');
    await page.getByTestId('run-tab-events').click();
    await expect(page.getByTestId('run-tab-panel-events')).toContainText('plan.created');
    await expect(page.getByTestId('run-tab-panel-events')).toContainText('tool.selected');

    // ---- failure trace: error callout, error tab, events, child usage
    await page.goto('/traces');
    await expect(page.getByTestId('trace-results')).toBeVisible({ timeout: 20_000 });
    await searchTraces(page, 'qa.research.agent.retry', 1);
    await page.getByTestId('trace-row').getByTestId('trace-link').click();
    await page.waitForURL(new RegExp(`/traces/${F.failure.trace_id}`), { timeout: 20_000 });
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('trace-status')).toContainText('failed');
    await expect(page.getByTestId('run-tree-node')).toHaveCount(2, { timeout: 30_000 });
    await expect(page.getByTestId('overview-error-callout')).toContainText('Upstream model 503');
    await expect(page.getByTestId('overview-error-callout')).toContainText('upstream_503');
    await page.getByTestId('run-tab-error').click();
    await expect(page.getByTestId('run-error-message')).toContainText('Upstream model 503: service overloaded after 2 retries');
    await expect(page.getByTestId('run-tab-panel-error')).toContainText('UpstreamError');
    await page.getByTestId('run-tab-events').click();
    await expect(page.getByTestId('run-tab-panel-events')).toContainText('retry.scheduled');
    // child run is succeeded and has its own usage
    await page.getByTestId('run-tree-node').filter({ hasText: 'qa.research.llm.retry' }).click();
    await expect(page.getByTestId('run-inspector-title')).toHaveText('qa.research.llm.retry');
    await expect(page.getByTestId('run-inspector-status')).toContainText('succeeded');
    await page.getByTestId('run-tab-usage').click();
    await expect(page.getByTestId('usage-input')).toContainText('300');

    // ---- orphan trace: run whose parent is missing has a visible marker + notice
    await page.goto('/traces');
    await expect(page.getByTestId('trace-results')).toBeVisible({ timeout: 20_000 });
    await searchTraces(page, 'qa.orphan.child', 1);
    await page.getByTestId('trace-row').getByTestId('trace-link').click();
    await page.waitForURL(new RegExp(`/traces/${F.orphan.trace_id}`), { timeout: 20_000 });
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('run-tree-node')).toHaveCount(1, { timeout: 30_000 });
    await expect(page.getByTestId('orphan-notice')).toBeVisible();
    await expect(page.getByTestId('orphan-marker')).toBeVisible();
    await expect(page.getByTestId('run-tree')).toContainText('qa.orphan.child');
    await expect(page.getByTestId('run-inspector')).toContainText(F.orphan.missing_parent);
  });

  test('T05 threads: thread list, search, detail timeline, runs, feedback and view-in-explorer', async ({ page }) => {
    await login(page);
    await scopeProject(page);

    await page.getByTestId('nav-threads').click();
    await page.waitForURL(/\/threads/);
    await expect(page.getByTestId('threads-loading')).toHaveCount(0, { timeout: 30_000 });
    await page.getByTestId('thread-search').fill(fixture.thread_id);
    await expect(page.getByTestId('thread-card')).toHaveCount(1, { timeout: 15_000 });
    await expect(page.getByTestId('threads-total')).toContainText('1 thread');
    const card = page.getByTestId('thread-card');
    await expect(card).toContainText('2 traces');
    await expect(card).toContainText('6 runs');
    await card.getByRole('link').first().click();
    await page.waitForURL(/\/threads\//, { timeout: 20_000 });
    await expect(page.getByTestId('thread-detail')).toBeVisible({ timeout: 30_000 });

    // thread title/id, 2 traces in timeline, 6 run links, feedback for both runs
    await expect(page.getByTestId('thread-trace-item')).toHaveCount(2, { timeout: 30_000 });
    await expect(page.getByTestId('thread-id')).toContainText(fixture.thread_id);
    await expect(page.getByTestId('thread-trace-item').filter({ hasText: 'qa.research.agent' }).first()).toBeVisible();
    await expect(page.getByTestId('thread-trace-item').filter({ hasText: 'qa.research.agent.retry' }).first()).toBeVisible();
    await expect(page.getByTestId('thread-run-link')).toHaveCount(6, { timeout: 15_000 });
    await expect(page.getByTestId('thread-trace-item')).toHaveCount(2);
    // timeline is oldest first: success trace before the retry
    const traceOrder = await page.getByTestId('thread-trace-item').evaluateAll((els) => els.map((e) => e.getAttribute('data-trace-id')));
    expect(traceOrder).toEqual([F.success.trace_id, F.failure.trace_id]);
    // feedback for both runs visible on the thread
    // 2 seeded rows + the web-user feedback submitted in T04 (same thread).
    await expect(page.getByTestId('thread-feedback-item').first()).toBeVisible({ timeout: 15_000 });
    expect(await page.getByTestId('thread-feedback-item').count()).toBeGreaterThanOrEqual(2);
    const fbText = await page.getByTestId('thread-feedback-panel').innerText();
    expect(fbText).toContain('Seeded programmatic feedback: grounded answer with a citation.');
    expect(fbText).toContain('Seeded programmatic feedback: retry needed after upstream 503.');
    await expect(page.getByTestId('thread-cost')).toBeVisible();
    await expect(page.getByTestId('thread-meta')).toBeVisible();

    await page.evaluate(() => window.scrollTo(0, 0));
    await shot(page, 'thread-detail.png');

    // run link opens the trace detail focused on that run
    await page.goto(`/threads/${encodeURIComponent(fixture.thread_id)}?project=${encodeURIComponent(P)}`);
    await expect(page.getByTestId('thread-detail')).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('thread-run-link').filter({ hasText: 'qa.research.llm.plan' }).click();
    await page.waitForURL(new RegExp(`/traces/${F.success.trace_id}`), { timeout: 20_000 });
    await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });

    // "View in explorer" -> filtered trace list (2 traces)
    await page.goto(`/threads/${encodeURIComponent(fixture.thread_id)}?project=${encodeURIComponent(P)}`);
    await expect(page.getByTestId('thread-detail')).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('thread-view-in-explorer').click();
    await page.waitForURL(/\/traces\?.*thread=/);
    await expect(page.getByTestId('trace-row')).toHaveCount(2, { timeout: 20_000 });
    await expect(page.getByTestId('trace-total')).toHaveText('2 traces');
  });

  test('T06 API keys: list (prefix only), create one-time reveal, rotate -> new key, revoke; no full key in list DOM', async ({ page }) => {
    const KP = fixture.keys_project;
    await login(page);
    await page.getByTestId('nav-api-keys').click();
    await page.waitForURL(/\/api-keys/);
    await expect(page.getByTestId('keys-panel')).toBeVisible({ timeout: 30_000 });
    await page.getByTestId('keys-project-select').selectOption(KP.id);
    // Wait for the list to actually switch to the seeded QA Keys project (fresh
    // seed => exactly one active seed key whose mask shows its prefix). Reading
    // the row count right after first() was racy in WebKit: the previous
    // project's rows could disappear between first() and count(), giving
    // beforeRows=0 and a spurious "expected 1, received 2" after creation.
    await expect(page.getByTestId('keys-project-select')).toHaveValue(KP.id);
    const seedKeyRow = page.getByTestId('api-key-row').filter({ hasText: KP.prefix.slice(0, 12) });
    await expect(seedKeyRow).toHaveCount(1, { timeout: 20_000 });
    await expect(seedKeyRow).toContainText('active');
    const beforeRows = await page.getByTestId('api-key-row').count();
    // Unique name per run so the suite can be re-run after re-seeding without colliding
    // with revoked keys left behind by a previous run.
    const KEY_NAME = `QA UI browser key ${STAMP}-${Date.now().toString(36)}`;

    // --- create: one-time reveal
    await page.getByTestId('new-api-key-button').click();
    await expect(page.getByTestId('create-key-dialog')).toBeVisible();
    await page.getByTestId('api-key-name-input').fill(KEY_NAME);
    await expect(page.getByTestId('scope-checkbox-ingest')).toBeChecked();
    await page.getByTestId('create-key-submit').click();
    await expect(page.getByTestId('reveal-key-dialog')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('reveal-warning')).toContainText('You will not see this key again');
    const key1 = (await page.getByTestId('revealed-key').innerText()).trim();
    expect(key1.startsWith('osm_live_'), `revealed key format: ${key1.slice(0, 12)}…`).toBeTruthy();
    expect(key1.length).toBeGreaterThan(24);
    fs.writeFileSync(path.join(evidenceDir(), 'api-key-reveal-evidence.json'), JSON.stringify({
      note: 'Full key captured only in ignored artifacts for verification; never screenshotted.',
      prefix: key1.slice(0, 20), length: key1.length, revealTitle: await page.getByTestId('reveal-title').innerText(),
      createdAt: new Date().toISOString(),
    }, null, 2));
    await page.getByTestId('reveal-done').click();
    await expect(page.getByTestId('reveal-key-dialog')).toHaveCount(0);

    // list shows the key row with prefix/last4, never the full key
    await expect(page.getByTestId('api-key-row')).toHaveCount(beforeRows + 1, { timeout: 15_000 });
    const row1 = page.getByTestId('api-key-row').filter({ hasText: KEY_NAME });
    await expect(row1).toHaveCount(1);
    await expect(row1).toContainText(key1.slice(0, 12));
    await expect(row1).toContainText('active');
    await expect(row1.getByTestId('api-key-masked')).not.toContainText(key1);
    expect(await page.locator('body').innerText()).not.toContain(key1);
    // the key actually authenticates against the real API
    const r1 = await page.request.post('/api/v1/runs', {
      headers: { Authorization: `Bearer ${key1}` },
      data: { name: 'qa.ui.key.create', run_type: 'custom', status: 'succeeded', start_time: new Date().toISOString(), end_time: new Date().toISOString() },
    });
    expect(r1.status(), `new key ingestion -> ${r1.status()}`).toBe(202);

    // --- rotate: old key revoked, new key revealed once
    await row1.getByTestId('api-key-rotate').click();
    await expect(page.getByTestId('confirm-dialog')).toBeVisible();
    await page.getByTestId('rotate-key-confirm').click();
    await expect(page.getByTestId('reveal-key-dialog')).toBeVisible({ timeout: 20_000 });
    const key2 = (await page.getByTestId('revealed-key').innerText()).trim();
    expect(key2.startsWith('osm_live_')).toBeTruthy();
    expect(key2).not.toBe(key1);
    expect(key2.slice(0, 12)).not.toBe(key1.slice(0, 12));
    await page.getByTestId('reveal-done').click();
    await expect(page.getByTestId('reveal-key-dialog')).toHaveCount(0);
    await expect(page.getByTestId('api-key-row')).toHaveCount(beforeRows + 2, { timeout: 15_000 });
    // old key is now rejected, new key is accepted
    const oldRes = await page.request.post('/api/v1/runs', {
      headers: { Authorization: `Bearer ${key1}` },
      data: { name: 'qa.ui.key.old', run_type: 'custom', status: 'succeeded' },
    });
    expect(oldRes.status()).toBe(401);
    const newRes = await page.request.post('/api/v1/runs', {
      headers: { Authorization: `Bearer ${key2}` },
      data: { name: 'qa.ui.key.rotated', run_type: 'custom', status: 'succeeded', start_time: new Date().toISOString(), end_time: new Date().toISOString() },
    });
    expect(newRes.status()).toBe(202);
    // DOM never contains either full key
    const bodyAfterRotate = await page.locator('body').innerText();
    expect(bodyAfterRotate).not.toContain(key1);
    expect(bodyAfterRotate).not.toContain(key2);
    // API metadata: old row revoked, a new active row exists with the new prefix
    const keysAfterRotate = await apiGet(page, `/api/v1/projects/${KP.id}/api-keys`);
    const items = keysAfterRotate.items ?? keysAfterRotate;
    const newRow = items.find((k: any) => k.status === 'active' && key2.startsWith(k.prefix));
    expect(newRow, 'new active key row not found by prefix').toBeTruthy();
    expect(newRow.rotated_from_id, 'new key should reference the rotated old key').toBeTruthy();
    const rotatedOld = items.find((k: any) => k.id === newRow.rotated_from_id);
    expect(rotatedOld, 'old key referenced by rotated_from_id not found').toBeTruthy();
    expect(rotatedOld.status).toBe('revoked');
    expect(rotatedOld.prefix).toBe(key1.slice(0, rotatedOld.prefix.length));
    expect(rotatedOld.name).toBe(KEY_NAME);

    // --- revoke the new key
    const newKeyRow = page.getByTestId('api-key-row').filter({ hasText: key2.slice(0, 12) });
    await expect(newKeyRow).toHaveCount(1);
    await newKeyRow.getByTestId('api-key-revoke').click();
    await expect(page.getByTestId('confirm-dialog')).toBeVisible();
    await page.getByTestId('revoke-key-confirm').click();
    await expect(newKeyRow).toContainText('revoked', { timeout: 15_000 });
    const revokedRes = await page.request.post('/api/v1/runs', {
      headers: { Authorization: `Bearer ${key2}` },
      data: { name: 'qa.ui.key.revoked', run_type: 'custom', status: 'succeeded' },
    });
    expect(revokedRes.status()).toBe(401);
    // seed key remains active; the two browser keys are revoked
    const finalKeys = await apiGet(page, `/api/v1/projects/${KP.id}/api-keys`);
    const fitems = finalKeys.items ?? finalKeys;
    const active = fitems.filter((k: any) => k.status === 'active');
    expect(active.length).toBe(1);
    expect(active[0].id).toBe(KP.key_id);
    expect(fitems.filter((k: any) => k.status === 'revoked').length).toBe(fitems.length - 1);
    expect(fitems.length).toBeGreaterThanOrEqual(beforeRows + 2);
    // API list never exposes full keys or hashes
    const rawKeys = JSON.stringify(finalKeys);
    expect(rawKeys).not.toContain(key1);
    expect(rawKeys).not.toContain(key2);
    expect(rawKeys.toLowerCase()).not.toContain('key_hash');

    // list screenshot: prefixes + statuses only
    await page.evaluate(() => window.scrollTo(0, 0));
    await expect(page.getByTestId('api-key-row')).toHaveCount(beforeRows + 2, { timeout: 15_000 });
    // Let success toasts auto-dismiss (4.5s) so they don't cover the key list in the README screenshot.
    await page.waitForTimeout(5200);
    await shot(page, 'api-keys.png');
    const finalBody = await page.locator('body').innerText();
    expect(finalBody).not.toContain(key1);
    expect(finalBody).not.toContain(key2);
  });

  test('T07 projects: create, edit, archive in the UI; archived state persisted via API', async ({ page }) => {
    const NEW_PROJECT_NAME = `QA UI Created ${STAMP}-${Date.now().toString(36)}`;
    await login(page);
    await page.getByTestId('nav-projects').click();
    await page.waitForURL(/\/projects/);
    await expect(page.getByTestId('project-card').first()).toBeVisible({ timeout: 30_000 });

    // create
    await page.getByTestId('new-project-button').click();
    await expect(page.getByTestId('project-form-dialog')).toBeVisible();
    await page.getByTestId('project-name-input').fill(NEW_PROJECT_NAME);
    await page.getByTestId('project-description-input').fill('Created in browser acceptance by independent QA.');
    await page.getByTestId('project-form-submit').click();
    await expect(page.getByTestId('project-form-dialog')).toHaveCount(0, { timeout: 20_000 });
    const card = page.getByTestId('project-card').filter({ hasText: NEW_PROJECT_NAME });
    await expect(card).toHaveCount(1, { timeout: 20_000 });
    await expect(card).toContainText('Created in browser acceptance by independent QA.');
    const projects = await apiGet(page, '/api/v1/projects');
    const created = (projects.items ?? projects).find((p: any) => p.name === NEW_PROJECT_NAME);
    expect(created, 'created project not returned by API').toBeTruthy();
    expect(created.status).toBe('active');

    // edit description + retention
    await card.getByTestId('project-edit-button').click();
    await expect(page.getByTestId('project-form-dialog')).toBeVisible();
    await page.getByTestId('project-description-input').fill('Edited in browser acceptance.');
    await page.getByTestId('project-retention-input').fill('30');
    await page.getByTestId('project-form-submit').click();
    await expect(page.getByTestId('project-form-dialog')).toHaveCount(0, { timeout: 20_000 });
    await expect(card).toContainText('Edited in browser acceptance.', { timeout: 15_000 });
    const afterEdit = await apiGet(page, `/api/v1/projects/${created.id}`);
    expect((afterEdit.project ?? afterEdit).description).toBe('Edited in browser acceptance.');
    expect((afterEdit.project ?? afterEdit).retention_days).toBe(30);

    // archive (with confirmation dialog)
    await card.getByTestId('project-status-button').click();
    await expect(page.getByTestId('confirm-dialog')).toBeVisible();
    await expect(page.getByTestId('confirm-dialog')).toContainText('Archive');
    await page.getByTestId('project-status-confirm').click();
    await expect(page.getByTestId('confirm-dialog')).toHaveCount(0, { timeout: 20_000 });
    await expect(card).toContainText(/archived/i, { timeout: 15_000 });
    const afterArchive = await apiGet(page, `/api/v1/projects/${created.id}`);
    expect((afterArchive.project ?? afterArchive).status).toBe('archived');
    // archived project is visibly marked and can be reactivated from the same card
    await expect(card.getByTestId('project-status-button')).toContainText('Reactivate');
    fs.writeFileSync(path.join(evidenceDir(), 'project-ui-created-archived.json'), JSON.stringify({ created, afterEdit, afterArchive }, null, 2));
  });

  test('T08 settings (admin): profile, organization rename, theme toggle, platform info, export NDJSON, delete dedicated project data', async ({ page }) => {
    await login(page);
    await page.getByTestId('nav-settings').click();
    await page.waitForURL(/\/settings/);
    await expect(page.getByTestId('settings-profile')).toBeVisible({ timeout: 30_000 });

    // ---- profile name edit persists (and restore afterwards)
    const originalName = await page.getByTestId('profile-name-input').inputValue();
    await page.getByTestId('profile-name-input').fill('QA Admin Renamed');
    const profileResp = page.waitForResponse((r) => /\/api\/v1\/auth\/me$/.test(new URL(r.url()).pathname) && r.request().method() === 'PATCH');
    await page.getByTestId('profile-save').click();
    expect((await profileResp).status()).toBe(200);
    await expect(page.getByTestId('profile-name-input')).toHaveValue('QA Admin Renamed', { timeout: 15_000 });
    await page.reload();
    await expect(page.getByTestId('settings-profile')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('profile-name-input')).toHaveValue('QA Admin Renamed', { timeout: 15_000 });
    let me = await apiGet(page, '/api/v1/auth/me');
    expect((me.user ?? me).name).toBe('QA Admin Renamed');
    await page.getByTestId('profile-name-input').fill(originalName);
    const profileResp2 = page.waitForResponse((r) => /\/api\/v1\/auth\/me$/.test(new URL(r.url()).pathname) && r.request().method() === 'PATCH');
    await page.getByTestId('profile-save').click();
    expect((await profileResp2).status()).toBe(200);
    await expect(page.getByTestId('profile-name-input')).toHaveValue(originalName, { timeout: 15_000 });

    // ---- organization rename (persist + restore; org id from /auth/me)
    await page.getByTestId('settings-nav-organization').click();
    await expect(page.getByTestId('settings-organization')).toBeVisible();
    const originalOrg = await page.getByTestId('org-name-input').inputValue();
    const renamedOrg = `QA Org ${STAMP}`;
    await page.getByTestId('org-name-input').fill(renamedOrg);
    const orgResp = page.waitForResponse((r) => /\/api\/v1\/organizations\//.test(new URL(r.url()).pathname) && r.request().method() === 'PATCH');
    await page.getByTestId('org-save').click();
    expect((await orgResp).status()).toBe(200);
    await expect(page.getByTestId('org-name-input')).toHaveValue(renamedOrg, { timeout: 15_000 });
    await page.reload();
    await page.getByTestId('settings-nav-organization').click();
    await expect(page.getByTestId('org-name-input')).toHaveValue(renamedOrg, { timeout: 15_000 });
    me = await apiGet(page, '/api/v1/auth/me');
    expect(JSON.stringify(me)).toContain(renamedOrg);
    // member roster shows the seeded admin + member
    await expect(page.getByTestId('org-members-table')).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId('org-members-table')).toContainText(fixture.member.email);
    await expect(page.getByTestId('org-members-table')).toContainText(ADMIN_EMAIL);
    // restore original org name
    await page.getByTestId('org-name-input').fill(originalOrg);
    const orgResp2 = page.waitForResponse((r) => /\/api\/v1\/organizations\//.test(new URL(r.url()).pathname) && r.request().method() === 'PATCH');
    await page.getByTestId('org-save').click();
    expect((await orgResp2).status()).toBe(200);
    await expect(page.getByTestId('org-name-input')).toHaveValue(originalOrg, { timeout: 15_000 });

    // ---- theme: light then back to dark (dark is the default)
    await page.getByTestId('settings-nav-appearance').click();
    await expect(page.getByTestId('settings-appearance')).toBeVisible();
    await page.getByTestId('theme-card-light').click();
    await expect(page.locator('html')).toHaveClass(/light/, { timeout: 10_000 });
    await shot(page, 'settings-light-theme.png');
    await page.getByTestId('theme-card-dark').click();
    await expect(page.locator('html')).toHaveClass(/dark/, { timeout: 10_000 });
    await expect(page.getByTestId('theme-option-dark')).toBeChecked();
    // theme persisted in localStorage across reload
    expect(await page.evaluate(() => window.localStorage.getItem('opensmith.theme'))).toBe('dark');

    // ---- platform: version, data format, OTLP endpoint
    await page.getByTestId('settings-nav-platform').click();
    await expect(page.getByTestId('settings-platform')).toBeVisible();
    await expect(page.getByTestId('platform-version')).toHaveText('0.1.1');
    await expect(page.getByTestId('platform-data-format')).toContainText('1');
    await expect(page.getByTestId('otlp-endpoint')).toContainText('/api/v1/otlp');

    // ---- export NDJSON from the UI (real download)
    await page.getByTestId('settings-nav-danger').click();
    await expect(page.getByTestId('settings-danger')).toBeVisible({ timeout: 15_000 });
    await page.getByTestId('danger-project-select').selectOption(P);
    const dlPromise = page.waitForEvent('download', { timeout: 30_000 });
    await page.getByTestId('export-button').click();
    const dl = await dlPromise;
    const exportPath = path.join(evidenceDir(), 'ui-export.ndjson');
    await dl.saveAs(exportPath);
    await expect(page.getByTestId('export-result')).toBeVisible({ timeout: 15_000 });
    const ndjson = fs.readFileSync(exportPath, 'utf8');
    const lines = ndjson.trim().split(/\r?\n/).filter(Boolean);
    const parsed = lines.map((l) => JSON.parse(l));
    expect(parsed[0].type).toBe('export_meta');
    const types = new Set(parsed.map((r) => r.type));
    expect(types.has('trace')).toBeTruthy();
    expect(types.has('run')).toBeTruthy();
    expect(types.has('feedback')).toBeTruthy();
    // Export records are {type, data}; trace records carry id (and trace_id).
    const exportTraceIds = parsed.filter((r) => r.type === 'trace').map((r: any) => r.data?.trace_id ?? r.data?.id);
    expect(exportTraceIds).toContain(F.success.trace_id);
    expect(exportTraceIds).toContain(F.failure.trace_id);
    // export excludes credentials/redacted secrets
    expect(ndjson).not.toContain('ui-secret-password-123');
    expect(ndjson).not.toContain('sk-ui-metadata-secret');
    expect(ndjson).not.toContain('tool-token-secret');
    expect(ndjson.toLowerCase()).not.toContain('password_hash');
    expect(ndjson.toLowerCase()).not.toContain('key_hash');
    expect(ndjson).not.toContain('osm_live_');
    expect(dl.suggestedFilename()).toMatch(/^opensmith-.*\.ndjson$/);
    expect(ndjson).toContain('[REDACTED]');
    fs.writeFileSync(path.join(evidenceDir(), 'ui-export-summary.json'), JSON.stringify({
      file: 'artifacts/e2e/ui-export.ndjson', bytes: ndjson.length, lines: lines.length,
      types: [...types], firstRecord: parsed[0], suggestedFilename: dl.suggestedFilename(),
    }, null, 2));

    // ---- delete dedicated "QA UI Delete" project data via UI typed confirmation
    const del = fixture.delete_project;
    await page.getByTestId('danger-project-select').selectOption(del.id);
    await expect(page.getByTestId('danger-zone')).toBeVisible({ timeout: 15_000 });
    // Selecting a project re-renders the danger zone and its [projectId] effect
    // clears the confirmation text / previous export state. Wait for that effect
    // to settle (the acceptance-project export result disappears and the zone
    // names the delete project) before typing: otherwise a late effect could
    // wipe the typed slug after it was filled (WebKit-only timing race seen in
    // the first final-matrix run; the same race can bite any slow render).
    await expect(page.getByTestId('export-result')).toHaveCount(0, { timeout: 15_000 });
    await expect(page.getByTestId('danger-zone')).toContainText(del.name);
    const delBtn = page.getByTestId('delete-data-button');
    await expect(delBtn).toBeDisabled();
    // wrong confirmation keeps button disabled
    await page.getByTestId('delete-confirm-input').fill('wrong-slug');
    await expect(delBtn).toBeDisabled();
    await page.getByTestId('delete-confirm-input').fill(del.slug);
    await expect(delBtn).toBeEnabled({ timeout: 10_000 });
    await delBtn.click();
    await expect(page.getByTestId('delete-data-result')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('deleted-traces')).toHaveText('2');
    await expect(page.getByTestId('deleted-runs')).toHaveText(String(del.run_count));
    // independently confirm via API that the dedicated project's data is gone
    const after = await apiGet(page, '/api/v1/traces', { project_id: del.id, page_size: 10 });
    expect(after.total, 'deleted project still has traces').toBe(0);
    const threadList = await apiGet(page, '/api/v1/threads', { project_id: del.id, page_size: 10 });
    expect(threadList.total).toBe(0);
    // non-deleted acceptance project still has all 31 seeded traces (T06's key
    // checks ingest into the dedicated QA Keys project, not this one).
    const kept = await apiGet(page, '/api/v1/traces', { project_id: P, page_size: 1 });
    expect(kept.total).toBe(31);
    expect((await apiGet(page, '/api/v1/traces', { project_id: P, search: F.success.trace_id })).total).toBe(1);
    fs.writeFileSync(path.join(evidenceDir(), 'ui-delete-result.json'), JSON.stringify({ project: del, after, keptTotal: kept.total }, null, 2));
  });

  test('T09 settings (member): read-only org, export allowed, delete disabled; profile, theme and password change for member', async ({ browser }) => {
    const { email, password, new_password } = fixture.member;
      const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
      const page = await context.newPage();
      attachPageDiagnostics(page);
      try {
      await login(page, email, password);
      await page.getByTestId('nav-settings').click();
      await page.waitForURL(/\/settings/);
      await expect(page.getByTestId('settings-profile')).toBeVisible({ timeout: 30_000 });

      // profile name change (member may edit own profile)
      await page.getByTestId('profile-name-input').fill('QA UI Member Renamed');
      const profileResp = page.waitForResponse((r) => /\/api\/v1\/auth\/me$/.test(new URL(r.url()).pathname) && r.request().method() === 'PATCH');
      await page.getByTestId('profile-save').click();
      expect((await profileResp).status()).toBe(200);
      await page.reload();
      await expect(page.getByTestId('profile-name-input')).toHaveValue('QA UI Member Renamed', { timeout: 15_000 });

      // organization section: read-only note, disabled input, no save; members table still visible
      await page.getByTestId('settings-nav-organization').click();
      await expect(page.getByTestId('org-readonly-note')).toBeVisible();
      await expect(page.getByTestId('org-name-input')).toBeDisabled();
      await expect(page.getByTestId('org-save')).toHaveCount(0);

      // appearance: theme toggle works for members too
      await page.getByTestId('settings-nav-appearance').click();
      await page.getByTestId('theme-card-light').click();
      await expect(page.locator('html')).toHaveClass(/light/, { timeout: 10_000 });
      await page.getByTestId('theme-card-dark').click();
      await expect(page.locator('html')).toHaveClass(/dark/, { timeout: 10_000 });

      // danger zone: member may export, delete is disabled + readonly note
      await page.getByTestId('settings-nav-danger').click();
      await expect(page.getByTestId('settings-danger')).toBeVisible({ timeout: 15_000 });
      await page.getByTestId('danger-project-select').selectOption(P);
      await expect(page.getByTestId('danger-readonly-note')).toBeVisible();
      await expect(page.getByTestId('delete-data-button')).toBeDisabled();
      await expect(page.getByTestId('export-button')).toBeEnabled();

      // API keys: create is not available for members
      await page.getByTestId('nav-api-keys').click();
      await page.waitForURL(/\/api-keys/);
      await expect(page.getByTestId('keys-panel').or(page.getByTestId('keys-role-denied'))).toBeVisible({ timeout: 20_000 });
      await page.getByTestId('keys-project-select').selectOption(P);
      await expect(page.getByTestId('new-api-key-button')).toBeDisabled();
      await expect(page.getByTestId('keys-role-denied')).toBeVisible();

      // change password in Security (keeps admin password untouched)
      await page.getByTestId('nav-settings').click();
      await page.waitForURL(/\/settings/);
      await page.getByTestId('settings-nav-security').click();
      await expect(page.getByTestId('change-password-form')).toBeVisible();
      await page.getByTestId('current-password-input').fill(password);
      await page.getByTestId('new-password-input').fill(new_password);
      await page.getByTestId('confirm-password-input').fill(new_password);
      await page.getByTestId('change-password-submit').click();
      await expect(page.getByTestId('password-changed')).toBeVisible({ timeout: 20_000 });
      expect(await page.getByTestId('password-changed').innerText()).toMatch(/password/i);

      // independent verification: old password fails, new password works
      const oldLogin = await page.request.post('/api/v1/auth/login', { data: { email, password } });
      expect(oldLogin.status(), 'old member password should be rejected').toBe(401);
      const newLogin = await page.request.post('/api/v1/auth/login', { data: { email, password: new_password } });
      expect(newLogin.status(), 'new member password should work').toBe(200);

      fs.writeFileSync(path.join(evidenceDir(), 'member-settings.json'), JSON.stringify({
        email, passwordChanged: true, oldPasswordRejected: oldLogin.status(), newPasswordLogin: newLogin.status(),
        profileName: 'QA UI Member Renamed', readOnlyOrg: true, deleteDisabled: true, exportEnabled: true,
      }, null, 2));
    } finally {
      await context.close();
    }
  });
});
