import { test, expect } from '../helpers/fixtures';
import type { Page } from '@playwright/test';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { ROOT, browserDir } from '../helpers/paths';

/**
 * CSP01 — narrow-CSP compatibility smoke for OpenSmith v0.1.1.
 *
 * The v0.1.1 web image ships:
 *   Content-Security-Policy: default-src 'self'; script-src 'self';
 *   script-src-attr 'none'; style-src 'self'; style-src-attr 'unsafe-inline'; ...
 *
 * This spec drives the components most likely to break under a strict
 * style-src/script-src policy, in real Chromium/Firefox/WebKit against the real
 * stack: Recharts SVG charts + hover tooltips, Radix dropdown menus, Radix
 * tooltip, Radix dialog, Radix tabs and the light/dark theme switch.
 *
 * CSP violations are collected two ways:
 *   - document `securitypolicyviolation` events (init script -> window.__cspViolations)
 *   - console messages matching "Content Security Policy" / "Refused to ..."
 * Evidence: artifacts/v0.1.1/browser/<browser>/csp-smoke.json
 */

const fixture = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'ui-fixture.json'), 'utf8'));
const creds = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json'), 'utf8'));
const ADMIN_EMAIL: string = process.env.OPENSMITH_ADMIN_EMAIL || creds.email;
const ADMIN_PASSWORD: string = process.env.OPENSMITH_ADMIN_PASSWORD || creds.password;
const P: string = fixture.project_id;

function outDir(projectName: string): string {
  const d = browserDir(projectName);
  fs.mkdirSync(path.join(d, 'screenshots'), { recursive: true });
  return d;
}

async function login(page: Page) {
  await page.goto('/login');
  await expect(page.getByTestId('login-form')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('login-email').fill(ADMIN_EMAIL);
  await page.getByTestId('login-password').fill(ADMIN_PASSWORD);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 30_000 });
  await expect(page.getByTestId('project-switcher')).toBeVisible({ timeout: 30_000 });
}

async function scopeProject(page: Page, projectId: string, projectName: string) {
  await page.getByTestId('project-switcher').click();
  await page.getByTestId(`project-option-${projectId}`).click();
  await expect(page.getByTestId('project-switcher')).toContainText(projectName, { timeout: 20_000 });
}

async function hoverForTooltip(page: Page, panelTestId: string, expectedText: RegExp): Promise<boolean> {
  const chart = page.getByTestId(panelTestId).locator('.recharts-wrapper').first();
  await chart.scrollIntoViewIfNeeded();
  const box = await chart.boundingBox();
  if (!box) return false;
  for (const fx of [0.5, 0.65, 0.35, 0.75, 0.25]) {
    await page.mouse.move(box.x + box.width * fx, box.y + box.height * 0.5);
    await page.waitForTimeout(300);
    const tip = page.getByTestId(panelTestId).locator('.recharts-tooltip-wrapper');
    if ((await tip.count()) > 0 && (await tip.first().isVisible().catch(() => false))) {
      const text = await tip.first().innerText().catch(() => '');
      if (expectedText.test(text)) return true;
    }
  }
  return false;
}

test('CSP01 narrow-CSP: charts + tooltips, Radix dropdowns/tooltip/dialog/tabs, theme switch in real browser', async ({ page }) => {
  test.setTimeout(180_000);
  const shots = path.join(outDir(test.info().project.name), 'screenshots');
  const evidencePath = path.join(outDir(test.info().project.name), 'csp-smoke.json');

  await page.addInitScript(() => {
    const KEY = '__opensmith_csp_violations__';
    const w = window as unknown as { __cspViolations: unknown[] };
    w.__cspViolations = [];
    document.addEventListener('securitypolicyviolation', (e) => {
      const entry = {
        violatedDirective: e.violatedDirective,
        effectiveDirective: e.effectiveDirective,
        blockedURI: e.blockedURI,
        sourceFile: e.sourceFile,
        lineNumber: e.lineNumber,
        columnNumber: e.columnNumber,
        sample: e.sample,
        disposition: e.disposition,
        path: location.pathname,
      };
      // sessionStorage survives same-tab navigations, so violations from the
      // dashboard / API keys / trace pages are all retained for the final check.
      let acc: unknown[] = [];
      try {
        acc = JSON.parse(sessionStorage.getItem(KEY) || '[]') as unknown[];
      } catch {
        acc = [];
      }
      acc.push(entry);
      try {
        sessionStorage.setItem(KEY, JSON.stringify(acc));
      } catch {
        /* ignore */
      }
      w.__cspViolations.push(entry);
    });
  });
  const cspConsole: string[] = [];
  const pageErrors: string[] = [];
  page.on('console', (m) => {
    const t = m.text();
    if (/content security policy|refused to|violates the following/i.test(t)) cspConsole.push(t);
  });
  page.on('pageerror', (e) => pageErrors.push(String(e)));

  const checks: Record<string, boolean | string> = {};

  // ---- login + dashboard (charts)
  await login(page);
  await scopeProject(page, P, fixture.project_name);
  await expect(page.getByTestId('trend-panel')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('range-30d').click();
  await expect(page.getByTestId('metric-traces')).toContainText('31', { timeout: 20_000 });
  await page.waitForTimeout(800);
  await page.screenshot({ path: path.join(shots, 'csp-dashboard.png'), fullPage: false, animations: 'disabled' });

  checks.trendTooltip = await hoverForTooltip(page, 'trend-panel', /Traces:/);
  checks.latencyTooltip = await hoverForTooltip(page, 'latency-panel', /runs|Cumulative|Overflow/i);
  await page.screenshot({ path: path.join(shots, 'csp-chart-tooltip.png'), animations: 'disabled' });

  // ---- Radix tooltip (theme toggle) + theme switch
  await page.getByTestId('theme-toggle').hover();
  const radixTip = page.locator('[role="tooltip"]').first();
  checks.radixTooltip = await radixTip
    .waitFor({ state: 'visible', timeout: 5_000 })
    .then(async () => (await radixTip.innerText()).includes('Switch to light theme'))
    .catch(() => false);
  await page.screenshot({ path: path.join(shots, 'csp-radix-tooltip.png'), animations: 'disabled' });
  await page.getByTestId('theme-toggle').click();
  await expect(page.locator('html')).toHaveClass(/light/, { timeout: 10_000 });
  checks.themeLight = true;
  await page.screenshot({ path: path.join(shots, 'csp-light-theme.png'), animations: 'disabled' });
  await page.getByTestId('theme-toggle').click();
  await expect(page.locator('html')).toHaveClass(/dark/, { timeout: 10_000 });
  checks.themeDark = true;

  // ---- Radix dropdown menu (project switcher)
  await page.getByTestId('project-switcher').click();
  await expect(page.getByTestId('project-menu')).toBeVisible({ timeout: 10_000 });
  checks.dropdownMenu = true;
  await page.screenshot({ path: path.join(shots, 'csp-dropdown-menu.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('project-menu')).toHaveCount(0, { timeout: 10_000 });
  checks.dropdownEscape = true;

  // ---- Radix dialog (create API key — opened, inspected, dismissed without creating)
  await page.getByTestId('nav-api-keys').click();
  await page.waitForURL(/\/api-keys/, { timeout: 20_000 });
  await expect(page.getByTestId('keys-panel')).toBeVisible({ timeout: 30_000 });
  await page.getByTestId('keys-project-select').selectOption(fixture.keys_project.id);
  await page.getByTestId('new-api-key-button').click();
  await expect(page.getByTestId('create-key-dialog')).toBeVisible({ timeout: 10_000 });
  checks.createKeyDialog = true;
  await page.screenshot({ path: path.join(shots, 'csp-dialog.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('create-key-dialog')).toHaveCount(0, { timeout: 10_000 });
  checks.dialogEscape = true;

  // ---- Radix tabs on trace detail (input/output/usage/feedback tabs)
  await page.goto(`/traces/${fixture.traces.success.trace_id}`);
  await expect(page.getByTestId('trace-detail')).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('run-tree-node')).toHaveCount(4, { timeout: 30_000 });
  await page.getByTestId('run-tree-node').filter({ hasText: 'qa.research.llm.plan' }).click();
  await expect(page.getByTestId('run-inspector-title')).toHaveText('qa.research.llm.plan');
  await page.getByTestId('run-tab-inputs').click();
  await expect(page.getByTestId('run-tab-panel-inputs')).toContainText('Plan how to answer the Q3 revenue question');
  await page.getByTestId('run-tab-outputs').click();
  await expect(page.getByTestId('run-tab-panel-outputs')).toContainText('Search finance docs');
  await page.getByTestId('run-tab-usage').click();
  await expect(page.getByTestId('run-tab-panel-usage')).toContainText('1,500');
  checks.radixTabs = true;
  await page.screenshot({ path: path.join(shots, 'csp-trace-tabs.png'), animations: 'disabled' });

  // ---- collect violations
  await page.waitForTimeout(500);
  const violations = await page.evaluate(() => {
    try {
      return JSON.parse(sessionStorage.getItem('__opensmith_csp_violations__') || '[]') as unknown[];
    } catch {
      return [];
    }
  });
  const record = {
    test: 'CSP01 narrow-CSP compatibility smoke',
    browser: test.info().project.name,
    captured_at: new Date().toISOString(),
    user_agent: await page.evaluate(() => navigator.userAgent),
    checks,
    csp_violations: violations,
    csp_console_messages: cspConsole,
    page_errors: pageErrors,
  };
  fs.writeFileSync(evidencePath, JSON.stringify(record, null, 2) + '\n', 'utf8');

  expect(violations, 'CSP violations detected — see csp-smoke.json').toEqual([]);
  expect(cspConsole, 'console reported CSP refusals').toEqual([]);
  expect(pageErrors, 'uncaught page errors while exercising CSP-sensitive components').toEqual([]);
  for (const [name, ok] of Object.entries(checks)) {
    expect(ok, `CSP-sensitive interaction failed: ${name}`).toBeTruthy();
  }
});
