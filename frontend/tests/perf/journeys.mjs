/**
 * Time every section in a real Chrome, and check that a user never sees another's data.
 *
 *   npm install --no-save playwright          (not a dependency of the project)
 *   node tests/perf/journeys.mjs https://localhost:3000 [desktop|mobile] [rounds]
 *
 * It signs in with the synthetic users of Backend/scripts/perf/seed.py, so point it at a
 * server that uses that database. It reads and navigates, but changes nothing.
 *
 * Columns: time until the section shows its data, time until the screen first reacts,
 * API requests (and repeated ones), JavaScript downloaded, and the page's LCP, CLS and
 * worst INP up to that moment.
 */
import { chromium } from 'playwright';

const [base = 'https://localhost:3000', profile = 'desktop', rounds = '3'] =
  process.argv.slice(2);
const FIRST_USER = 'perf-a@example.com';
const SECOND_USER = 'perf-b@example.com';
const PASSWORD = 'perf-password';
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
const MBPS = 125_000;
// Between two steps, so that the animation of a chart does not count in the next one.
const PAUSE_MS = 1_000;

/** Runs in the page, before its own code. */
function instrument() {
  const vitals = { lcp: 0, cls: 0, inp: 0 };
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
      if (entry.interactionId) vitals.inp = Math.max(vitals.inp, entry.duration);
    },
    { durationThreshold: 16 },
  );

  const BUSY = '.animate-pulse, .animate-spin, [aria-busy="true"]';
  const isVisible = (element) => {
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.top < innerHeight && box.bottom > 0;
  };

  /** Resolves once `path` shows content other than `previous` and nothing is loading. */
  window.__settled = (path, previous) =>
    new Promise((resolve) => {
      const start = performance.now();
      let feedback = null;
      const check = () => {
        const elapsed = performance.now() - start;
        const main = document.querySelector('main');
        const text = main?.innerText ?? '';
        const busy = [...(main?.querySelectorAll(BUSY) ?? [])];
        const changed = text !== previous;
        if (feedback === null && (changed || busy.length > 0)) feedback = elapsed;
        const arrived = path === null || location.pathname === path;
        const done = arrived && changed && text.length > 60 && !busy.some(isVisible);
        if (done || elapsed > 15_000) resolve({ ms: done ? elapsed : NaN, feedback });
        else requestAnimationFrame(check);
      };
      check();
    });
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

  const traffic = { api: [], scriptBytes: 0 };
  const scripts = new Set();
  cdp.on('Network.responseReceived', ({ requestId, type }) => {
    if (type === 'Script') scripts.add(requestId);
  });
  cdp.on('Network.loadingFinished', ({ requestId, encodedDataLength }) => {
    if (scripts.has(requestId)) traffic.scriptBytes += encodedDataLength;
  });
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.startsWith('/api/')) {
      traffic.api.push(`${request.method()} ${request.url()}`);
    }
  });
  return { page, traffic };
}

const results = new Map();

async function measure({ page, traffic }, name, action, path = null) {
  await page.waitForTimeout(PAUSE_MS);
  traffic.api = [];
  traffic.scriptBytes = 0;
  const previous = await page.evaluate(
    () => document.querySelector('main')?.innerText ?? '',
  );
  const settled = page.evaluate(
    ([target, text]) => window.__settled(target, text),
    [path, previous],
  );
  await action();
  const timing = await settled;
  await page.waitForLoadState('networkidle');
  const vitals = await page.evaluate(() => window.__vitals);
  const sample = {
    ...timing,
    api: traffic.api.length,
    repeated: traffic.api.length - new Set(traffic.api).size,
    jsKB: traffic.scriptBytes / 1024,
    ...vitals,
  };
  results.set(name, [...(results.get(name) ?? []), sample]);
}

async function signIn(page, email) {
  await page.fill('#email', email);
  await page.fill('#password', PASSWORD);
}

const menuLink = (page, path) => page.locator(`header a[href="${path}"]:visible`).first();

async function runRound(browser) {
  const session = await openPage(browser);
  const { page } = session;
  await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
  await signIn(page, FIRST_USER);
  await measure(session, 'login', () => page.click('button[type=submit]'), '/dashboard');
  for (const visit of ['first', 'again']) {
    for (const section of SECTIONS) {
      const path = `/${section}`;
      await measure(
        session,
        `${section} (${visit})`,
        () => menuLink(page, path).click(),
        path,
      );
    }
  }
  await menuLink(page, '/investments').click();
  for (const tab of INVESTMENT_TABS) {
    const button = page.getByRole('tab', { name: tab });
    await measure(session, `investments: ${tab}`, () => button.click());
  }
  await menuLink(page, '/reports').click();
  await page.waitForLoadState('networkidle');
  for (const period of ['Mes', 'Año']) {
    const button = page.locator('main').getByRole('button', { name: period, exact: true });
    await measure(session, `reports: ${period}`, () => button.click());
  }
  await page.context().close();
}

/** Signs in as a second user in the tab of the first one, with the network slowed down. */
async function checkIsolation(browser) {
  const { page } = await openPage(browser);
  await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
  await signIn(page, FIRST_USER);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
  const balance = page.locator('main').getByText(/^[\d.]+,\d{2}\s€$/).first();
  const own = await balance.innerText();

  await page.click('button[title="Cerrar sesión"]');
  await page.waitForURL('**/login');
  await signIn(page, SECOND_USER);
  await page.evaluate((secret) => {
    window.__leaks = 0;
    const check = () => {
      if (document.querySelector('main')?.innerText.includes(secret)) window.__leaks += 1;
      requestAnimationFrame(check);
    };
    check();
  }, own);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard');
  await page.waitForLoadState('networkidle');
  const leaks = await page.evaluate(() => window.__leaks);
  await page.context().close();
  return leaks;
}

const median = (values) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

const browser = await chromium.launch({ channel: 'chrome' });
try {
  for (let round = 0; round < Number(rounds); round += 1) await runRound(browser);
  const table = {};
  for (const [name, samples] of results) {
    const row = {};
    for (const key of Object.keys(samples[0])) {
      row[key] = Number(median(samples.map((sample) => sample[key])).toFixed(key === 'cls' ? 3 : 0));
    }
    table[name] = row;
  }
  console.table(table);
  const leaks = await checkIsolation(browser);
  console.log(`Frames that showed the first user's balance to the second: ${leaks}`);
  if (leaks > 0) process.exitCode = 1;
} finally {
  await browser.close();
}
