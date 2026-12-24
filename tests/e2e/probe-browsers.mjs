// Probe the exact browser builds available to Playwright for the cross-browser run.
// Usage: node tests/e2e/probe-browsers.mjs [--out artifacts/v0.1.1/browser/environment.json]
import { chromium, firefox, webkit } from 'playwright';
import { execFileSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const pwVersion = require('playwright/package.json').version;
const outIdx = process.argv.indexOf('--out');
const outPath = outIdx > 0 ? process.argv[outIdx + 1] : null;

function osLabel() {
  return `${os.type()} ${os.release()} (${os.arch()}) — ${os.version()}`;
}

function windowsCaption() {
  try {
    return execFileSync('powershell.exe', ['-NoProfile', '-Command', '(Get-CimInstance Win32_OperatingSystem).Caption'], { encoding: 'utf8' }).trim();
  } catch {
    return null;
  }
}

const probes = [
  { key: 'chromium', label: 'chromium-chrome', launcher: chromium, opts: { channel: 'chrome', headless: true } },
  { key: 'firefox', label: 'firefox', launcher: firefox, opts: { headless: true } },
  { key: 'webkit', label: 'webkit', launcher: webkit, opts: { headless: true } },
];

const result = {
  captured_at: new Date().toISOString(),
  os: { platform: process.platform, release: os.release(), version: os.version(), arch: os.arch(), caption: windowsCaption() },
  node: process.version,
  playwright: pwVersion,
  browsers: {},
};

for (const p of probes) {
  const started = Date.now();
  let browser;
  try {
    browser = await p.launcher.launch(p.opts);
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
    const page = await context.newPage();
    await page.goto('about:blank');
    const ua = await page.evaluate(() => navigator.userAgent);
    result.browsers[p.label] = {
      status: 'ok',
      version: browser.version(),
      userAgent: ua,
      engine: p.key,
      channel: p.opts.channel ?? null,
      headless: true,
      launch_ms: Date.now() - started,
    };
    await context.close();
  } catch (err) {
    result.browsers[p.label] = {
      status: 'error',
      engine: p.key,
      channel: p.opts.channel ?? null,
      error: String(err && err.message ? err.message : err).split('\n').slice(0, 8).join('\n'),
      launch_ms: Date.now() - started,
    };
  } finally {
    if (browser) await browser.close().catch(() => {});
  }
}

const text = JSON.stringify(result, null, 2);
if (outPath) {
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, text + '\n', 'utf8');
}
console.log(text);
