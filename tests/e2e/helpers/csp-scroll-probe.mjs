// One-off probe: does the blocked Radix/RemoveScroll <style> cause background
// scrolling behind a modal on a tall page? Uses the archive-confirm dialog on
// the Projects page and cancels it with Escape (no state change).
import { chromium, firefox, webkit } from 'playwright';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..', '..');
const creds = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json'), 'utf8'));
const OUT = path.join(ROOT, 'artifacts', 'v0.1.1', 'browser', 'preliminary', 'csp-scroll-probe.json');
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
  const rec = {};
  await page.goto('http://127.0.0.1:18080/login');
  await page.getByTestId('login-email').fill(creds.email);
  await page.getByTestId('login-password').fill(creds.password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => u.pathname === '/');
  await page.getByTestId('nav-projects').click();
  await page.waitForURL(/\/projects/);
  await page.getByTestId('project-card').first().waitFor({ state: 'visible' });
  rec.projectCount = await page.getByTestId('project-card').count();
  rec.page = await page.evaluate(() => ({
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
    bodyOverflow: getComputedStyle(document.body).overflow,
  }));
  // pick a non-acceptance project created by an earlier acceptance run, if any
  const names = await page.getByTestId('project-card').allInnerTexts();
  rec.cards = names.map((t) => t.split('\n')[0].slice(0, 60));
  let card = page.getByTestId('project-card').filter({ hasText: /QA UI Created|QA UI 2026|QA CSRF/ }).first();
  if ((await card.count()) === 0) card = page.getByTestId('project-card').last();
  const chosen = (await card.innerText()).split('\n')[0];
  rec.chosen = chosen;
  await card.scrollIntoViewIfNeeded();
  const beforeScroll = await page.evaluate(() => window.scrollY);
  await card.getByTestId('project-status-button').click();
  await page.getByTestId('confirm-dialog').waitFor({ state: 'visible' });
  await page.waitForTimeout(500);
  rec.dialogOpen = await page.evaluate(() => ({
    bodyScrollLockedAttr: document.body.getAttribute('data-scroll-locked'),
    bodyOverflow: getComputedStyle(document.body).overflow,
    bodyPosition: getComputedStyle(document.body).position,
    bodyPaddingRight: getComputedStyle(document.body).paddingRight,
    htmlOverflow: getComputedStyle(document.documentElement).overflow,
    scrollHeight: document.documentElement.scrollHeight,
    innerHeight: window.innerHeight,
    scrollY: window.scrollY,
  }));
  // Try to scroll the background with the mouse wheel while the modal is open.
  await page.mouse.move(720, 500);
  await page.mouse.wheel(0, 600);
  await page.waitForTimeout(500);
  rec.scrollWheelWhileOpen = { before: beforeScroll, after: await page.evaluate(() => window.scrollY) };
  await page.evaluate(() => window.scrollTo(0, Math.min(600, document.documentElement.scrollHeight)));
  await page.waitForTimeout(200);
  rec.scrollToWhileOpen = await page.evaluate(() => window.scrollY);
  rec.wheelScrolledBackground = rec.scrollWheelWhileOpen.after !== rec.scrollWheelWhileOpen.before || rec.scrollToWhileOpen !== rec.dialogOpen.scrollY;
  await page.keyboard.press('Escape');
  await page.getByTestId('confirm-dialog').waitFor({ state: 'hidden' }).catch(() => {});
  await page.waitForTimeout(400);
  rec.dialogClosed = await page.evaluate(() => ({
    scrollLockedAttr: document.body.getAttribute('data-scroll-locked'),
    bodyOverflow: getComputedStyle(document.body).overflow,
    scrollY: window.scrollY,
  }));
  results.browsers[name] = { ...rec, version: browser.version() };
  await browser.close();
}
fs.writeFileSync(OUT, JSON.stringify(results, null, 2) + '\n', 'utf8');
console.log(JSON.stringify(results, null, 2));
