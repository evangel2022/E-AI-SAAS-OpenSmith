import { defineConfig } from '@playwright/test';
import * as path from 'node:path';

/**
 * OpenSmith v0.1.1 — true cross-browser acceptance config.
 *
 * Projects (each a real browser engine against the real Compose stack):
 *   chromium-chrome  system Chrome 160 via channel 'chrome' (same binary as the legacy flow)
 *   firefox          Playwright bundled Firefox (build 1589)
 *   webkit           Playwright bundled WebKit (build 2413)
 *
 * Evidence goes under artifacts/v0.1.1/browser/<chromium|firefox|webkit>/.
 * Chromium screenshots are written to artifacts too — docs/screenshots is NOT
 * touched by this config (legacy flow keeps writing there).
 *
 * The recommended entry point is:
 *   node run-cross-browser.mjs            (seeds before each browser, per-browser JSON/log)
 * or one browser at a time:
 *   $env:OPENSMITH_BROWSER_RUN='firefox'; npx playwright test --config=playwright.cross-browser.config.ts --project=firefox
 *
 * Seeding note: T06/T08/T09 mutate per-seed state (API keys, delete project,
 * member password), so run one full browser pass per seed.
 */
const baseURL = process.env.OPENSMITH_WEB_URL || 'http://127.0.0.1:18080';
const apiURL = process.env.OPENSMITH_API_URL || 'http://127.0.0.1:18000/api/v1';
const ROOT = path.resolve(__dirname, '..', '..');
const OUT_ROOT = path.join(ROOT, 'artifacts', 'v0.1.1', 'browser');

// Tell specs/helpers they are running in cross-browser evidence mode.
// (The runner also sets this in the child environment.)
process.env.OPENSMITH_CROSS_BROWSER = '1';

// Runner sets OPENSMITH_BROWSER_RUN=<chromium|firefox|webkit> so each browser
// gets its own JSON report / HTML report dir. Direct runs default to a shared dir.
const RUN = process.env.OPENSMITH_BROWSER_RUN || 'all';
const RUN_DIR = RUN === 'all' ? OUT_ROOT : path.join(OUT_ROOT, RUN);

export default defineConfig({
  testDir: './specs',
  // bootstrap.spec.ts requires clean DB/bootstrap_required=true and is NOT part
  // of the cross-browser matrix (it would mutate the shared stack).
  testMatch: ['acceptance.spec.ts', 'cross-browser.spec.ts', 'csp-smoke.spec.ts'],
  timeout: 120_000,
  expect: { timeout: 20_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [
    ['list'],
    ['json', { outputFile: path.join(RUN_DIR, 'playwright-results.json') }],
    ['html', { outputFolder: path.join(RUN_DIR, 'html-report'), open: 'never' }],
  ],
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    viewport: { width: 1440, height: 960 },
    ignoreHTTPSErrors: true,
    actionTimeout: 20_000,
    navigationTimeout: 45_000,
  },
  projects: [
    {
      name: 'chromium-chrome',
      outputDir: path.join(OUT_ROOT, 'chromium', 'test-results'),
      use: { browserName: 'chromium', channel: process.env.PW_CHANNEL || 'chrome' },
    },
    {
      name: 'firefox',
      outputDir: path.join(OUT_ROOT, 'firefox', 'test-results'),
      use: { browserName: 'firefox' },
    },
    {
      name: 'webkit',
      outputDir: path.join(OUT_ROOT, 'webkit', 'test-results'),
      use: { browserName: 'webkit' },
    },
  ],
  metadata: { apiURL, crossBrowser: true },
});
