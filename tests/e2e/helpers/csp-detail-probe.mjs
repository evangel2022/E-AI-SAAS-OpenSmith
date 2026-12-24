// One-off diagnostic used to attribute the narrow-CSP violations seen in CSP01.
// Not part of the test suite. Usage: node helpers/csp-detail-probe.mjs
import { chromium, firefox, webkit } from 'playwright';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..', '..');
const creds = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json'), 'utf8'));
const fixture = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'ui-fixture.json'), 'utf8'));
const OUT = path.join(ROOT, 'artifacts', 'v0.1.1', 'browser', 'preliminary', 'csp-detail-probe.json');

const engines = [
  ['chromium', chromium, { channel: 'chrome' }],
  ['firefox', firefox, {}],
  ['webkit', webkit, {}],
];
const results = { captured_at: new Date().toISOString(), browsers: {} };

for (const [name, launcher, opts] of engines) {
  const browser = await launcher.launch({ headless: true, ...opts });
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  const rec = { events: [], steps: {}, scrollWhileDialogOpen: null, styleTags: null, matchedStyleText: null, bodyInlineStyle: null };
  const t0 = Date.now();
  page.on('console', (m) => {
    const t = m.text();
    if (/content security policy|refused to|violates the following/i.test(t)) {
      rec.events.push({ at_ms: Date.now() - t0, text: t.slice(0, 600) });
    }
  });
  await page.addInitScript(() => {
    window.__csp = [];
    document.addEventListener('securitypolicyviolation', (e) => {
      window.__csp.push({ directive: e.violatedDirective, blockedURI: e.blockedURI, sample: e.sample, at: Date.now() });
    });
  });

  await page.goto('http://127.0.0.1:18080/login');
  await page.getByTestId('login-email').fill(creds.email);
  await page.getByTestId('login-password').fill(creds.password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => u.pathname === '/');
  await page.getByTestId('project-switcher').waitFor({ state: 'visible' });
  await page.waitForTimeout(800);
  rec.steps.afterLogin = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };

  // Open project dropdown menu
  await page.getByTestId('project-switcher').click();
  await page.getByTestId('project-menu').waitFor({ state: 'visible' });
  await page.waitForTimeout(300);
  rec.steps.afterDropdown = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  rec.steps.afterDropdownClose = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };

  // Theme tooltip
  await page.getByTestId('theme-toggle').hover();
  await page.waitForTimeout(500);
  rec.steps.afterTooltip = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };

  // Navigate to API keys and open create-key dialog
  await page.getByTestId('nav-api-keys').click();
  await page.getByTestId('keys-panel').waitFor({ state: 'visible' });
  await page.getByTestId('keys-project-select').selectOption(fixture.keys_project.id);
  await page.waitForTimeout(500);
  rec.steps.beforeDialog = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };
  await page.getByTestId('new-api-key-button').click();
  await page.getByTestId('create-key-dialog').waitFor({ state: 'visible' });
  await page.waitForTimeout(700);
  rec.steps.dialogOpen = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };
  rec.scrollWhileDialogOpen = await page.evaluate(() => {
    const before = window.scrollY;
    window.scrollTo(0, 400);
    const after = window.scrollY;
    window.scrollTo(0, before);
    const body = document.body;
    return {
      scrollYBefore: before,
      scrollYAfterScrollTo400: after,
      scrollableWhileDialogOpen: after !== before,
      bodyOverflow: getComputedStyle(body).overflow,
      bodyPosition: getComputedStyle(body).position,
      bodyScrollLockedAttr: body.getAttribute('data-scroll-locked'),
      htmlOverflow: getComputedStyle(document.documentElement).overflow,
      scrollHeight: document.documentElement.scrollHeight,
      innerHeight: window.innerHeight,
      removedBarSizeVar: getComputedStyle(body).getPropertyValue('--removed-body-scroll-bar-size'),
    };
  });
  rec.styleTags = await page.evaluate(() =>
    [...document.querySelectorAll('style')].map((s) => ({
      inHead: s.parentElement && s.parentElement.tagName,
      text: (s.textContent || '').slice(0, 1500),
    })),
  );
  await page.keyboard.press('Escape');
  await page.waitForTimeout(400);
  rec.steps.dialogClosed = { console: rec.events.length, violations: await page.evaluate(() => window.__csp.length) };
  rec.securitypolicyviolationEvents = await page.evaluate(() => window.__csp);

  // After closing, is scrolling restored?
  rec.scrollAfterDialogClose = await page.evaluate(() => {
    const before = window.scrollY;
    window.scrollTo(0, 400);
    return { before, after: window.scrollY };
  });

  results.browsers[name] = { ...rec, version: browser.version() };
  await browser.close();
}

fs.writeFileSync(OUT, JSON.stringify(results, null, 2) + '\n', 'utf8');
console.log('wrote', OUT);
for (const [name, r] of Object.entries(results.browsers)) {
  console.log(`\n== ${name} ==`);
  console.log('steps:', JSON.stringify(r.steps));
  console.log('scrollWhileDialogOpen:', JSON.stringify(r.scrollWhileDialogOpen));
  console.log('scrollAfterDialogClose:', JSON.stringify(r.scrollAfterDialogClose));
  console.log('styleTags:', JSON.stringify((r.styleTags || []).map((s) => ({ inHead: s.inHead, head: s.text.slice(0, 80), len: s.text.length }))));
  console.log('violationEvents:', JSON.stringify(r.securitypolicyviolationEvents));
}
