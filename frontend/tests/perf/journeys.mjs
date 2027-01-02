/**
 * Time every section in a real Chrome, and check that a user never sees another's data.
 *
 *   npm install --no-save playwright          (not a dependency of the project)
 *   node tests/perf/journeys.mjs https://localhost:3000 [options]
 *
 *   --profile=desktop|mobile   desktop by default
 *   --rounds=3                 20 to compare two versions (each round signs in again,
 *                              so raise AUTH_RATE_LIMIT_MAX_ATTEMPTS on the disposable
 *                              lab server for 20-round runs; never disable it in prod)
 *   --json=FILE                also save every sample, to compare distributions
 *   --disconnect               also disconnect a bank of the second user, which CHANGES
 *                              the database: seed it again afterwards
 *   PERF_BROWSER=chromium      the one that Playwright downloads, where there is no Chrome
 *
 * It signs in with the synthetic users of Backend/scripts/perf/seed.py, so point it at a
 * server that uses that database. Without --disconnect it changes none of its data.
 *
 * Columns: time until the section shows its data and time until the screen first reacts
 * (median, p75 and p95), API requests (and repeated ones), JavaScript downloaded, and the
 * page's LCP, CLS and slowest interaction up to that moment. The last one is a laboratory
 * figure of a few scripted clicks: it is not the INP that real users would have.
 *
 * It ends with an error if an action never shows its data, the API answers with an error
 * or a check fails.
 */
import { writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import { chromium } from 'playwright';
import { countRepeated, summarize } from './stats.mjs';

const { values: options, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    profile: { type: 'string', default: 'desktop' },
    rounds: { type: 'string', default: '3' },
    json: { type: 'string' },
    disconnect: { type: 'boolean', default: false },
  },
});
const [base = 'https://localhost:3000'] = positionals;
const profile = options.profile;
const rounds = Number(options.rounds);
const FIRST_USER = 'perf-a@example.com';
const SECOND_USER = 'perf-b@example.com';
const PASSWORD = 'perf-password';
const SEARCH = 'mercadona';
const SECTIONS = ['transactions', 'budgets', 'goals', 'investments', 'reports', 'settings'];
const INVESTMENT_TABS = ['Rendimiento', 'Cartera', 'Ingresos', 'Actividad'];

const PROFILES = {
  desktop: {
    context: { viewport: { width: 1440, height: 900 } },
    network: { latency: 20, down: 50, up: 20 },
    cpuSlowdown: 1,
  },
  mobile: {
    context: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
    network: { latency: 75, down: 9, up: 3 },
    cpuSlowdown: 4,
  },
};
const settings = PROFILES[profile];
if (!settings || !Number.isInteger(rounds) || rounds < 1) {
  throw new Error('Usage: journeys.mjs URL [--profile=desktop|mobile] [--rounds=N]');
}
const MBPS = 125_000;
// Between two steps, so that the animation of a chart does not count in the next one.
const PAUSE_MS = 500;
const QUIET_MS = 500;
const LIMIT_MS = 15_000;

/** Runs in the page, before its own code. */
function instrument() {
  const vitals = { lcp: 0, cls: 0, interaction: 0 };
  window.__vitals = vitals;
  const observe = (type, onEntry, options = {}) =>
    new PerformanceObserver((list) => list.getEntries().forEach(onEntry)).observe({
      type,
      buffered: true,
      ...options,
    });
  observe('largest-contentful-paint', (entry) => {
    vitals.lcp = entry.startTime;
  });
  observe('layout-shift', (entry) => {
    if (!entry.hadRecentInput) vitals.cls += entry.value;
  });
  observe(
    'event',
    (entry) => {
      if (entry.interactionId) {
        vitals.interaction = Math.max(vitals.interaction, entry.duration);
      }
    },
    { durationThreshold: 16 },
  );

  const BUSY = '.animate-pulse, .animate-spin, [aria-busy="true"]';
  const isVisible = (element) => {
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.top < innerHeight && box.bottom > 0;
  };

  /** What there is to read. The pages without a session have no <main>. */
  const screen = () => document.querySelector('main') ?? document.body;
  window.__text = () => screen()?.innerText ?? '';

  /** Resolves once `path` shows content other than `previous` and nothing is loading. */
  window.__settled = (path, previous, limit) =>
    new Promise((resolve) => {
      const start = performance.now();
      // Some pages keep one further down, for what has not been scrolled to yet.
      const alreadyBusy = new Set(document.querySelectorAll(BUSY));
      let feedback = null;
      const check = () => {
        const elapsed = performance.now() - start;
        const text = window.__text();
        const busy = [...screen().querySelectorAll(BUSY)];
        const changed = text !== previous;
        const reacted = changed || busy.some((element) => !alreadyBusy.has(element));
        if (feedback === null && reacted) feedback = elapsed;
        const arrived = path === null || location.pathname === path;
        const done = arrived && changed && text.length > 60 && !busy.some(isVisible);
        if (done || elapsed > limit) resolve({ ms: done ? elapsed : null, feedback });
        else requestAnimationFrame(check);
      };
      check();
    });
}

/** Everything that has gone wrong. Never with data: these are paths and names of checks. */
const problems = [];

function check(name, passed) {
  console.log(`${passed ? 'ok  ' : 'FAIL'} ${name}`);
  if (!passed) problems.push(name);
}

async function openPage(browser) {
  const context = await browser.newContext({ ...settings.context, ignoreHTTPSErrors: true });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  const { latency, down, up } = settings.network;
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', {
    offline: false,
    latency,
    downloadThroughput: down * MBPS,
    uploadThroughput: up * MBPS,
  });
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: settings.cpuSlowdown });
  await page.addInitScript(instrument);

  const traffic = { api: [], scriptBytes: 0, pending: new Set() };
  const scripts = new Set();
  cdp.on('Network.responseReceived', ({ requestId, type }) => {
    if (type === 'Script') scripts.add(requestId);
  });
  cdp.on('Network.loadingFinished', ({ requestId, encodedDataLength }) => {
    if (scripts.has(requestId)) traffic.scriptBytes += encodedDataLength;
  });
  page.on('requestfinished', (request) => traffic.pending.delete(request));
  page.on('requestfailed', (request) => traffic.pending.delete(request));
  page.on('request', (request) => {
    traffic.pending.add(request);
    if (!new URL(request.url()).pathname.startsWith('/api/')) return;
    traffic.api.push({ method: request.method(), url: request.url(), body: request.postData() });
  });
  page.on('response', (response) => {
    const { pathname } = new URL(response.url());
    if (!pathname.startsWith('/api/') || response.status() < 400) return;
    problems.push(`${response.request().method()} ${pathname} answered ${response.status()}`);
  });
  return { page, traffic };
}

/**
 * Wait until nothing has been requested for a while. Playwright's `networkidle` belongs to
 * the document: after the first time, it no longer waits when only the section changes.
 */
async function quiet({ page, traffic }) {
  const start = Date.now();
  let since = start;
  while (Date.now() - since < QUIET_MS) {
    if (Date.now() - start > LIMIT_MS) return void problems.push('the network never went quiet');
    await page.waitForTimeout(50);
    if (traffic.pending.size > 0) since = Date.now();
  }
}

const results = new Map();

async function measure(session, name, action, path = null) {
  const { page, traffic } = session;
  await page.waitForTimeout(PAUSE_MS);
  traffic.api = [];
  traffic.scriptBytes = 0;
  const previous = await page.evaluate(() => window.__text());
  const settled = page.evaluate(
    ([target, text, limit]) => window.__settled(target, text, limit),
    [path, previous, LIMIT_MS],
  );
  await action();
  const timing = await settled;
  await quiet(session);
  const vitals = await page.evaluate(() => window.__vitals);
  const sample = {
    ...timing,
    api: traffic.api.length,
    repeated: countRepeated(traffic.api),
    jsKB: traffic.scriptBytes / 1024,
    ...vitals,
  };
  results.set(name, [...(results.get(name) ?? []), sample]);
}

async function fillLogin(page, email) {
  await page.fill('#email', email);
  await page.fill('#password', PASSWORD);
}

const submit = (page) => page.click('button[type=submit]');

async function signIn(page, email) {
  await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
  await fillLogin(page, email);
  await submit(page);
  await page.waitForURL('**/dashboard');
}

const menuLink = (page, path) =>
  page.locator(`:is(header, nav, dialog) a[href="${path}"]:visible`).first();

/** On a phone, some sections are in "Más", which has to be open before measuring. */
async function reachLink(page, path) {
  const link = menuLink(page, path);
  if ((await link.count()) === 0) await page.getByRole('button', { name: 'Más', exact: true }).click();
  return link;
}

async function runRound(browser) {
  const session = await openPage(browser);
  const { page } = session;
  await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
  await fillLogin(page, FIRST_USER);
  await measure(session, 'login', () => submit(page), '/dashboard');
  for (const visit of ['first', 'again']) {
    for (const section of SECTIONS) {
      const path = `/${section}`;
      const link = await reachLink(page, path);
      await measure(
        session,
        `${section} (${visit})`,
        () => link.click(),
        path,
      );
    }
  }
  await menuLink(page, '/transactions').click();
  await quiet(session);
  const { traffic } = session;
  const search = page.getByPlaceholder(/^Comercio o concepto/);
  await search.fill(SEARCH);
  // The key does it on a computer and on a phone, where there is no button.
  await measure(session, 'transactions: search', () => search.press('Enter'));
  if (!traffic.api.some(({ url }) => url.endsWith('/transactions/search'))) {
    problems.push('the search did not reach the API');
  }
  if (traffic.api.some(({ url }) => url.toLowerCase().includes(SEARCH))) {
    problems.push('the text of the search was in an address');
  }
  await menuLink(page, '/investments').click();
  for (const tab of INVESTMENT_TABS) {
    const button = page.getByRole('tab', { name: tab });
    await measure(session, `investments: ${tab}`, () => button.click());
  }
  await menuLink(page, '/reports').click();
  await quiet(session);
  for (const period of ['Mes', 'Año']) {
    const button = page.locator('main').getByRole('button', { name: period, exact: true });
    await measure(session, `reports: ${period}`, () => button.click());
  }
  await measure(session, 'sign out', () => page.click('button[title="Cerrar sesión"]'), '/login');
  await page.context().close();
}

const firstBalance = (page) =>
  page.locator('main').getByText(/^[\d.]+,\d{2}\s€$/).first();

/** Count from now on the frames of the page in which any of the texts can be read. */
async function watchFor(page, texts) {
  await page.evaluate((secrets) => {
    window.__leaks = 0;
    const look = () => {
      const text = document.body.innerText;
      if (secrets.some((secret) => text.includes(secret))) window.__leaks += 1;
      requestAnimationFrame(look);
    };
    look();
  }, texts);
}

const leaksIn = (page) => page.evaluate(() => window.__leaks);

/**
 * Two tabs of one user, with the network slowed down. Signing out of one closes the other,
 * and a second user who signs in there never sees anything of the first.
 */
async function checkIsolation(browser) {
  const session = await openPage(browser);
  const { page } = session;
  await signIn(page, FIRST_USER);
  const own = await firstBalance(page).innerText();
  const other = await page.context().newPage();
  await other.goto(`${base}/dashboard`);
  await firstBalance(other).waitFor();

  await page.click('button[title="Cerrar sesión"]');
  await page.waitForURL('**/login');
  await other.waitForURL('**/login');
  check('signing out of one tab closes the other', true);

  await fillLogin(page, SECOND_USER);
  await watchFor(page, [own]);
  await watchFor(other, [own]);
  await submit(page);
  await page.waitForURL('**/dashboard');
  await firstBalance(page).waitFor();
  await quiet(session);
  // Otherwise the frames would prove nothing.
  check('the two users have different data', (await firstBalance(page).innerText()) !== own);
  const leaks = (await leaksIn(page)) + (await leaksIn(other));
  check(`frames that showed the first user's balance to the second: ${leaks}`, leaks === 0);
  await page.context().close();
}

/** Disconnects a bank with another tab open and the next section being prefetched. */
async function checkDisconnection(browser) {
  const session = await openPage(browser);
  const { page } = session;
  await signIn(page, SECOND_USER);
  const other = await page.context().newPage();
  await other.goto(`${base}/dashboard`);
  await firstBalance(other).waitFor();
  await (await reachLink(page, '/settings')).click();
  await quiet(session);

  const button = page.getByRole('button', { name: 'Desvincular', exact: true });
  const before = await button.count();
  if (before === 0) return check('there is a bank to disconnect: seed the database again', false);
  const staleBalance = await firstBalance(other).innerText();
  await button.first().click();
  await measure(session, 'settings: disconnect', async () => {
    // Asks for it before the disconnection. By hand: it is behind the dialog.
    await menuLink(page, '/dashboard').dispatchEvent('pointerdown');
    await button.last().click();
  });
  check('the bank is no longer among the connected ones', (await button.count()) === before - 1);

  await watchFor(page, [staleBalance]);
  await menuLink(page, '/dashboard').click();
  await firstBalance(page).waitFor();
  await quiet(session);
  check('the balance with the bank does not come back', (await leaksIn(page)) === 0);
  await other.waitForFunction(
    (stale) => {
      const text = document.querySelector('main')?.innerText ?? '';
      return text.includes('€') && !text.includes(stale);
    },
    staleBalance,
  );
  check('the other tab has dropped it too', true);
  await page.context().close();
}

const browser = await chromium.launch(
  process.env.PERF_BROWSER === 'chromium' ? {} : { channel: 'chrome' },
);
try {
  for (let round = 0; round < rounds; round += 1) await runRound(browser);
  await checkIsolation(browser);
  if (options.disconnect) await checkDisconnection(browser);

  const table = {};
  for (const [name, samples] of results) {
    table[name] = summarize(samples);
    if (table[name].unsettled > 0) problems.push(`"${name}" did not always show its data`);
  }
  console.table(table);
  if (options.json) {
    const samples = Object.fromEntries(results);
    writeFileSync(options.json, JSON.stringify({ profile, rounds, table, samples }, null, 2));
  }
} finally {
  await browser.close();
}
if (problems.length > 0) {
  console.error(`Problems:\n- ${[...new Set(problems)].join('\n- ')}`);
  process.exitCode = 1;
}
