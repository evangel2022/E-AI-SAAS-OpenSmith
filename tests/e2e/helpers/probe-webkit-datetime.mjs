// One-off diagnostic: WebKit custom datetime-local range filter behaviour.
import { webkit, firefox, chromium } from 'playwright';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..', '..');
const creds = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'admin-creds.json'), 'utf8'));
const fixture = JSON.parse(fs.readFileSync(path.join(ROOT, 'artifacts', 'qa', 'ui-fixture.json'), 'utf8'));
const engines = [['chromium', chromium, { channel: 'chrome' }], ['firefox', firefox, {}], ['webkit', webkit, {}]];
const out = { captured_at: new Date().toISOString(), browsers: {} };
for (const [name, launcher, opts] of engines) {
  const browser = await launcher.launch({ headless: true, ...opts });
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 960 } })).newPage();
  const rec = { requests: [] };
  page.on('request', (r) => {
    if (r.url().includes('/api/v1/traces?')) rec.requests.push(r.url().replace('http://127.0.0.1:18080', ''));
  });
  await page.goto('http://127.0.0.1:18080/login');
  await page.getByTestId('login-email').fill(creds.email);
  await page.getByTestId('login-password').fill(creds.password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => u.pathname === '/');
  await page.evaluate((id) => localStorage.setItem('opensmith.project', id), fixture.project_id);
  await page.goto('http://127.0.0.1:18080/traces');
  await page.getByTestId('trace-row').first().waitFor({ state: 'visible', timeout: 30000 });
  await page.getByTestId('filter-range').selectOption('custom');
  await page.getByTestId('filter-from').waitFor({ state: 'visible', timeout: 10000 });
  rec.before = await page.getByTestId('filter-from').evaluate((el) => ({ tag: el.tagName, type: el.type, value: el.value, outer: el.outerHTML.slice(0, 300) }));
  try {
    await page.getByTestId('filter-from').fill('2035-01-01T00:00');
    rec.fillFrom = 'ok';
  } catch (e) {
    rec.fillFrom = String(e).slice(0, 300);
  }
  try {
    await page.getByTestId('filter-to').fill('2035-01-02T00:00');
    rec.fillTo = 'ok';
  } catch (e) {
    rec.fillTo = String(e).slice(0, 300);
  }
  await page.waitForTimeout(1500);
  rec.after = await page.getByTestId('filter-from').evaluate((el) => ({ value: el.value, valueAsNumber: el.valueAsNumber }));
  rec.toAfter = await page.getByTestId('filter-to').evaluate((el) => ({ value: el.value, valueAsNumber: el.valueAsNumber }));
  rec.url = page.url().replace('http://127.0.0.1:18080', '');
  rec.total = await page.getByTestId('trace-total').innerText().catch(() => null);
  // Try React-native setter + input event as an alternative input path
  if (rec.total !== '0 traces') {
    rec.alt = await page.getByTestId('filter-from').evaluate((el) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
      setter?.call(el, '2035-01-01T00:00');
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return { value: el.value, valueAsNumber: el.valueAsNumber };
    });
    await page.waitForTimeout(1500);
    rec.urlAlt = page.url().replace('http://127.0.0.1:18080', '');
    rec.totalAlt = await page.getByTestId('trace-total').innerText().catch(() => null);
    rec.afterAlt = await page.getByTestId('filter-from').evaluate((el) => ({ value: el.value, valueAsNumber: el.valueAsNumber }));
  }
  out.browsers[name] = rec;
  await browser.close();
}
fs.writeFileSync(path.join(ROOT, 'artifacts', 'v0.1.1', 'browser', 'preliminary', 'datetime-probe.json'), JSON.stringify(out, null, 2) + '\n', 'utf8');
console.log(JSON.stringify(out, null, 2));
