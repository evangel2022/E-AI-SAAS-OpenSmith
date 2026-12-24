import { test as base, expect, type Page, type TestInfo } from '@playwright/test';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { browserDir, browserKey } from './paths';

/**
 * Cross-browser test fixture: extends the stock Playwright `test` with an
 * auto-fixture that records console errors/warnings, uncaught page errors and
 * failed network requests per test into
 *   artifacts/v0.1.1/browser/<browser>/diagnostics/<project>-<case>.json
 *
 * It is a no-op (zero files written, no listeners) unless the cross-browser
 * config/runner sets OPENSMITH_CROSS_BROWSER=1. The legacy Chrome run keeps its
 * original artifacts/e2e evidence untouched.
 */
export const CROSS_BROWSER = process.env.OPENSMITH_CROSS_BROWSER === '1';

export interface DiagnosticsRecord {
  test: string;
  project: string;
  browser: string;
  started_at: string;
  ended_at?: string;
  console: { type: string; text: string; location?: string }[];
  pageErrors: string[];
  requestFailures: { method: string; url: string; error?: string }[];
}

const records = new Map<string, DiagnosticsRecord>();
const attached = new WeakSet<Page>();

function sanitizeUrl(raw: string): string {
  try {
    const u = new URL(raw);
    return `${u.origin}${u.pathname}${u.search ? '?…' : ''}`;
  } catch {
    return raw.slice(0, 300);
  }
}

function attach(page: Page, rec: DiagnosticsRecord): void {
  if (attached.has(page)) return;
  attached.add(page);
  page.on('console', (msg) => {
    const type = msg.type();
    if (type !== 'error' && type !== 'warning') return;
    const loc = msg.location();
    rec.console.push({
      type,
      text: msg.text().slice(0, 1200),
      location: loc && loc.url ? `${loc.url}:${loc.lineNumber}` : undefined,
    });
  });
  page.on('pageerror', (err) => {
    const text = err && (err as Error).stack ? String((err as Error).stack) : String(err);
    rec.pageErrors.push(text.slice(0, 2500));
  });
  page.on('requestfailed', (req) => {
    const failure = req.failure();
    rec.requestFailures.push({
      method: req.method(),
      url: sanitizeUrl(req.url()),
      error: failure ? failure.errorText : undefined,
    });
  });
}

/** Attach the current test's diagnostics recorder to an extra page (e.g. T09's member context). */
export function attachPageDiagnostics(page: Page): void {
  if (!CROSS_BROWSER) return;
  let id = '';
  try {
    id = test.info().testId;
  } catch {
    return;
  }
  const rec = records.get(id);
  if (rec) attach(page, rec);
}

function caseKey(title: string, testInfo: TestInfo): string {
  const m = title.match(/^(T\d+|C\d+|CSP\d+)/);
  if (m) return m[1].toLowerCase();
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 48);
  return slug || `case-${testInfo.testId}`;
}

export const test = base.extend<{ diagnostics: void }>({
  diagnostics: [
    async ({ page }, use, testInfo) => {
      if (!CROSS_BROWSER) {
        await use();
        return;
      }
      const rec: DiagnosticsRecord = {
        test: testInfo.title,
        project: testInfo.project.name,
        browser: browserKey(testInfo.project.name),
        started_at: new Date().toISOString(),
        console: [],
        pageErrors: [],
        requestFailures: [],
      };
      records.set(testInfo.testId, rec);
      attach(page, rec);
      await use();
      rec.ended_at = new Date().toISOString();
      try {
        const dir = path.join(browserDir(testInfo.project.name), 'diagnostics');
        fs.mkdirSync(dir, { recursive: true });
        const file = path.join(dir, `${testInfo.project.name}-${caseKey(testInfo.title, testInfo)}.json`);
        fs.writeFileSync(file, JSON.stringify(rec, null, 2) + '\n', 'utf8');
      } catch {
        /* diagnostics must never fail a test */
      }
      records.delete(testInfo.testId);
    },
    { auto: true },
  ],
});

export { expect };
