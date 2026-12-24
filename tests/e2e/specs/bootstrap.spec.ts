import { test, expect } from '@playwright/test';
import * as crypto from 'node:crypto';
import * as fs from 'node:fs';
import * as path from 'node:path';

/**
 * OpenSmith v0.1.1 — REAL browser first-run bootstrap on a clean-volume stack.
 *
 * Intended to run exactly once, on a freshly reset stack (bootstrap_required=true):
 *   1. /bootstrap renders the setup wizard
 *   2. submit creates admin + organization (via the real UI -> real API)
 *   3. auto sign-in lands on the empty Dashboard
 *   4. create the "OpenSmith Acceptance" project through the UI
 *   5. create an ingest API key through the UI (one-time reveal captured to
 *      ignored artifacts only; never screenshotted, never printed)
 *   6. verify the UI-created key authenticates a real ingestion call
 *   7. logout -> login again with the generated admin credentials
 *
 * Outputs (ignored artifacts): artifacts/qa/admin-creds.json,
 * artifacts/qa/acceptance-project.json, artifacts/e2e/bootstrap-*.png/json
 */

const ROOT = path.resolve(__dirname, '..', '..', '..');
const QA_DIR = path.join(ROOT, 'artifacts', 'qa');
const E2E_DIR = path.join(ROOT, 'artifacts', 'e2e');
fs.mkdirSync(QA_DIR, { recursive: true });
fs.mkdirSync(E2E_DIR, { recursive: true });

const ADMIN_EMAIL = 'admin@opensmith.local';
const ADMIN_NAME = 'OpenSmith Admin';
const ORG_NAME = 'OpenSmith QA Org';
const PROJECT_NAME = 'OpenSmith Acceptance';
const PROJECT_DESC = 'Independent QA acceptance project created through the OpenSmith UI on a clean-volume stack.';
const KEY_NAME = 'Acceptance ingest key';

function makePassword(): string {
  // 10-200 chars, mixed classes; generated per clean bootstrap.
  return `OsQa-${crypto.randomBytes(18).toString('base64url')}!9`;
}

test('bootstrap: first-run setup through the UI, project + key creation, logout/login', async ({ page }) => {
  const password = makePassword();
  const creds = { email: ADMIN_EMAIL, password, name: ADMIN_NAME, organization_name: ORG_NAME, generated_at: new Date().toISOString() };

  // If the stack was not reset, /bootstrap redirects to /login. Fail fast with a clear message.
  await page.goto('/bootstrap');
  await page.waitForLoadState('domcontentloaded');
  await expect(page.getByTestId('bootstrap-form'), {
    timeout: 30_000,
  }).toBeVisible();

  // Persist credentials BEFORE submitting so a later UI failure can never lock us out.
  fs.writeFileSync(path.join(QA_DIR, 'admin-creds.json'), JSON.stringify(creds, null, 2));

  // The clean stack really reports bootstrap_required=true (public /meta).
  const preMeta = await (await page.request.get('/api/v1/meta')).json();
  expect(preMeta.version).toBe('0.1.1');
  expect(preMeta.bootstrap_required, 'stack must be clean (bootstrap_required=true) for this spec').toBe(true);

  await page.getByTestId('bootstrap-name').fill(ADMIN_NAME);
  await page.getByTestId('bootstrap-org').fill(ORG_NAME);
  await page.getByTestId('bootstrap-email').fill(ADMIN_EMAIL);
  await page.getByTestId('bootstrap-password').fill(password);
  await page.getByTestId('bootstrap-confirm-password').fill(password);
  await page.screenshot({ path: path.join(E2E_DIR, 'bootstrap-form.png') });

  await page.getByTestId('bootstrap-submit').click();

  // Bootstrap auto-signs-in and navigates to the dashboard shell.
  await page.waitForURL((u) => u.pathname === '/', { timeout: 30_000 });
  await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('boot-error')).toHaveCount(0);

  const postMeta = await (await page.request.get('/api/v1/meta')).json();
  expect(postMeta.bootstrap_required).toBe(false);
  const me = await (await page.request.get('/api/v1/auth/me')).json();
  expect(me.user.email).toBe(ADMIN_EMAIL);
  expect(me.user.name).toBe(ADMIN_NAME);
  expect(me.user.is_instance_admin).toBe(true);
  expect(me.memberships).toHaveLength(1);
  expect(me.memberships[0].role).toBe('owner');
  expect(me.memberships[0].organization_name).toBe(ORG_NAME);

  // Session cookie flags on the browser-created session.
  const cookies = await page.context().cookies();
  const sessionCookie = cookies.find((c) => c.name === 'opensmith_session');
  expect(sessionCookie, 'opensmith_session cookie missing after bootstrap').toBeTruthy();
  expect(sessionCookie!.httpOnly).toBe(true);
  expect(sessionCookie!.sameSite).toBe('Lax');

  // Second bootstrap attempt is rejected by the API (bootstrap_completed).
  const second = await page.request.post('/api/v1/auth/bootstrap', {
    data: { email: 'other-admin@qa.local', name: 'Other', password: 'OtherPass!2345', organization_name: 'Other Org' },
  });
  expect(second.status()).toBe(409);
  expect((await second.json()).error.code).toBe('bootstrap_completed');

  // ---- empty dashboard for the brand-new instance (no fabricated data)
  await expect(page.getByTestId('dashboard-empty-hint')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('metric-traces')).toContainText('0');
  await page.screenshot({ path: path.join(E2E_DIR, 'bootstrap-empty-dashboard.png') });

  // ---- create the acceptance project through the UI (Projects page)
  await page.getByTestId('nav-projects').click();
  await page.waitForURL(/\/projects/);
  await expect(page.getByTestId('new-project-button')).toBeVisible({ timeout: 20_000 });
  await page.getByTestId('new-project-button').click();
  await expect(page.getByTestId('project-form-dialog')).toBeVisible();
  await page.getByTestId('project-name-input').fill(PROJECT_NAME);
  await page.getByTestId('project-description-input').fill(PROJECT_DESC);
  await page.getByTestId('project-form-submit').click();
  await expect(page.getByTestId('project-form-dialog')).toHaveCount(0, { timeout: 20_000 });
  const card = page.getByTestId('project-card').filter({ hasText: PROJECT_NAME });
  await expect(card).toHaveCount(1, { timeout: 20_000 });
  await expect(card).toContainText(PROJECT_DESC);

  const projectsResp = await (await page.request.get('/api/v1/projects')).json();
  const project = (projectsResp.items ?? projectsResp).find((p: any) => p.name === PROJECT_NAME);
  expect(project, 'UI-created project not returned by GET /projects').toBeTruthy();
  expect(project.status).toBe('active');
  expect(project.retention_days).toBeNull();

  // ---- create an ingest key through the UI; capture the one-time reveal privately
  await card.getByTestId('project-keys-link').click();
  await page.waitForURL(/\/api-keys/);
  await expect(page.getByTestId('keys-panel')).toBeVisible({ timeout: 20_000 });
  // project selector should be scoped to the project from ?project=...
  await expect(page.getByTestId('keys-project-select')).toHaveValue(project.id, { timeout: 15_000 });
  await expect(page.getByTestId('api-key-row')).toHaveCount(0);
  await page.getByTestId('new-api-key-button').click();
  await expect(page.getByTestId('create-key-dialog')).toBeVisible();
  await page.getByTestId('api-key-name-input').fill(KEY_NAME);
  await expect(page.getByTestId('scope-checkbox-ingest')).toBeChecked();
  await page.getByTestId('create-key-submit').click();
  await expect(page.getByTestId('reveal-key-dialog')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId('reveal-warning')).toContainText('You will not see this key again');
  const fullKey = (await page.getByTestId('revealed-key').innerText()).trim();
  expect(fullKey.startsWith('osm_live_')).toBeTruthy();
  expect(fullKey.length).toBeGreaterThan(30);
  // Do NOT screenshot the reveal dialog. Never print the raw key.
  await page.getByTestId('reveal-done').click();
  await expect(page.getByTestId('reveal-key-dialog')).toHaveCount(0);

  await expect(page.getByTestId('api-key-row')).toHaveCount(1, { timeout: 15_000 });
  await expect(page.getByTestId('api-key-row')).toContainText(fullKey.slice(0, 12));
  expect(await page.locator('body').innerText()).not.toContain(fullKey);

  const keysResp = await (await page.request.get(`/api/v1/projects/${project.id}/api-keys`)).json();
  const keyMeta = (keysResp.items ?? keysResp)[0];
  expect(keyMeta.prefix).toBe(fullKey.slice(0, keyMeta.prefix.length));
  expect(keyMeta.last4).toBe(fullKey.slice(-4));
  expect(keyMeta.status).toBe('active');
  expect(keyMeta.scopes).toEqual(['ingest']);

  // ---- verify the UI-created key authenticates a REAL ingestion request
  const traceId = crypto.randomBytes(16).toString('hex');
  const runId = crypto.randomBytes(16).toString('hex');
  const nowIso = new Date().toISOString();
  const ingest = await page.request.post('/api/v1/runs', {
    headers: { Authorization: `Bearer ${fullKey}` },
    data: { id: runId, trace_id: traceId, name: 'qa.bootstrap.key_check', run_type: 'custom', status: 'succeeded', start_time: nowIso, end_time: nowIso, inputs: { bootstrap: true }, outputs: { ok: true } },
  });
  expect(ingest.status(), `UI-created key ingestion -> ${ingest.status()}`).toBe(202);
  const ingestBody = await ingest.json();
  expect(ingestBody.accepted).toBe(true);

  // Poll via the admin session until the worker persisted the run.
  let traceOk = false;
  for (let i = 0; i < 60; i++) {
    const r = await page.request.get(`/api/v1/traces/${traceId}`, { params: { project_id: project.id } });
    if (r.ok()) {
      const d = await r.json();
      if ((d.runs || []).length === 1 && d.runs[0].status === 'succeeded') {
        traceOk = true;
        break;
      }
    }
    await page.waitForTimeout(300);
  }
  expect(traceOk, 'worker did not persist the run ingested with the UI-created key').toBe(true);

  // ---- logout -> login with the generated credentials
  await page.getByTestId('user-menu').click();
  await page.getByTestId('user-menu-logout').click();
  await page.waitForURL(/\/login/, { timeout: 20_000 });
  await expect(page.getByTestId('login-form')).toBeVisible();
  await page.getByTestId('login-email').fill(ADMIN_EMAIL);
  await page.getByTestId('login-password').fill(password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => u.pathname === '/', { timeout: 30_000 });
  await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });

  // ---- persist state for the following QA scripts (ignored artifacts only)
  const state = {
    bootstrapped_at: new Date().toISOString(),
    admin_email: ADMIN_EMAIL,
    admin_name: ADMIN_NAME,
    organization_name: ORG_NAME,
    project_id: project.id,
    project_name: PROJECT_NAME,
    project_slug: project.slug,
    key_id: keyMeta.id,
    key_prefix: keyMeta.prefix,
    key_last4: keyMeta.last4,
    key_full: fullKey,
    key_check_trace_id: traceId,
    key_check_run_id: runId,
    bootstrap_second_attempt_status: second.status(),
    cookie_flags: { httpOnly: sessionCookie!.httpOnly, sameSite: sessionCookie!.sameSite, secure: sessionCookie!.secure },
    meta_before: { bootstrap_required: preMeta.bootstrap_required },
    meta_after: { bootstrap_required: postMeta.bootstrap_required },
    me: { email: me.user.email, is_instance_admin: me.user.is_instance_admin, memberships: me.memberships },
  };
  fs.writeFileSync(path.join(QA_DIR, 'acceptance-project.json'), JSON.stringify(state, null, 2));
  fs.writeFileSync(path.join(E2E_DIR, 'bootstrap-state.json'), JSON.stringify({
    ...state, key_full: '<redacted; see ignored artifacts/qa/acceptance-project.json>',
  }, null, 2));
});
