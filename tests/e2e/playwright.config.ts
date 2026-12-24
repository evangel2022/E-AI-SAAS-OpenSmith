import { defineConfig } from '@playwright/test';

const baseURL = process.env.OPENSMITH_WEB_URL || 'http://127.0.0.1:18080';
const apiURL = process.env.OPENSMITH_API_URL || 'http://127.0.0.1:18000/api/v1';

export default defineConfig({
  testDir: './specs',
  // The legacy Chrome flow is acceptance + bootstrap only (docs/screenshots +
  // artifacts/e2e). Cross-browser specs are run via
  // playwright.cross-browser.config.ts / run-cross-browser.mjs, which writes
  // evidence under artifacts/v0.1.1/browser/.
  testIgnore: ['specs/cross-browser.spec.ts', 'specs/csp-smoke.spec.ts'],
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [
    ['list'],
    ['html', { outputFolder: 'playwright-report', open: 'never' }],
    ['json', { outputFile: '../../artifacts/e2e/playwright-results.json' }],
  ],
  use: {
    baseURL,
    // Use the installed Chrome on this host; avoids a slow ~317 MB browser
    // download. Set PW_CHANNEL=msedge or PW_CHANNEL=chromium to override.
    channel: process.env.PW_CHANNEL || 'chrome',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    viewport: { width: 1440, height: 960 },
    ignoreHTTPSErrors: true,
    extraHTTPHeaders: {
      Accept: 'application/json',
    },
  },
  metadata: { apiURL },
});
