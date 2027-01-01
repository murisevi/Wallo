/**
 * What the app asks the banks when the user reloads, opens or uses it. After npm run build,
 * with Playwright and its browsers installed:
 *   node tests/sync/reload.mjs [firefox|webkit|chromium ...]
 * The pages come from "next start" on a free port. The answers are synthetic: no backend or
 * bank is required.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { readdirSync, readFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { join } from 'node:path';

const playwright = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const names = process.argv.length > 2 ? process.argv.slice(2) : ['firefox', 'webkit', 'chromium'];

/** Only the router of Next may reload the page: see src/lib/reload.ts. */
function checkReloadsByCode() {
  const found = readdirSync('.next/static', { recursive: true })
    .filter((file) => file.endsWith('.js'))
    .flatMap((file) => readFileSync(join('.next/static', file), 'utf8').match(/.{0,40}\blocation\.reload\(/g) ?? []);
  assert.equal(found.length, 1, found.join('\n'));
  assert.match(found[0], /__NA\)/);
}

async function startApp() {
  const port = await new Promise((resolve) => {
    const probe = createServer().listen(0, '127.0.0.1', () => {
      const { port: free } = probe.address();
      probe.close(() => resolve(free));
    });
  });
  const server = spawn('node_modules/.bin/next', ['start', '-H', '127.0.0.1', '-p', String(port)], {
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  await new Promise((resolve, reject) => {
    server.stdout.on('data', (text) => String(text).includes('Ready') && resolve());
    server.on('exit', () => reject(new Error('next start has ended')));
  });
  return { url: `http://127.0.0.1:${port}`, stop: () => server.kill() };
}

const MONEY = { currency: 'EUR', unconverted_currencies: [] };
const CATEGORY = { id: 'c1', name: 'Ocio', display_name: 'Ocio', icon: '🎭', color: '#888888', is_system: true };
const budget = (index) => ({
  id: `b${index}`, category_id: `x${index}`, category_name: `Categoría ${index}`, category_icon: '🏠',
  amount_limit: '100.00', amount_spent: '40.00', percentage: 40, month: 1, year: 2026,
});
const ANSWERS = {
  '/auth/me': { id: 'u', name: 'Ana', email: 'ana@example.com', currency: 'EUR' },
  '/auth/profile': { id: 'u', full_name: 'Ana', email: 'ana@example.com', currency: 'EUR', timezone: '' },
  '/auth/sessions': [],
  '/dashboard/': {
    ...MONEY, total_balance: '1', available_balance: '1', net_worth: '1', reserved_for_goals: '0',
    savings: [], recent_transactions: [], upcoming_charges: [],
    accounts: [{ id: 'a', bank_name: 'Demo', currency: 'EUR', balance: '1', iban: null }],
  },
  '/budgets/': {
    ...MONEY, month: 1, year: 2026, total_limit: '1200.00', total_spent: '480.00', percentage: 40,
    total_available: '720.00', status: 'DENTRO DEL LÍMITE', comparison_message: '', pending_count: 0,
    budgets: Array.from({ length: 12 }, (_, index) => budget(index)),
  },
  '/budgets/categories': [CATEGORY],
  '/categories/': [CATEGORY],
  '/banking/connections/closures': [],
  '/investments/connection': null,
  '/investments/sync/automatic': null,
};

/** A page with the session open. `asked` are the requests, and `answers` can be changed. */
async function newPage(browser, url, options) {
  const context = await browser.newContext({ viewport: { width: 390, height: 780 }, ...options });
  await context.addInitScript(() => {
    if (!localStorage.getItem('access_token')) localStorage.setItem('access_token', 'test');
  });
  const page = await context.newPage();
  const app = { page, url, asked: [], isSyncing: false, sync: () => ({ json: { updated: false } }) };
  await page.route('http://localhost:8000/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, '');
    const headers = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*, authorization, content-type' };
    if (request.method() === 'OPTIONS') return route.fulfill({ headers });
    app.asked.push(path);
    if (path === '/banking/connections') {
      const now = new Date().toISOString();
      return route.fulfill({ headers, json: [{
        id: 'a', bank_name: 'Demo', bank_country: 'ES', status: 'active', accounts_count: 1,
        last_synced_at: now, last_success_at: now, is_syncing: app.isSyncing,
        session_valid_until: null, sync_error: null, created_at: now,
      }] });
    }
    if (path.startsWith('/banking/sync')) {
      const answer = await app.sync();
      return answer ? route.fulfill({ headers, ...answer }) : route.abort();
    }
    const json = ANSWERS[path];
    return json === undefined ? route.fulfill({ headers, status: 404, json: {} }) : route.fulfill({ headers, json });
  });
  return app;
}

const syncs = ({ asked }) => asked.filter((path) => path.includes('/sync')).sort();
const AUTOMATIC = ['/banking/sync/automatic', '/investments/sync/automatic'];
const LOGIN = ['/banking/sync/login', '/investments/sync/automatic'];
const RELOAD = ['/banking/sync/reload', '/investments/sync/automatic'];

async function until(condition, what) {
  for (let tries = 0; tries < 100; tries++) {
    if (await condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.fail(what);
}

/** Everything asked since the last time, and nothing else a moment later. */
async function expectSyncs(app, expected, what) {
  await until(() => syncs(app).length >= expected.length, what);
  await app.page.waitForTimeout(500);
  assert.deepEqual(syncs(app), expected, what);
  app.asked.length = 0;
}

/** Answer when the test says so. */
function hold(app) {
  let answer;
  const held = new Promise((resolve) => (answer = resolve));
  app.sync = () => held;
  return (value) => {
    app.sync = () => ({ json: { updated: false } });
    answer(value);
  };
}

async function whatEachVisitAsks(browser, url) {
  const app = await newPage(browser, url);
  const { page } = app;
  const heading = (name) => page.getByRole('heading', { name }).first().waitFor();

  await page.goto(`${url}/dashboard`);
  await heading('Hola, Ana');
  await expectSyncs(app, AUTOMATIC, 'opening');
  await page.reload();
  await expectSyncs(app, RELOAD, 'reloading');
  await page.getByRole('link', { name: 'Presupuestos' }).last().click();
  await page.waitForURL('**/budgets');
  await expectSyncs(app, [], 'another section');
  await page.goBack();
  await page.waitForURL('**/dashboard');
  await expectSyncs(app, [], 'going back');

  await page.goto(`${url}/connect/callback?code=x&state=unknown-state-0000`);
  await expectSyncs(app, [], 'coming back from the bank');
  await page.goto(`${url}/dashboard`);
  await expectSyncs(app, AUTOMATIC, 'opening again');

  // An entry of the history that Next did not write: it reloads the page to go back to it.
  const goBackToForeignEntry = async (search) => {
    await page.evaluate((url) => {
      History.prototype.pushState.call(history, { other: 1 }, '', url);
      History.prototype.pushState.call(history, { __NA: true }, '', '/dashboard?later');
      history.back();
    }, `/dashboard${search}`);
    await page.waitForFunction((expected) => performance.getEntriesByType('navigation')[0].type === 'reload' && location.search === expected, search);
  };
  await goBackToForeignEntry('?x=1');
  await expectSyncs(app, AUTOMATIC, 'reloaded by Next');
  await page.reload();
  await expectSyncs(app, RELOAD, 'reloading after that');

  // The same with the storage full, which can still be read and deleted.
  await page.evaluate(() => {
    for (let size = 2 ** 24; size >= 1; size = Math.floor(size / 2)) {
      try {
        for (let n = 0; ; n++) sessionStorage.setItem(`full-${size}-${n}`, 'x'.repeat(size));
      } catch { /* A smaller one may fit. */ }
    }
  });
  await goBackToForeignEntry('?x=3');
  await expectSyncs(app, AUTOMATIC, 'reloaded by Next with the storage full');
  await page.evaluate(() => sessionStorage.clear());
  await page.reload();
  await expectSyncs(app, AUTOMATIC, 'reloading without knowing who does it');
  await page.reload();
  await expectSyncs(app, RELOAD, 'reloading when there is room again');

  await page.evaluate(() => window.location.assign(window.location.href));
  await expectSyncs(app, AUTOMATIC, 'the code opens the same address');

  // The browser kept the page and brings it back, more than 5 minutes later.
  const comeBack = (minutes) => page.evaluate((ms) => {
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
    const now = Date.now();
    Date.now = () => now + ms;
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  }, minutes * 60_000);
  await comeBack(4);
  await expectSyncs(app, [], 'coming back soon');
  await comeBack(2);
  await expectSyncs(app, AUTOMATIC, 'coming back later');
  await page.context().close();
}

/** The user signs in, and may leave before the private area is ready. */
async function signingIn(browser, url) {
  const app = await newPage(browser, url);
  const { page } = app;
  const signIn = async () => {
    const isOut = (route) => route.fulfill({ headers: { 'Access-Control-Allow-Origin': '*' }, status: 401, json: {} });
    await page.route('**/api/v1/auth/me', isOut);
    await page.goto(`${url}/dashboard`);
    await page.waitForURL('**/login');
    await page.unroute('**/api/v1/auth/me', isOut);
    app.asked.length = 0;
    await page.getByLabel(/correo/i).fill('ana@example.com');
    await page.getByLabel('Contraseña', { exact: true }).fill('a long password');
    return () => page.getByRole('button', { name: /iniciar sesión|entrar/i }).click();
  };
  const show = (minutes) => page.evaluate((ms) => {
    const now = Date.now();
    Date.now = () => now + ms;
    Object.defineProperty(document, 'hidden', { value: false, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  }, minutes * 60_000);
  const hide = () => page.evaluate(() => Object.defineProperty(document, 'hidden', { value: true, configurable: true }));
  let answerLogin = null;
  await page.route('**/api/v1/auth/login', async (route) => {
    const headers = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*, authorization, content-type' };
    if (route.request().method() === 'OPTIONS') return route.fulfill({ headers });
    await answerLogin;
    return route.fulfill({ headers, json: { access_token: `token-${Date.now()}`, token_type: 'bearer', user: { id: 'u', name: 'Ana', email: 'ana@example.com', currency: 'EUR' } } });
  });

  let submit = await signIn();
  await submit();
  await expectSyncs(app, LOGIN, 'signing in');

  for (const [minutes, expected] of [[0, LOGIN], [60, AUTOMATIC]]) {
    submit = await signIn();
    await hide();
    await submit();
    await page.waitForURL('**/dashboard');
    await expectSyncs(app, [], 'signing in and leaving');
    await show(minutes);
    await expectSyncs(app, expected, `coming back ${minutes} minutes after signing in`);
  }

  // The phone was locked before the answer arrived.
  submit = await signIn();
  let arrive;
  answerLogin = new Promise((resolve) => (arrive = resolve));
  await submit();
  await show(60);
  arrive();
  await page.waitForURL('**/dashboard');
  await expectSyncs(app, AUTOMATIC, 'an answer that arrives an hour later');
  await page.context().close();
}

async function whatIsOnScreenMeanwhile(browser, url) {
  const app = await newPage(browser, url);
  const { page } = app;
  const announced = page.getByText('Actualizando con tus bancos…');
  const button = page.getByRole('button', { name: 'Actualiz' });

  // A budget half written, and the page scrolled, when the new data arrives.
  await page.goto(`${url}/budgets`);
  await page.getByRole('button', { name: 'Nuevo presupuesto' }).waitFor();
  let answer = hold(app);
  await page.reload();
  await announced.waitFor();
  const add = page.getByRole('button', { name: 'Nuevo presupuesto' });
  await add.click();
  await page.getByLabel('Límite mensual').fill('123.45');
  await page.evaluate(() => window.scrollTo(0, 200));
  const before = await page.evaluate(() => [scrollY, document.documentElement.scrollHeight]);
  assert.ok(before[0] > 0);
  app.asked.length = 0;
  answer({ json: { updated: true } });
  await announced.waitFor({ state: 'hidden' });
  await until(() => app.asked.includes('/budgets/'), 'the new budgets are read');
  await page.waitForTimeout(300);
  assert.equal(await page.getByLabel('Límite mensual').inputValue(), '123.45');
  assert.deepEqual(await page.evaluate(() => [scrollY, document.documentElement.scrollHeight]), before);

  // In Inicio the button says it, and it can only be pressed when this tab is not waiting.
  answer = hold(app);
  await page.goto(`${url}/dashboard`);
  await button.filter({ hasText: 'Actualizando…' }).waitFor();
  assert.equal(await announced.count(), 0);
  assert.ok(await button.isDisabled());

  // The answer is lost, but the server goes on. The bank is not asked again.
  app.asked.length = 0;
  app.isSyncing = true;
  answer(null);
  await page.waitForFunction(() => {
    const it = [...document.querySelectorAll('button')].find((one) => one.textContent === 'Actualizando…');
    return it && !it.disabled;
  });
  assert.equal(await page.getByText('No se pudieron actualizar').count(), 0);
  assert.ok(!app.asked.includes('/dashboard/'));
  app.isSyncing = false;
  await button.filter({ hasText: /^Actualizar$/ }).waitFor();
  await until(() => app.asked.includes('/dashboard/'), 'the new data is read');
  await page.waitForTimeout(500);
  assert.equal(app.asked.filter((path) => path === '/dashboard/').length, 1);
  assert.deepEqual(syncs(app).filter((path) => path.startsWith('/banking')), []);

  await page.goto(`${url}/settings`);
  await page.getByText('Al recargar Wallo pides a tus bancos').waitFor();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.context().close();
}

/**
 * A finger that goes down by `dy`, through the points of `via`. Made by hand: no driver can
 * touch in every browser.
 */
function drag(page, { on = 'h1', dx = 0, dy = 120, via = [], fingers = 1 } = {}) {
  return page.evaluate(([selector, x, y, points, count]) => {
    const target = document.querySelector(selector);
    const touch = (type, name, touches) =>
      target.dispatchEvent(Object.assign(new Event(type, { bubbles: true }), { [name]: touches }));
    const start = { clientX: 150, clientY: 200 };
    for (let finger = 1; finger <= count; finger++) touch('touchstart', 'touches', Array(finger).fill(start));
    for (const [right, down] of points) touch('touchmove', 'touches', [{ clientX: 150 + right, clientY: 200 + down }]);
    touch('touchend', 'changedTouches', [{ clientX: 150 + x, clientY: 200 + y }]);
  }, [on, dx, dy, via, fingers]);
}

async function pullingDown(browser, url) {
  const app = await newPage(browser, url);
  const { page } = app;
  await page.goto(`${url}/budgets`);
  await expectSyncs(app, AUTOMATIC, 'opening');
  await drag(page);
  await expectSyncs(app, [], 'pulling in a browser, which has its own gesture');

  await page.addInitScript(() => Object.defineProperty(navigator, 'standalone', { value: true }));
  await page.goto(`${url}/budgets?installed`);
  await page.getByRole('button', { name: 'Nuevo presupuesto' }).waitFor();
  await expectSyncs(app, AUTOMATIC, 'opening the installed app');
  await drag(page, { via: [[2, 30], [4, 90]] });
  await expectSyncs(app, RELOAD, 'pulling');
  await drag(page, { dy: 60 });
  await drag(page, { dy: -120 });
  await drag(page, { dx: 90 });
  await drag(page, { dx: 8, dy: 80, via: [[190, 0]] });
  await drag(page, { fingers: 2 });
  await expectSyncs(app, [], 'other gestures');

  const answer = hold(app);
  await drag(page);
  await drag(page);
  answer({ json: { updated: true } });
  await expectSyncs(app, RELOAD, 'pulling again while it updates');

  await page.evaluate(() => window.scrollTo(0, 100));
  await drag(page);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.evaluate(() => {
    const list = document.querySelector('main').appendChild(document.createElement('div'));
    list.id = 'own-scroll';
    list.style.cssText = 'height: 50px; overflow-y: auto';
    list.append(Object.assign(document.createElement('p'), { style: 'height: 500px' }));
    const chart = document.querySelector('main').appendChild(document.createElement('div'));
    chart.className = 'recharts-wrapper';
    chart.append(document.createElement('svg'));
  });
  await drag(page, { on: '#own-scroll p' });
  await drag(page, { on: '.recharts-wrapper svg' });
  await page.getByRole('button', { name: 'Nuevo presupuesto' }).click();
  await drag(page, { on: 'dialog h2' });
  await expectSyncs(app, [], 'away from the top, in a list, in a chart and in a dialog');
  await page.context().close();
}

checkReloadsByCode();
const app = await startApp();
try {
  const results = await Promise.allSettled(names.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      await Promise.all([whatEachVisitAsks, signingIn, whatIsOnScreenMeanwhile, pullingDown].map((test) => test(browser, app.url)));
    } finally {
      await browser.close();
    }
  }));
  for (const [index, { status, reason }] of results.entries()) {
    console.log(names[index], status === 'fulfilled' ? 'ok' : reason);
    if (status !== 'fulfilled') process.exitCode = 1;
  }
} finally {
  app.stop();
}
