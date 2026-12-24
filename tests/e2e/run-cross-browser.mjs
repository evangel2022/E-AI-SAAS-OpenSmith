// OpenSmith v0.1.1 — cross-browser matrix runner.
//
// For each browser it:
//   1. reseeds the acceptance dataset through the real HTTP seed script
//      (`python tests/qa/seed_ui.py --use-acceptance`) — required because T06/T08/T09
//      mutate per-seed state (API keys, delete project, member password);
//   2. runs the selected specs in the real browser via the cross-browser config;
//   3. keeps per-browser JSON report, console log, seed log, sanitized seed state,
//      screenshots, diagnostics and a summary under artifacts/v0.1.1/browser/<browser>/.
//
// Usage (from tests/e2e):
//   node run-cross-browser.mjs                              # final matrix: all 3 browsers, all specs
//   node run-cross-browser.mjs --browsers=firefox,webkit
//   node run-cross-browser.mjs --specs=acceptance,cross-browser,csp --label=preliminary
//   node run-cross-browser.mjs --browsers=chromium --specs=csp
//
// This script never commits/tags/pushes and never touches docs/screenshots or app code.
import { spawnSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const OUT = path.join(ROOT, 'artifacts', 'v0.1.1', 'browser');
const QA = path.join(ROOT, 'artifacts', 'qa');
const WEB_URL = process.env.OPENSMITH_WEB_URL || 'http://127.0.0.1:18080';

const arg = (name, dflt) => {
  const hit = process.argv.find((a) => a.startsWith(`--${name}=`));
  return hit ? hit.slice(name.length + 3) : dflt;
};
const BROWSER_KEYS = ['chromium', 'firefox', 'webkit'];
const PROJECT_BY_KEY = { chromium: 'chromium-chrome', firefox: 'firefox', webkit: 'webkit' };
const SPEC_FILES = {
  acceptance: 'specs/acceptance.spec.ts',
  'cross-browser': 'specs/cross-browser.spec.ts',
  csp: 'specs/csp-smoke.spec.ts',
};
const browsers = arg('browsers', BROWSER_KEYS.join(','))
  .split(',')
  .map((s) => s.trim())
  .filter((s) => BROWSER_KEYS.includes(s));
const specs = arg('specs', 'acceptance,cross-browser,csp')
  .split(',')
  .map((s) => s.trim())
  .filter((s) => SPEC_FILES[s]);
const label = arg('label', 'final');
const keepDirs = process.env.OPENSMITH_KEEP_BROWSER_DIRS === '1';
const PYTHON = process.env.OPENSMITH_PYTHON || 'python';

if (browsers.length === 0) {
  console.error('No valid --browsers given. Use chromium,firefox,webkit');
  process.exit(2);
}
if (specs.length === 0) {
  console.error('No valid --specs given. Use acceptance,cross-browser,csp');
  process.exit(2);
}
const specFiles = specs.map((s) => SPEC_FILES[s]);
const startedAt = new Date().toISOString();
fs.mkdirSync(OUT, { recursive: true });

function run(cmd, args, opts = {}) {
  const started = Date.now();
  const res = spawnSync(cmd, args, {
    cwd: opts.cwd || HERE,
    env: { ...process.env, ...(opts.env || {}) },
    encoding: 'utf8',
    timeout: opts.timeout || 900_000,
    maxBuffer: 64 * 1024 * 1024,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  return {
    status: res.status,
    signal: res.signal,
    error: res.error ? String(res.error.message || res.error) : null,
    stdout: res.stdout || '',
    stderr: res.stderr || '',
    duration_ms: Date.now() - started,
  };
}

async function getJson(url) {
  try {
    const r = await fetch(url, { signal: AbortSignal.timeout(10_000) });
    const text = await r.text();
    try {
      return { status: r.status, json: JSON.parse(text) };
    } catch {
      return { status: r.status, text: text.slice(0, 300) };
    }
  } catch (e) {
    return { error: String(e && e.message ? e.message : e) };
  }
}

async function stackSnapshot() {
  const health = await getJson(`${WEB_URL}/api/v1/health`);
  const meta = await getJson(`${WEB_URL}/api/v1/meta`);
  let csp = null;
  try {
    const r = await fetch(`${WEB_URL}/login`, { signal: AbortSignal.timeout(10_000) });
    csp = r.headers.get('content-security-policy');
  } catch {
    /* ignore */
  }
  let images = null;
  const d = run('docker', ['ps', '--format', '{{.Names}}\t{{.Image}}\t{{.Status}}'], { timeout: 20_000 });
  if (d.status === 0) images = d.stdout.split(/\r?\n/).filter((l) => l.startsWith('opensmith-'));
  return {
    captured_at: new Date().toISOString(),
    health,
    meta,
    web_csp: csp,
    docker_images: images,
  };
}

function readJson(p, fallback = null) {
  try {
    return JSON.parse(fs.readFileSync(p, 'utf8'));
  } catch {
    return fallback;
  }
}

/** Collect Playwright JSON results from project suites. */
function collectResults(report) {
  const out = [];
  const walkSuite = (suite, filePath = '') => {
    const file = suite.file || filePath;
    for (const spec of suite.specs || []) {
      for (const t of spec.tests || []) {
        const r = (t.results || [])[t.results.length - 1] || {};
        out.push({
          title: spec.title,
          file,
          project: t.projectName,
          status: t.status, // expected | unexpected | flaky | skipped
          expectedStatus: t.expectedStatus,
          resultStatus: r.status,
          duration_ms: r.duration ?? null,
          errors: (r.errors || []).map((e) => String(e.message || e).split('\n').slice(0, 6).join('\n').slice(0, 1200)),
          attachments: (r.attachments || []).map((a) => ({ name: a.name, path: a.path, contentType: a.contentType })),
        });
      }
    }
    for (const child of suite.suites || []) walkSuite(child, file);
  };
  for (const s of report.suites || []) walkSuite(s);
  const counts = { total: out.length, passed: 0, failed: 0, timedOut: 0, skipped: 0, flaky: 0, interrupted: 0 };
  for (const t of out) {
    if (t.status === 'expected' && t.resultStatus === 'passed') counts.passed++;
    else if (t.status === 'flaky') counts.flaky++;
    else if (t.status === 'skipped') counts.skipped++;
    else if (t.resultStatus === 'timedOut') counts.timedOut++;
    else if (t.resultStatus === 'interrupted') counts.interrupted++;
    else counts.failed++;
  }
  return { counts, tests: out, stats: report.stats ?? null };
}

function summarizeDiagnostics(browserDir) {
  const d = path.join(browserDir, 'diagnostics');
  if (!fs.existsSync(d)) return { files: 0, pageErrors: 0, consoleErrors: 0, consoleWarnings: 0, requestFailures: 0, details: [] };
  const files = fs.readdirSync(d).filter((f) => f.endsWith('.json'));
  const agg = { files: files.length, pageErrors: 0, consoleErrors: 0, consoleWarnings: 0, requestFailures: 0, details: [] };
  for (const f of files) {
    const j = readJson(path.join(d, f));
    if (!j) continue;
    const pe = (j.pageErrors || []).length;
    const ce = (j.console || []).filter((c) => c.type === 'error').length;
    const cw = (j.console || []).filter((c) => c.type === 'warning').length;
    const rf = (j.requestFailures || []).length;
    agg.pageErrors += pe;
    agg.consoleErrors += ce;
    agg.consoleWarnings += cw;
    agg.requestFailures += rf;
    if (pe || ce || cw || rf) {
      agg.details.push({
        file: f,
        pageErrors: pe,
        consoleErrors: ce,
        consoleWarnings: cw,
        requestFailures: rf,
        console: (j.console || []).slice(0, 10).map((c) => `${c.type}: ${String(c.text).slice(0, 260)}`),
        pageErrorSamples: (j.pageErrors || []).slice(0, 3).map((s) => String(s).slice(0, 400)),
        requestFailureSamples: (j.requestFailures || []).slice(0, 6),
      });
    }
  }
  return agg;
}

const globalSummary = {
  label,
  started_at: startedAt,
  finished_at: null,
  host: { platform: process.platform, release: process.version },
  web_url: WEB_URL,
  specs,
  browsers: {},
};
const beforeStack = await stackSnapshot();

// Browser version + OS probe (also validates all engines launch).
const probe = run('node', ['probe-browsers.mjs', '--out', path.join(OUT, 'environment.json')], { cwd: HERE, timeout: 180_000 });
if (probe.status !== 0) {
  fs.writeFileSync(path.join(OUT, 'probe-browsers.log'), probe.stdout + '\n' + probe.stderr, 'utf8');
  console.error('Browser version probe failed; see artifacts/v0.1.1/browser/probe-browsers.log');
}
const envProbe = readJson(path.join(OUT, 'environment.json'), {});

for (const key of browsers) {
  const project = PROJECT_BY_KEY[key];
  const dir = path.join(OUT, key);
  fs.mkdirSync(dir, { recursive: true });
  if (!keepDirs) {
    for (const sub of ['screenshots', 'diagnostics', 'e2e', 'test-results', 'html-report']) {
      fs.rmSync(path.join(dir, sub), { recursive: true, force: true });
    }
    for (const f of ['playwright-results.json', 'run.log', 'seed.log', 'summary.json', 'seed-state.json']) {
      fs.rmSync(path.join(dir, f), { force: true });
    }
  }
  const started = new Date().toISOString();
  const t0 = Date.now();
  console.log(`\n=== [${key}] seed -> playwright (${specs.join(', ')}) ===`);

  // 1) reseed (acceptance project; clears + reseeds data, keeps project/key)
  const seed = run(PYTHON, [path.join('tests', 'qa', 'seed_ui.py'), '--use-acceptance'], { cwd: ROOT, timeout: 300_000 });
  fs.writeFileSync(path.join(dir, 'seed.log'), `$ ${PYTHON} tests/qa/seed_ui.py --use-acceptance\n` + seed.stdout + (seed.stderr ? '\n[stderr]\n' + seed.stderr : ''), 'utf8');
  const fixture = readJson(path.join(QA, 'ui-fixture.json'));
  const seedResult = readJson(path.join(QA, 'seed-ui.json'));
  const sanitizedSeed = fixture
    ? {
        seeded_at: fixture.seeded_at,
        marker: fixture.marker,
        project_id: fixture.project_id,
        project_name: fixture.project_name,
        expected: fixture.expected,
        delete_project: { id: fixture.delete_project?.id, name: fixture.delete_project?.name, trace_count: fixture.delete_project?.trace_count, run_count: fixture.delete_project?.run_count },
        keys_project: { id: fixture.keys_project?.id, name: fixture.keys_project?.name, active_key_prefix: fixture.keys_project?.prefix },
        member_email: fixture.member?.email,
        note: 'Sanitized seed state; no passwords or full API keys are copied here.',
      }
    : null;
  if (sanitizedSeed) fs.writeFileSync(path.join(dir, 'seed-state.json'), JSON.stringify(sanitizedSeed, null, 2) + '\n', 'utf8');
  const seedSummary = seedResult
    ? { counts: seedResult.counts ?? seedResult.summary ?? null, duration_ms: seedResult.duration_ms ?? null, cases: (seedResult.items || []).map((i) => ({ id: i.id, status: i.status })) }
    : null;
  console.log(`seed exit=${seed.status} duration=${seed.duration_ms}ms`);

  // 2) Playwright run
  const env = { ...process.env, OPENSMITH_CROSS_BROWSER: '1', OPENSMITH_BROWSER_RUN: key, OPENSMITH_BROWSER_KEY: key };
  // Invoke the Playwright CLI through node directly (npx is npx.cmd on Windows and
  // cannot be spawned without a shell; process.execPath works everywhere).
  const pwCli = path.join(HERE, 'node_modules', '@playwright', 'test', 'cli.js');
  const pw = run(process.execPath, [pwCli, 'test', '--config=playwright.cross-browser.config.ts', `--project=${project}`, ...specFiles], { cwd: HERE, env, timeout: 1_200_000 });
  const log = `$ npx playwright test --config=playwright.cross-browser.config.ts --project=${project} ${specFiles.join(' ')}\n` + pw.stdout + (pw.stderr ? '\n[stderr]\n' + pw.stderr : '');
  fs.writeFileSync(path.join(dir, 'run.log'), log, 'utf8');
  if (pw.error) fs.writeFileSync(path.join(dir, 'run-error.txt'), String(pw.error) + '\n', 'utf8');
  console.log(pw.stdout.trim().split(/\r?\n/).slice(-4).join('\n'));

  const report = readJson(path.join(dir, 'playwright-results.json'));
  const collected = report ? collectResults(report) : { counts: { total: 0, passed: 0, failed: 1, timedOut: 0, skipped: 0, flaky: 0, interrupted: 0 }, tests: [], stats: null };
  const diagnostics = summarizeDiagnostics(dir);
  const envEntry = envProbe.browsers?.[project] || null;
  let reportSummary = null;
  if (report?.stats) {
    const s = report.stats;
    reportSummary = { startTime: s.startTime, duration: s.duration, expected: s.expected, unexpected: s.unexpected, flaky: s.flaky, skipped: s.skipped };
  }
  const summary = {
    browser: key,
    project,
    label,
    started_at: started,
    finished_at: new Date().toISOString(),
    duration_ms: Date.now() - t0,
    seed: { exit_code: seed.status, duration_ms: seed.duration_ms, state: sanitizedSeed, result: seedSummary },
    command: `npx playwright test --config=playwright.cross-browser.config.ts --project=${project} ${specFiles.join(' ')}`,
    seed_command: `${PYTHON} tests/qa/seed_ui.py --use-acceptance`,
    browser_info: envEntry,
    playwright_exit_code: pw.status,
    runner_error: pw.error,
    report_stats: reportSummary,
    counts: collected.counts,
    tests: collected.tests,
    diagnostics,
    evidence_dir: path.relative(ROOT, dir).replace(/\\/g, '/'),
    logs: {
      seed: path.relative(ROOT, path.join(dir, 'seed.log')).replace(/\\/g, '/'),
      run: path.relative(ROOT, path.join(dir, 'run.log')).replace(/\\/g, '/'),
      json: path.relative(ROOT, path.join(dir, 'playwright-results.json')).replace(/\\/g, '/'),
    },
  };
  fs.writeFileSync(path.join(dir, 'summary.json'), JSON.stringify(summary, null, 2) + '\n', 'utf8');
  globalSummary.browsers[key] = {
    browser_version: envEntry?.version ?? null,
    user_agent: envEntry?.userAgent ?? null,
    seed_exit: seed.status,
    playwright_exit: pw.status,
    counts: collected.counts,
    failed_tests: collected.tests.filter((t) => !(t.status === 'expected' && t.resultStatus === 'passed')).map((t) => ({ title: t.title, status: t.status, resultStatus: t.resultStatus })),
    diagnostics: { pageErrors: diagnostics.pageErrors, consoleErrors: diagnostics.consoleErrors, consoleWarnings: diagnostics.consoleWarnings, requestFailures: diagnostics.requestFailures },
    summary_file: path.relative(ROOT, path.join(dir, 'summary.json')).replace(/\\/g, '/'),
  };
}

const afterStack = await stackSnapshot();
globalSummary.finished_at = new Date().toISOString();
globalSummary.stack = { before: beforeStack, after: afterStack };
fs.writeFileSync(path.join(OUT, 'run-summary.json'), JSON.stringify(globalSummary, null, 2) + '\n', 'utf8');

console.log('\n================ CROSS-BROWSER SUMMARY ================');
let anyFail = false;
for (const [k, v] of Object.entries(globalSummary.browsers)) {
  console.log(`${k}: ${JSON.stringify(v.counts)} playwright_exit=${v.playwright_exit} seed_exit=${v.seed_exit} browser=${v.browser_version}`);
  if (v.failed_tests.length) console.log(`  failed: ${v.failed_tests.map((t) => t.title).join(' | ')}`);
  if (v.playwright_exit !== 0 || v.seed_exit !== 0) anyFail = true;
}
console.log(`summary: ${path.relative(ROOT, path.join(OUT, 'run-summary.json'))}`);
process.exit(anyFail ? 1 : 0);
