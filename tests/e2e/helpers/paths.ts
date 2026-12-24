import * as path from 'node:path';

/** Repository root (tests/e2e/helpers -> repo root). */
export const ROOT = path.resolve(__dirname, '..', '..', '..');

/** Cross-browser evidence root. Never docs/screenshots (that stays QA/lead reference). */
export const BROWSER_ROOT = path.join(ROOT, 'artifacts', 'v0.1.1', 'browser');

/**
 * Playwright project name -> evidence directory name.
 * chromium-chrome is the system Chrome channel used by the legacy Chrome flow.
 */
export const BROWSER_DIRS: Record<string, string> = {
  'chromium-chrome': 'chromium',
  firefox: 'firefox',
  webkit: 'webkit',
};

export function browserKey(projectName: string): string {
  return BROWSER_DIRS[projectName] ?? projectName;
}

export function browserDir(projectName: string): string {
  return path.join(BROWSER_ROOT, browserKey(projectName));
}
