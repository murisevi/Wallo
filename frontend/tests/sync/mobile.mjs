/**
 * After npm run build, with Playwright and its Firefox installed:
 *   node tests/sync/mobile.mjs
 * Only local build files and synthetic answers. No app server or bank required.
 */
import assert from 'node:assert/strict';
import { join } from 'node:path';

const { firefox } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const browser = await firefox.launch();
try {
  const page = await browser.newPage({ viewport: { width: 320, height: 640 } });
  await page.addInitScript(() => localStorage.setItem('access_token', 'test-session'));
  const dashboard = {
    currency: 'EUR', unconverted_currencies: [], total_balance: '1', available_balance: '1', net_worth: '1',
    reserved_for_goals: '0', savings: [], recent_transactions: [], upcoming_charges: [],
    accounts: [{ id: 'a', bank_name: 'Demo', currency: 'EUR', balance: '1', iban: null }],
  };
  const ago = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();
  const bank = (bank_name, values) => ({
    id: bank_name, bank_name, status: 'active', last_synced_at: ago(0), last_success_at: ago(0),
    is_syncing: false, session_valid_until: null, sync_error: null, ...values,
  });
  let connections = [bank('Demo')];
  let fail = true;
  await page.route('**/*', (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/dashboard') return route.fulfill({ path: '.next/server/app/dashboard.html' });
    if (pathname.startsWith('/_next/static/')) {
      return route.fulfill({ path: join('.next', pathname.slice('/_next/'.length)) });
    }
    const headers = { 'Access-Control-Allow-Origin': '*' };
    if (route.request().method() === 'OPTIONS') {
      return route.fulfill({ headers: { ...headers, 'Access-Control-Allow-Headers': 'authorization' } });
    }
    const json = (body) => route.fulfill({ headers, json: body });
    switch (pathname.replace(/^\/api\/v1/, '')) {
      case '/auth/me': return json({ id: 'user', name: 'Maximiliano', currency: 'EUR' });
      case '/dashboard/': return json(dashboard);
      case '/banking/connections': return json(connections);
      case '/banking/sync/automatic': return json({ updated: false });
      case '/investments/sync/automatic': return json(null);
      case '/banking/sync': return route.fulfill({ headers, status: fail ? 503 : 204 });
      default: return route.abort();
    }
  });

  await page.goto('http://localhost:8000/dashboard');
  const update = page.getByRole('button', { name: /Actualizar$/ });
  await update.click();
  const alert = page.getByRole('alert').filter({ hasText: 'actualizar tus bancos' });
  await alert.waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.locator('header').getByText('Hola, Maximiliano').waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const box = await alert.boundingBox();
  assert.ok(box && box.x >= 0 && box.x + box.width <= 320);
  fail = false;
  await update.click();
  await alert.waitFor({ state: 'hidden' });

  // The banks that failed are named, in the only line that dates the figures.
  await page.setViewportSize({ width: 390, height: 844 });
  const failed = { sync_error: 'failed', last_success_at: ago(185) };
  for (const [banks, line] of [
    [
      [bank('Demo'), bank('Banco Santander', failed), bank('Danske Bank Danmark', failed)],
      'Actualizado hace un momento, salvo Banco Santander y Danske Bank Danmark',
    ],
    [[bank('Demo', failed)], 'Última actualización completa: hace 3 h'],
    [[bank('Demo', { last_success_at: null })], 'Sin actualización completa todavía'],
  ]) {
    connections = banks;
    await page.reload();
    await page.getByText(line, { exact: true }).filter({ visible: true }).waitFor();
    const dates = page.getByText(/^(Actualizado|Última actualización|Sin actualización)/).filter({ visible: true });
    assert.equal(await dates.count(), 1);
    const notices = page.getByRole('status').filter({ hasText: 'No hemos podido actualizar' });
    assert.equal(await notices.count(), banks.filter((one) => one.sync_error).length);
    for (const notice of await notices.all()) {
      assert.match(await notice.innerText(), /Los últimos completos son de hace 3 h\./);
    }
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
} finally {
  await browser.close();
}
