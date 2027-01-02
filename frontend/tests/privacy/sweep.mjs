/**
 * Privacy sweep over the isolated demo app (`make demo`).
 *
 * Visits every section, tab, expanded transaction detail, modal and chart hover using the
 * synthetic demo user of Backend/scripts/seed_demo.py without changing any data.
 *
 *   npm install --no-save playwright          (not a dependency of the project)
 *   node tests/privacy/sweep.mjs https://localhost:3100 [options]
 *
 *   --profile=desktop|mobile   desktop by default (1440x900); mobile is 390x844
 *   --dump=FILE                save the visible text, SVG text, title and aria-label of
 *                              every visited screen so runs can be diffed before/after
 *   --hidden                   enable privacy mode and fail if any monetary amount, share
 *                              quantity or full IBAN remains visible in text, SVG, title,
 *                              aria-label, [data-amount] DOM or blurred amount inputs.
 *                              The names that the server sends get an amount and an IBAN
 *                              on their way here, as if the user had written them
 */
import { writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';

const playwrightModule = process.env.PLAYWRIGHT_MODULE || 'playwright';
const { chromium } = await import(playwrightModule);

const { values: options, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    profile: { type: 'string', default: 'desktop' },
    dump: { type: 'string' },
    hidden: { type: 'boolean', default: false },
  },
});

const [base = 'https://localhost:3100'] = positionals;
const DEMO_USER = 'demo-a@example.com';
const DEMO_PASSWORD = 'WalloDemoPass-Uno!2026';

const PROFILES = {
  desktop: { viewport: { width: 1440, height: 900 } },
  mobile: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
};

const contextOptions = PROFILES[options.profile];
if (!contextOptions) {
  throw new Error('Usage: sweep.mjs URL [--profile=desktop|mobile] [--dump=FILE] [--hidden]');
}

const AMOUNT_LEAK =
  /\d[\d.,]*\s?(?:€|US\$|£|\$|(?:EUR|DKK|USD|GBP|CHF|SEK|NOK)\b)|[€£$]\s?\d[\d.,]*/gi;
const IBAN_LEAK =
  /(?<![a-z0-9])[a-z]{2}\d{2}(?:(?=[a-z]*\d)[a-z0-9]{11,30}\b|(?: \d{4}){2,7}(?: \d{1,3}(?![\d.,]))?)/gi;
const QUANTITY_TIMES_LEAK = /\d[\d.,]*\s*×/g;

const snapshots = {};
const leaks = [];
const errors = [];

const busyLocator = (page) =>
  page.locator('main .animate-pulse:visible, main .animate-spin:visible, [aria-busy="true"]:visible');

async function waitQuiet(page, timeoutMs = 15_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const busyCount = await busyLocator(page).count();
    if (busyCount === 0) break;
    await page.waitForTimeout(100);
  }
  await page.waitForTimeout(350);
}

/** In capitals and not, before and after its currency, and with digits of another writing. */
const SAID = '49,90 € 125 DKK €79,90 １２３,４５ € DK0000000000000000 de Es0000000000000000004567';

/** Free texts as somebody could write them, in the answers of the server and not in its data. */
function withPrivateNames(value) {
  if (Array.isArray(value)) return value.map(withPrivateNames);
  if (value === null || typeof value !== 'object') return value;
  const result = Object.fromEntries(
    Object.entries(value).map(([key, item]) => [key, withPrivateNames(item)]),
  );
  const add = (key) => {
    if (typeof result[key] === 'string') result[key] += ` ${SAID}`;
  };
  if ('periodicity' in result) add('display_name'); // A recurring charge
  if ('target_amount' in result || 'iban' in result) add('name'); // A goal and an account
  if ('label' in result && 'amount' in result) add('label'); // Who pays, in a report
  if ('color' in result || 'percentage' in result) add('display_name'); // A category
  for (const key of ['category_display_name', 'suggested_category_display_name']) add(key);
  if ('entry_reference' in result || 'other' in result || 'outflow' in result) add('description');
  for (const key of ['creditor_name', 'debtor_name', 'entry_reference', 'comparison_message']) add(key);
  add('recurring_display_name');
  add('note');
  add('notes');
  return result;
}

async function writePrivateNames(page) {
  const paths = /\/api\/v1\/(dashboard|recurring-charges|goals|transactions|categories|budgets|reports|banking\/accounts)\b/;
  await page.route(paths, async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    if (!response.headers()['content-type']?.includes('json')) return route.fulfill({ response });
    return route.fulfill({ response, json: withPrivateNames(await response.json()) });
  });
}

/** A notice with what the server says when it fails, which is not Wallo's own text. */
async function sweepNotice(page) {
  const failing = '**/api/v1/banking/**';
  await page.route(failing, (route) =>
    route.request().method() === 'POST'
      ? route.fulfill({ status: 502, json: { detail: 'Ejemplo 79,00 € de DK0000000000000000' } })
      : route.fallback(),
  );
  const renew = page.getByRole('button', { name: 'Renovar', exact: true }).first();
  if ((await renew.count()) === 0) {
    errors.push('there is no bank to renew, and no notice to look at');
    return;
  }
  await renew.click();
  await page.getByText('No se pudo abrir la página del banco').waitFor();
  await capture(page, 'settings:notice');
  await page.unroute(failing);
}

async function navTo(page, path) {
  const inMenu = page.locator(`:is(header, nav, dialog) a[href="${path}"]:visible`);
  // On a phone, some sections are in "Más".
  if ((await inMenu.count()) === 0) {
    await page.getByRole('button', { name: 'Más', exact: true }).click();
    await page.waitForTimeout(350);
    await capture(page, `more:before${path}`);
  }
  const link = inMenu.first();
  await link.scrollIntoViewIfNeeded();
  await link.click();
  await page.waitForURL(`**${path}**`, { timeout: 15_000 });
  await waitQuiet(page);
}

async function collectScreen(page) {
  return page.evaluate(() => {
    const normalize = (s) => s.replace(/\s+/g, ' ').trim();
    const textNodes = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const parent = node.parentElement;
      if (!parent) continue;
      if (parent.closest('script, style, noscript')) continue;
      const value = normalize(node.nodeValue ?? '');
      // Static quick-contribution preset buttons (+10€, +50€, +100€, +500€) are UI labels, not user money.
      if (parent.tagName === 'BUTTON' && /^[+-](?:10|50|100|500)€$/.test(value)) continue;
      if (value) textNodes.push(value);
    }

    const svgTexts = [...document.querySelectorAll('svg text')]
      .map((el) => normalize(el.textContent ?? ''))
      .filter(Boolean);

    const titles = [...document.querySelectorAll('[title]')]
      .map((el) => el.getAttribute('title') ?? '')
      .map(normalize)
      .filter(Boolean);

    const ariaLabels = [...document.querySelectorAll('[aria-label]')]
      .map((el) => el.getAttribute('aria-label') ?? '')
      .map(normalize)
      .filter(Boolean);

    const optionTexts = [...document.querySelectorAll('option')]
      .map((el) => normalize(el.textContent ?? ''))
      .filter(Boolean);

    const dataAmountDigits = [...document.querySelectorAll('[data-amount]')]
      .map((el) => normalize(el.textContent ?? ''))
      .filter((txt) => /\d/.test(txt));

    const exposedMoneyInputs = [...document.querySelectorAll('input')]
      .filter((input) => {
        const rect = input.getBoundingClientRect();
        if (rect.width === 0 || rect.height === 0) return false;
        if (document.activeElement === input) return false;
        const val = input.value.trim();
        if (!val || !/\d/.test(val)) return false;
        // Skip non-monetary inputs (dates, text search, integer installment counts, emails, passwords)
        const isAmountInput = input.hasAttribute('data-amount-input');
        const looksLikeMoneyField =
          isAmountInput ||
          (input.type === 'number' && input.step === '0.01') ||
          input.inputMode === 'decimal';
        if (!looksLikeMoneyField) return false;
        const style = getComputedStyle(input);
        const colorTransparent =
          style.color === 'rgba(0, 0, 0, 0)' || style.color === 'transparent';
        const opacityZero = Number.parseFloat(style.opacity) === 0;
        return !colorTransparent && !opacityZero;
      })
      .map((input) => ({
        name: input.name || input.id || input.placeholder || 'input',
        value: input.value,
      }));

    // Check quantity column in PositionsTable (desktop table: "Cantidad", mobile cards: "Títulos")
    const quantityDigits = [];
    for (const table of document.querySelectorAll('table')) {
      const headers = [...table.querySelectorAll('thead th')].map((th) =>
        normalize(th.textContent ?? ''),
      );
      const qtyCol = headers.findIndex((h) => /^(cantidad|títulos)$/i.test(h));
      if (qtyCol !== -1) {
        for (const row of table.querySelectorAll('tbody tr')) {
          const cell = row.children[qtyCol];
          if (!cell) continue;
          const firstLine = cell.querySelector('p') ?? cell;
          const txt = normalize(firstLine.textContent ?? '');
          if (/\d/.test(txt)) quantityDigits.push(txt);
        }
      }
    }
    for (const el of document.querySelectorAll('dt, p')) {
      if (/^títulos$/i.test(normalize(el.textContent ?? ''))) {
        const valueEl = el.nextElementSibling;
        const txt = normalize(valueEl?.textContent ?? '');
        if (/\d/.test(txt)) quantityDigits.push(txt);
      }
    }

    return {
      innerText: (document.body.innerText ?? '').trim(),
      textNodes,
      svgTexts,
      titles,
      ariaLabels,
      optionTexts,
      dataAmountDigits,
      exposedMoneyInputs,
      quantityDigits,
    };
  });
}

function scanLeaks(screenName, data) {
  const checkMatches = (source, texts) => {
    for (const text of texts.map((each) => each.normalize('NFKC'))) {
      for (const match of text.matchAll(AMOUNT_LEAK)) {
        leaks.push(`${screenName} [${source}] amount: "${match[0]}" in "${text.slice(0, 140)}"`);
      }
      for (const match of text.matchAll(IBAN_LEAK)) {
        leaks.push(`${screenName} [${source}] iban: "${match[0]}" in "${text.slice(0, 140)}"`);
      }
      for (const match of text.matchAll(QUANTITY_TIMES_LEAK)) {
        leaks.push(`${screenName} [${source}] quantity: "${match[0]}" in "${text.slice(0, 140)}"`);
      }
    }
  };

  checkMatches('text', data.textNodes);
  checkMatches('svg', data.svgTexts);
  checkMatches('title', data.titles);
  checkMatches('aria-label', data.ariaLabels);
  checkMatches('option', data.optionTexts);

  for (const digits of data.dataAmountDigits) {
    leaks.push(`${screenName} [data-amount] digits left in DOM: "${digits}"`);
  }
  for (const qty of data.quantityDigits) {
    leaks.push(`${screenName} [quantity] digits visible: "${qty}"`);
  }
  for (const input of data.exposedMoneyInputs) {
    leaks.push(
      `${screenName} [input] blurred monetary input exposes digits: ${input.name}="${input.value}"`,
    );
  }
}

async function capture(page, name) {
  const data = await collectScreen(page);
  snapshots[name] = {
    innerText: data.innerText,
    svgTexts: data.svgTexts,
    titles: data.titles,
    ariaLabels: data.ariaLabels,
  };
  if (options.hidden) scanLeaks(name, data);
  console.log(`captured ${name}`);
}

async function hoverCharts(page, prefix, includeSankey = false) {
  const svgs = page.locator('main svg:visible');
  const count = await svgs.count();
  let chartIdx = 0;
  for (let i = 0; i < count; i += 1) {
    const svg = svgs.nth(i);
    const box = await svg.boundingBox().catch(() => null);
    if (!box || box.width < 120 || box.height < 80) continue;
    chartIdx += 1;
    await svg.scrollIntoViewIfNeeded();
    const box2 = await svg.boundingBox().catch(() => null);
    if (!box2) continue;
    // Hover over a couple points inside the chart area to activate tooltips.
    for (const [fx, fy] of [
      [0.45, 0.45],
      [0.65, 0.5],
    ]) {
      await page.mouse.move(box2.x + box2.width * fx, box2.y + box2.height * fy);
      await page.waitForTimeout(200);
      if (options.hidden) {
        const data = await collectScreen(page);
        scanLeaks(`${prefix}:hover-chart-${chartIdx}`, data);
      }
    }
    // Capture the last hovered state in dumps too.
    await page.mouse.move(box2.x + box2.width * 0.55, box2.y + box2.height * 0.48);
    await page.waitForTimeout(200);
    await capture(page, `${prefix}:chart-${chartIdx}`);
  }
  // Also hover Sankey nodes/links when on reports.
  if (includeSankey) {
    const sankeyTargets = page.locator('main svg g > rect[rx="3"]:visible');
    const sankeyCount = await sankeyTargets.count();
    for (let i = 0; i < Math.min(sankeyCount, 4); i += 1) {
      const target = sankeyTargets.nth(i);
      const box = await target.boundingBox().catch(() => null);
      if (!box || box.width < 4 || box.height < 4) continue;
      await target.scrollIntoViewIfNeeded();
      const box2 = await target.boundingBox().catch(() => null);
      if (!box2) continue;
      await page.mouse.move(box2.x + box2.width / 2, box2.y + box2.height / 2);
      await page.waitForTimeout(150);
      if (options.hidden) {
        const data = await collectScreen(page);
        scanLeaks(`${prefix}:sankey-node-${i + 1}`, data);
      }
      if (i === 0) await capture(page, `${prefix}:sankey-tooltip`);
    }
  }
  // Move mouse away so tooltips close cleanly.
  await page.mouse.move(5, 5);
  await page.waitForTimeout(100);
}

async function closeModal(page) {
  const cancelBtn = page
    .locator('button:visible', { hasText: /^Cancelar$/ })
    .first();
  if ((await cancelBtn.count()) > 0) {
    await cancelBtn.click();
    await page.waitForTimeout(200);
    return;
  }
  const closeBtn = page
    .locator('button[aria-label="Cerrar"]:visible, .fixed.inset-0 button:has(svg.lucide-x):visible')
    .first();
  if ((await closeBtn.count()) > 0) {
    await closeBtn.click();
    await page.waitForTimeout(200);
    return;
  }
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
}

/** The table of movements of a computer. */
async function sweepTable(page) {
  // Expand first two rows (covers EUR and DKK details including full IBAN & converted EUR)
  const detailButtons = page.locator('button[title="Ver detalles"]:visible');
  const detailCount = await detailButtons.count();
  if (detailCount > 0) {
    await detailButtons.first().scrollIntoViewIfNeeded();
    await detailButtons.first().click();
    await page.waitForTimeout(250);
    await capture(page, 'transactions:detail-first');
  }
  // Also expand the DKK row ("SUPERMERCADO NORDICO DEMO") if present
  const dkkRow = page.locator('tr', { hasText: 'SUPERMERCADO NORDICO DEMO' }).first();
  if ((await dkkRow.count()) > 0) {
    const dkkDetailBtn = dkkRow.locator('button[title="Ver detalles"]');
    if ((await dkkDetailBtn.count()) > 0) {
      await dkkDetailBtn.scrollIntoViewIfNeeded();
      await dkkDetailBtn.click();
      await page.waitForTimeout(250);
      await capture(page, 'transactions:detail-dkk');
    }
  }

  // Open "Vincular a serie existente" dropdown inside expanded transaction details if available
  const linkSeriesBtn = page.getByRole('button', { name: 'Vincular a serie existente' }).first();
  if ((await linkSeriesBtn.count()) > 0) {
    await linkSeriesBtn.scrollIntoViewIfNeeded();
    await linkSeriesBtn.click();
    await page.waitForTimeout(350);
    await capture(page, 'transactions:link-recurring-picker');
  }

  // Open Edit category modal on the first editable transaction
  const editTxnBtn = page.locator('button[title="Editar categoría"]').first();
  if ((await editTxnBtn.count()) > 0) {
    await editTxnBtn.click({ force: true });
    await page.waitForTimeout(250);
    await capture(page, 'transactions:edit-category-modal');
    await closeModal(page);
  }
}

/** The list of a phone: a movement of each kind in its sheet, the filters and the shops. */
async function sweepSheets(page) {
  const sheet = page.locator('dialog[open]');
  const leave = async () => {
    await page.goBack();
    await sheet.waitFor({ state: 'detached' });
  };
  const rows = page.locator('[data-movement]');
  const count = await rows.count();
  if (count === 0) errors.push('there are no movements to open');
  for (let index = 0; index < count; index += 1) {
    await rows.nth(index).click();
    await sheet.locator('summary').click();
    await capture(page, `transactions:sheet-${index + 1}`);
    const series = sheet.getByRole('button', { name: 'Vincular a serie existente' });
    if (index === 0 && (await series.count()) > 0) {
      await series.click();
      await page.waitForTimeout(350);
      await capture(page, 'transactions:link-recurring-picker');
    }
    await leave();
  }
  await rows.first().click();
  await sheet.getByRole('button', { name: /^(Cambiar|Elegir) categoría$/ }).click();
  await page.waitForTimeout(250);
  await capture(page, 'transactions:edit-category-modal');
  await leave();

  await page.locator('header').getByRole('button', { name: 'Filtros' }).click();
  await capture(page, 'transactions:filters');
  await leave();
  const shops = page.getByRole('button', { name: /por confirmar$/ });
  if ((await shops.count()) > 0) {
    await shops.click();
    await capture(page, 'transactions:unconfirmed');
    await leave();
  }
}

const launchOptions = process.env.SWEEP_CHANNEL
  ? { channel: process.env.SWEEP_CHANNEL }
  : {};
const browser = await chromium.launch(launchOptions);

try {
  const context = await browser.newContext({
    ...contextOptions,
    ignoreHTTPSErrors: true,
  });
  const page = await context.newPage();

  page.on('response', (response) => {
    const { pathname } = new URL(response.url());
    // 502: the failure that sweepNotice makes up.
    if (pathname.startsWith('/api/') && response.status() >= 400 && response.status() !== 502) {
      errors.push(`${response.request().method()} ${pathname} -> ${response.status()}`);
    }
  });
  page.on('pageerror', (err) => {
    errors.push(`pageerror: ${err.message}`);
  });

  if (options.hidden) await writePrivateNames(page);

  // ── Login ──────────────────────────────────────────────────────────────────
  await page.goto(`${base}/login`, { waitUntil: 'networkidle' });
  await page.fill('#email', DEMO_USER);
  await page.fill('#password', DEMO_PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL('**/dashboard', { timeout: 15_000 });
  await waitQuiet(page);

  if (options.hidden) {
    const eyeButton = page.locator('button[aria-label="Ocultar importes"]:visible').first();
    if ((await eyeButton.count()) > 0) {
      const pressed = await eyeButton.getAttribute('aria-pressed');
      if (pressed !== 'true') {
        await eyeButton.click();
        await page.waitForTimeout(350);
      }
      const afterPressed = await eyeButton.getAttribute('aria-pressed');
      if (afterPressed !== 'true') {
        errors.push('Clicking Ocultar importes did not set aria-pressed="true"');
      }
    } else {
      await page.evaluate(() => localStorage.setItem('wallo:hide_amounts', '1'));
      await page.reload({ waitUntil: 'networkidle' });
      await waitQuiet(page);
    }
  } else {
    // Ensure amounts are visible for baseline/open dumps.
    await page.evaluate(() => localStorage.removeItem('wallo:hide_amounts'));
    await page.reload({ waitUntil: 'networkidle' });
    await waitQuiet(page);
  }

  // ── 1. Dashboard ───────────────────────────────────────────────────────────
  await capture(page, 'dashboard');

  // ── 2. Transactions ────────────────────────────────────────────────────────
  await navTo(page, '/transactions');
  await capture(page, 'transactions:all');

  if (options.profile === 'mobile') await sweepSheets(page);
  else await sweepTable(page);

  // Click into the DKK account tab to cover AccountHeader (with converted balance)
  const dkkAccountTab = page.locator('main a, main button', { hasText: /DKK|Divisa/ }).first();
  if ((await dkkAccountTab.count()) > 0) {
    await dkkAccountTab.click();
    await waitQuiet(page);
    await capture(page, 'transactions:account-dkk');
  }

  // ── 2b. Recurring ──────────────────────────────────────────────────────────
  await page.goto(`${base}/recurring`, { waitUntil: 'networkidle' });
  await waitQuiet(page);
  await capture(page, 'recurring:active-list');

  // Switch to Calendar view
  const calendarBtn = page.getByRole('button', { name: 'Calendario' }).first();
  if ((await calendarBtn.count()) > 0) {
    await calendarBtn.click();
    await waitQuiet(page);
    await capture(page, 'recurring:calendar');
  }

  // Back to List and open first detail drawer (also check Edit + Es un plazo)
  const listBtn = page.getByRole('button', { name: 'Lista' }).first();
  if ((await listBtn.count()) > 0) {
    await listBtn.click();
    await page.waitForTimeout(200);
  }
  const firstSeriesBtn = page.locator('main button[aria-label^="Ver detalles de "]').first();
  if ((await firstSeriesBtn.count()) > 0) {
    await firstSeriesBtn.click();
    await waitQuiet(page);
    await capture(page, 'recurring:detail-drawer');

    const editSeriesBtn = page.locator('dialog[open] button', { hasText: /^Editar$/ }).first();
    if ((await editSeriesBtn.count()) > 0) {
      await editSeriesBtn.click();
      await page.waitForTimeout(200);
      await capture(page, 'recurring:detail-edit');
      const cancelEdit = page.locator('dialog[open] button', { hasText: /^Cancelar$/ }).first();
      if ((await cancelEdit.count()) > 0) await cancelEdit.click();
      await page.waitForTimeout(150);
    }

    const installmentBtn = page.locator('dialog[open] button', { hasText: /Es un plazo/ }).first();
    if ((await installmentBtn.count()) > 0) {
      await installmentBtn.click();
      await page.waitForTimeout(200);
      await capture(page, 'recurring:detail-installment');
    }

    const closeDrawer = page.locator('dialog[open] button[aria-label="Cerrar panel"]').first();
    if ((await closeDrawer.count()) > 0) await closeDrawer.click();
    await page.waitForTimeout(200);
  }

  // Check Por revisar & Archivo tabs
  const suggestedTab = page.locator('main button', { hasText: /Por revisar/ }).first();
  if ((await suggestedTab.count()) > 0) {
    await suggestedTab.click();
    await waitQuiet(page);
    await capture(page, 'recurring:suggested');
  }
  const archiveTab = page.locator('main button', { hasText: /Archivo/ }).first();
  if ((await archiveTab.count()) > 0) {
    await archiveTab.click();
    await waitQuiet(page);
    await capture(page, 'recurring:archive');
  }

  // Check manual create modal
  const addRecurringBtn = page.getByRole('button', { name: 'Añadir recurrente' }).first();
  if ((await addRecurringBtn.count()) > 0) {
    await addRecurringBtn.click();
    await page.waitForTimeout(200);
    await capture(page, 'recurring:create-modal');
    const closeCreate = page.locator('dialog[open] button[aria-label="Cerrar modal"]').first();
    if ((await closeCreate.count()) > 0) await closeCreate.click();
    await page.waitForTimeout(200);
  }

  // ── 3. Budgets ─────────────────────────────────────────────────────────────
  await navTo(page, '/budgets');
  await capture(page, 'budgets');

  const editBudgetsBtn = page.getByRole('button', { name: 'Editar Presupuestos' });
  // The budgets of the demo may be those of the month before.
  if ((await editBudgetsBtn.count()) === 0) {
    await page.locator('main div.rounded-full button').first().click();
    await waitQuiet(page);
  }
  if ((await editBudgetsBtn.count()) > 0) {
    await editBudgetsBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'budgets:edit-modal');
    await closeModal(page);
  }

  const newBudgetBtn = page.getByRole('button', { name: 'Nuevo Presupuesto' });
  if ((await newBudgetBtn.count()) > 0) {
    await newBudgetBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'budgets:new-modal');
    await closeModal(page);
  }

  // Navigate to next month (empty) so CopyBudgetBanner is shown
  const monthNextBtn = page.locator('main div.rounded-full button').last();
  if ((await monthNextBtn.count()) > 0) {
    await monthNextBtn.click();
    await waitQuiet(page);
    await capture(page, 'budgets:next-month-copy-banner');
  }

  // ── 4. Goals ───────────────────────────────────────────────────────────────
  await navTo(page, '/goals');
  await capture(page, 'goals');

  // Expand contribution history if present
  const historyBtn = page.getByRole('button', { name: 'Ver historial' }).first();
  if ((await historyBtn.count()) > 0) {
    await historyBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'goals:contribution-history');
  }

  const reserveBtn = page.getByRole('button', { name: 'Reservar' }).first();
  if ((await reserveBtn.count()) > 0) {
    await reserveBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'goals:contribution-panel');
    await closeModal(page);
  }

  // Edit goal modal (first icon button in GoalCard header)
  const editGoalBtn = page.locator('main section .rounded-2xl button').nth(0);
  if ((await editGoalBtn.count()) > 0) {
    await editGoalBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'goals:edit-modal');
    await closeModal(page);
  }

  // Delete goal dialog (second icon button in GoalCard header)
  const deleteGoalBtn = page.locator('main section .rounded-2xl button').nth(1);
  if ((await deleteGoalBtn.count()) > 0) {
    await deleteGoalBtn.click();
    await page.waitForTimeout(250);
    await capture(page, 'goals:delete-dialog');
    await closeModal(page);
  }

  // New goal modal (advance to form step so amount inputs are captured too)
  const newGoalBtn = page.getByRole('button', { name: 'Nuevo objetivo' });
  if ((await newGoalBtn.count()) > 0) {
    await newGoalBtn.click();
    await page.waitForTimeout(200);
    const presetBtn = page.locator('.fixed.inset-0 button', { hasText: 'Vacaciones' }).first();
    if ((await presetBtn.count()) > 0) {
      await presetBtn.click();
      await page.waitForTimeout(200);
    }
    await capture(page, 'goals:new-modal');
    await closeModal(page);
  }

  // ── 5. Investments ─────────────────────────────────────────────────────────
  await navTo(page, '/investments');
  await capture(page, 'investments:overview');
  await hoverCharts(page, 'investments:overview');

  for (const [slug, label] of [
    ['performance', 'Rendimiento'],
    ['portfolio', 'Cartera'],
    ['income', 'Ingresos y costes'],
    ['activity', 'Actividad'],
  ]) {
    const tab = page.getByRole('tab', { name: label });
    if ((await tab.count()) > 0) {
      await tab.click();
      await waitQuiet(page);
      await capture(page, `investments:${slug}`);
      await hoverCharts(page, `investments:${slug}`);
    }
  }

  // ── 6. Reports ─────────────────────────────────────────────────────────────
  await navTo(page, '/reports');
  // Scroll down so Sankey triggers useNearViewport
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await waitQuiet(page);
  await capture(page, 'reports:month');
  await hoverCharts(page, 'reports:month', true);

  await page.evaluate(() => window.scrollTo(0, 0));
  const yearBtn = page.locator('main').getByRole('button', { name: 'Año', exact: true });
  if ((await yearBtn.count()) > 0) {
    await yearBtn.click();
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await waitQuiet(page);
    await capture(page, 'reports:year');
    await hoverCharts(page, 'reports:year', true);
  }

  // ── 7. Settings ────────────────────────────────────────────────────────────
  await navTo(page, '/settings');
  await capture(page, 'settings');
  if (options.hidden) await sweepNotice(page);

  await context.close();
} finally {
  await browser.close();
}

if (options.dump) {
  writeFileSync(options.dump, JSON.stringify(snapshots, null, 2) + '\n');
  console.log(`Saved dump to ${options.dump} (${Object.keys(snapshots).length} screens)`);
}

if (errors.length > 0) {
  console.error(`Runtime errors:\n- ${[...new Set(errors)].join('\n- ')}`);
  process.exitCode = 1;
}

if (options.hidden) {
  if (leaks.length > 0) {
    console.error(`Privacy leaks found (${leaks.length}):\n- ${[...new Set(leaks)].join('\n- ')}`);
    process.exitCode = 1;
  } else {
    console.log(
      `PASS: 0 leaks across ${Object.keys(snapshots).length} screens (${options.profile})`,
    );
  }
}
