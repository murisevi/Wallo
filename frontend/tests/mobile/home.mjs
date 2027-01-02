/**
 * Inicio and Presupuestos on a phone: what they show in each case, that it fits, and the sheets
 * that open there. After npm run build, with Playwright and its browsers installed:
 *   node tests/mobile/home.mjs [webkit|chromium ...]
 * With SHOTS=folder it also saves how they look. The bank is invented (bank.mjs): no backend is
 * required.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { createBank, dayOf } from './bank.mjs';

const names = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const PHONE = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' };
const SIZES = [[320, 568], [390, 844], [402, 874], [844, 390]];
const MILLION = '1234567.89';
const LONG = 'Caja Rural de Ahorros y Monte de Piedad de las Islas';

// ─── What the server says ────────────────────────────────────────────────────

const account = (id, bank_name, iban, currency, balance, converted_balance = balance) => ({
  id, bank_name, bank_logo: null, iban, currency, balance, converted_balance, name: 'ANA PÉREZ',
});
const SIX = [
  account('norte', 'Banco Norte', 'ES0000000000000000004821', 'EUR', '2318.45'),
  account('largo', LONG, 'ES0000000000000000000177', 'EUR', MILLION),
  account('nord', 'Nordbank', 'DK0000000000009305', 'DKK', '5480.00', '734.58'),
  account('sol', 'Caja Sol', 'ES0000000000000000003310', 'EUR', '-75.20'),
  account('fjord', 'Fjordbank', null, 'NOK', `-${MILLION}`, null),
  { ...account('nuevo', 'Banco Nuevo', null, 'EUR', null), name: null },
];
const SAVINGS = [
  { account_id: 'nord', product: 'savings_account', bank_name: 'Revolut', bank_logo: null, balance: '1200.00', currency: 'EUR', converted_balance: '1200.00', corrected_on: null },
  { account_id: 'nord', product: 'money_market_fund', bank_name: 'Revolut', bank_logo: null, balance: '900.00', currency: 'DKK', converted_balance: '120.64', corrected_on: '2026-12-01' },
];

const charge = (id, display_name, amount, values = {}) => ({
  id, display_name, merchant_key: id, direction: 'DBIT', source: 'detected', amount, currency: 'EUR', converted_amount: amount,
  periodicity: 'MONTHLY', status: 'active', next_predicted_date: dayOf(-4), previous_amount: null, price_changed_at: null,
  is_installment: false, installment_total: null, installment_paid: null, category_icon: null, ...values,
});
const CHARGES = [
  charge('rent', 'Alquiler', '650.00', { category_icon: 'home' }),
  charge('gym', 'Gimnasio Atlas', '39.90', { status: 'overdue', next_predicted_date: dayOf(3) }),
  charge('music', 'Música Onda', '12.99', { category_icon: 'repeat', previous_amount: '10.99', price_changed_at: dayOf(5) }),
  charge('sofa', 'Muebles Roble', '75.00', { is_installment: true, installment_total: 12, installment_paid: 3 }),
  charge('pay', 'Nómina Taller Alba', '1980.00', { direction: 'CRDT' }),
  charge('long', `${LONG} CUOTA ANUAL`, MILLION, { currency: 'DKK', converted_amount: '165490.33', periodicity: 'ANNUAL' }),
];

const totals = { currency: 'EUR', unconverted_currencies: [], recurring_suggested_count: 0, active_goal: null, investments: null };
const HOMES = {
  none: {
    ...totals, total_balance: '0', available_balance: '0', reserved_for_goals: '0', net_worth: '0', accounts: [], savings: [],
    recent_transactions: [], upcoming_charges: [],
  },
  one: {
    ...totals, total_balance: '2318.45', available_balance: '2318.45', reserved_for_goals: '0', net_worth: '2318.45',
    accounts: SIX.slice(0, 1), savings: [], recent_transactions: [], upcoming_charges: [],
  },
  six: {
    ...totals, total_balance: MILLION, available_balance: `-${MILLION}`, reserved_for_goals: MILLION, net_worth: MILLION,
    unconverted_currencies: ['NOK'], accounts: SIX, savings: SAVINGS, upcoming_charges: CHARGES,
    recurring_suggested_count: 3, recurring_remaining_expenses: '790.79', recurring_remaining_income: MILLION,
    investments: { value: MILLION, currency: 'EUR', day_change: '-84.20', day_change_pct: -0.0066, report_date: '2026-12-30' },
    active_goal: { id: 'g', name: 'Viaje a Noruega', color: '#216c36', percentage: 63, current_amount: '1450', target_amount: '2300' },
  },
  // As in the pictures of the plan.
  usual: {
    ...totals, total_balance: '4893.23', available_balance: '3443.23', reserved_for_goals: '1450', net_worth: '17753.63',
    accounts: [SIX[0], account('sol', 'Caja Sol', 'ES0000000000000000000177', 'EUR', '640.20'), SIX[2]], savings: SAVINGS.slice(0, 1),
    upcoming_charges: CHARGES.slice(0, 4), recurring_suggested_count: 2, recurring_remaining_expenses: '777.89', recurring_remaining_income: '1980.00',
    investments: { value: '12860.40', currency: 'EUR', day_change: '84.20', day_change_pct: 0.0066, report_date: '2026-12-30' },
    active_goal: { id: 'g', name: 'Viaje a Noruega', color: '#216c36', percentage: 63, current_amount: '1450', target_amount: '2300' },
  },
};

const budget = (id, category_display_name, category_icon, category_color, limit, spent) => ({
  id, category_id: id, category_name: id, category_display_name, category_icon, category_color, amount_limit: limit, amount_spent: spent,
  percentage: (Number(spent) / Number(limit)) * 100, month: 12, year: 2026,
});
const BUDGETS = [
  budget('bars', 'Bares y restaurantes', 'utensils', '#F97316', '160.00', '186.30'),
  budget('food', 'Supermercado y alimentación', 'shopping-cart', '#22C55E', '350.00', '318.42'),
  budget('transport', 'Transporte', 'car', '#3B82F6', '120.00', '94.80'),
  budget('clothes', 'Ropa y calzado', 'shirt', '#A855F7', '100.00', '-19.90'),
  budget('home', 'Una categoría propia de nombre larguísimo', 'home', '#8B5CF6', MILLION, '45.00'),
];
const month = (values) => ({
  month: 12, year: 2026, total_limit: '730.00', total_spent: '579.62', total_available: '150.38', percentage: 79.4, status: 'DENTRO DEL LÍMITE',
  comparison_message: 'Estás gastando un 12% menos que el mes pasado a estas alturas.', budgets: BUDGETS.slice(0, 4),
  unconverted_currencies: [], pending_count: 2, ...values,
});
const MONTHS = {
  none: month({ budgets: [], total_limit: '0', total_spent: '0', total_available: '0', percentage: 0, comparison_message: '', pending_count: 0 }),
  usual: month(),
  over: month({
    budgets: BUDGETS, total_spent: '2469135.78', total_limit: MILLION, total_available: `-${MILLION}`, percentage: 200, status: 'SUPERADO',
    unconverted_currencies: ['NOK'],
  }),
};

// ─── The phone ───────────────────────────────────────────────────────────────

async function openPhone(browser, url, { home = 'usual', budgets = 'usual', copy = null, path = '/dashboard', ...options } = {}) {
  const app = await newPage(browser, url, { ...PHONE, ...options });
  const bank = createBank(60);
  const server = {
    home: { ...HOMES[home] },
    month: MONTHS[budgets],
    recent: HOMES[home].recent_transactions ? [] : home === 'six' ? ['metro', 'havn', 'lumen', 'long', 'longdkk'] : ['bread', 'metro', 'havn', 'payroll', 'refund'],
  };
  app.answer = (asked, request) => {
    if (asked === '/dashboard/') {
      const recent_transactions = server.recent.map((id) => bank.movements.find((one) => one.id === id));
      return { json: { ...server.home, recent_transactions } };
    }
    if (asked === '/budgets/') return { json: server.month };
    if (asked === '/budgets/copy-source') return { json: copy };
    if (asked.startsWith('/transfers/savings')) return { status: 204 };
    return bank.answer(asked, request);
  };
  await app.page.goto(`${url}${path}`);
  await app.page.locator('main h1').waitFor({ state: 'attached' });
  const text = async (locator) => (await locator.innerText()).replace(/[\s\u00a0]+/g, ' ').trim();
  const main = app.page.locator('main');
  return {
    ...app, bank, server, text, main,
    row: (name) => main.locator('li').filter({ hasText: name }).locator('a, button').first(),
    movement: (id) => app.page.locator(`[data-movement="${id}"]`),
    sheet: app.page.getByRole('dialog', { name: 'Movimiento' }),
    close: () => app.page.context().close(),
  };
}

const color = (locator) => locator.evaluate((it) => getComputedStyle(it).color);
const BLACK = 'rgb(48, 51, 51)';
const GREEN = 'rgb(26, 107, 60)';
const RED = /^(rgb\(231, 0, 11\)|oklch\(0\.577 |lab\(48\.4)/;

/** Nothing moves sideways or is cut, no text runs into another, and a finger fits everywhere. */
function misfits(page) {
  return page.evaluate(() => {
    const found = [];
    const width = document.documentElement.clientWidth;
    if (document.documentElement.scrollWidth > width) found.push(`the page, ${document.documentElement.scrollWidth} px`);
    const say = (what, element) => found.push(`${what}: ${element.textContent.slice(0, 60)}`);
    for (const element of document.querySelectorAll('main *')) {
      if (!element.checkVisibility() || element.closest('.sr-only, svg')) continue;
      const own = [...element.childNodes].find((node) => node.nodeType === 3 && node.textContent.trim());
      if (!own) continue;
      const range = document.createRange();
      range.selectNode(own);
      // What "truncate" cuts is cut on purpose.
      const box = (getComputedStyle(element).overflowX === 'hidden' ? element : range).getBoundingClientRect();
      if (box.left < 15 || box.right > width - 15) say('out of the page', element);
      if (element.closest('.amount')) {
        const [card, amount] = [element.closest('li, .home-hero, .rounded-2xl'), element.closest('.amount').getBoundingClientRect()];
        if (amount.right > card.getBoundingClientRect().right - 12) say('out of its card', element);
      }
    }
    for (const row of document.querySelectorAll('main li')) {
      const [title, value] = row.querySelectorAll(':scope > * > :last-child > *');
      if (!title || !value || getComputedStyle(row.firstElementChild.lastElementChild).display !== 'flex') continue;
      const [a, b] = [title, value].map((it) => it.getBoundingClientRect());
      if (a.right > b.left || a.width < 40) say('one over another', row);
    }
    for (const control of document.querySelectorAll('main :is(a, button)')) {
      const { width: wide, height } = control.getBoundingClientRect();
      if (control.checkVisibility() && (wide < 44 || height < 44)) say(`${Math.round(wide)}×${Math.round(height)}`, control);
    }
    return found;
  });
}

async function shoot(page, name) {
  if (!process.env.SHOTS) return;
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: `${process.env.SHOTS}/${name}.png`, fullPage: true });
}

// ─── The cases ───────────────────────────────────────────────────────────────

async function sizes(browser, url) {
  const wrong = [];
  const check = async (page, where) => wrong.push(...(await misfits(page)).map((what) => `${where}: ${what}`));
  const engine = browser.browserType().name();
  await Promise.all(SIZES.map(async ([width, height]) => {
    const viewport = { width, height };
    for (const home of Object.keys(HOMES)) {
      const { page, main, close } = await openPhone(browser, url, { viewport, home });
      await main.locator('.home-hero dl, .home-hero + *').first().waitFor();
      await shoot(page, `${engine}-${width}-inicio-${home}`);
      await check(page, `Inicio, ${home}, ${width} px`);
      await close();
    }
    const copy = { month: 11, year: 2026, budget_count: 4, total_limit: MILLION, omitted_categories: [] };
    for (const [budgets, options] of [['none', {}], ['none', { copy }], ['usual', {}], ['over', {}]]) {
      const { page, main, close } = await openPhone(browser, url, { viewport, budgets, path: '/budgets', ...options });
      await main.getByText(options.copy ? '¿Copiar los de' : /^(No tienes presupuestos|Disponible|Superado por)/).first().waitFor();
      const name = options.copy ? 'copiar' : budgets;
      await shoot(page, `${engine}-${width}-presupuestos-${name}`);
      await check(page, `Presupuestos, ${name}, ${width} px`);
      await close();
    }
  }));
  assert.deepEqual(wrong, []);
}

/** What each case says, and in which colour. */
async function home(browser, url) {
  const { page, main, text, row, movement, close } = await openPhone(browser, url, { home: 'six' });
  await movement('metro').waitFor();
  assert.match(await text(main.locator('.home-hero')), /^Dinero libre disponible -1\.234\.567,89 € Actualizado .+ Actualizar En 6 cuentas 1\.234\.567,89 € En objetivos 1\.234\.567,89 € Patrimonio neto 1\.234\.567,89 €$/);
  assert.match(await text(row('Nordbank')), /·· 9305 · ANA PÉREZ 5480,00 DKK ≈ 734,58 €$/);
  // Without a rate it is not in the totals, and both places say it.
  assert.match(await text(row('Fjordbank')), /-1\.234\.567,89 NOK Sin tipo de cambio$/);
  await main.getByText('Las cifras no incluyen tu dinero en NOK').waitFor();
  assert.match(await text(row('Banco Nuevo')), /—$/);
  const amount = (locator) => locator.locator('.tabular-nums > :first-child').last();
  assert.match(await color(amount(row('Caja Sol'))), RED);
  assert.equal(await color(amount(row('Banco Norte'))), BLACK);
  assert.match(await text(movement('metro')), /Metro Billete Hoy · Transporte · Pendiente - 12,20 €/);
  assert.match(await text(movement('havn')), /Ayer · Bares y restaurantes - 86,00 DKK ≈ 11,53 €/);
  assert.equal(await color(movement('metro').locator('.tabular-nums')), BLACK, 'expenses in black');
  assert.match(await text(row('Gimnasio Atlas')), /Atrasado 3 d · .+ · Mensual 39,90 €$/);
  assert.match(await text(row('Música Onda')), /Mensual · sube un 18 % 12,99 €$/);
  assert.match(await text(row('Muebles Roble')), /Mensual · 3\/12 75,00 €$/);
  assert.equal(await color(amount(row('Alquiler'))), BLACK);
  assert.equal(await color(amount(row('Nómina Taller Alba'))), GREEN);
  await main.getByText('Tienes 3 posibles recurrentes por revisar').waitFor();
  assert.match(await text(row('Inversiones')), /Datos a cierre de 30\/12 1\.234\.567,89 € −84,20 € \(−0,66 %\)$/);
  assert.match(await text(row('Viaje a Noruega')), /1450,00 € de 2300,00 € 63 %$/);

  // Every way out of Inicio that a computer has.
  const links = await main.locator('a').evaluateAll((all) => all.map((one) => one.getAttribute('href')));
  for (const href of ['/transactions?account_id=norte', '/transactions', '/recurring', '/recurring?id=rent', '/recurring?tab=suggested', '/investments', '/goals']) {
    assert.ok(links.includes(href), href);
  }
  await row('Banco Norte').tap();
  await page.waitForURL('**/transactions?account_id=norte');
  await close();

  const empty = await openPhone(browser, url, { home: 'none' });
  await empty.main.getByRole('link', { name: 'Conectar banco' }).waitFor();
  assert.match(await empty.text(empty.main.locator('.home-hero')), /0,00 € Conecta tu banco para ver tus saldos$/);
  await empty.close();
}

/** The sheet of a movement over Inicio: one step, and the page stays where it was. */
async function sheetAndBack(browser, url) {
  const { page, movement, sheet, server, bank, text, close } = await openPhone(browser, url);
  const scrolled = () => page.evaluate(() => Math.round(window.scrollY));
  await movement('bread').evaluate((it) => it.scrollIntoView({ block: 'center' }));
  const at = await scrolled();
  const steps = await page.evaluate(() => history.length);
  for (const leave of [() => page.goBack(), () => sheet.getByRole('button', { name: 'Cerrar' }).tap(), () => page.keyboard.press('Escape')]) {
    await movement('bread').tap();
    await sheet.getByText('Hoy, ').waitFor();
    assert.match(await text(sheet), /Banco Norte ·· 4821 · EUR/);
    assert.equal(page.url(), `${url}/dashboard`);
    await leave();
    await sheet.waitFor({ state: 'detached' });
    await page.waitForFunction(() => !history.state.walloSheet);
    assert.ok(Math.abs((await scrolled()) - at) <= 2, 'the same place');
  }
  assert.equal(await page.evaluate(() => history.length), steps + 1);

  // A change is seen in the sheet, and then in the row.
  await movement('bread').tap();
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  await picker.getByText('Transporte').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await picker.waitFor({ state: 'detached' });
  await sheet.getByRole('status').getByText('Categoría actualizada en 4 movimientos').waitFor();
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).filter({ hasText: 'Transporte' }).waitFor();
  // Going back with the categories open closes both, and they do not come back.
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  await picker.waitFor();
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  await movement('bread').filter({ hasText: 'Transporte' }).waitFor();
  await movement('bread').tap();
  await sheet.waitFor();
  assert.equal(await picker.count(), 0);

  // To another section and back: the sheet over the same place. After a reload, without it.
  await page.goBack();
  bank.movements.find(({ id }) => id === 'bread').recurring_charge_id = 'r1';
  await page.reload();
  await movement('bread').tap();
  await sheet.getByRole('link', { name: /^Recurrente/ }).tap();
  await page.waitForURL('**/recurring?id=r1');
  await page.goBack();
  await sheet.getByText('Hoy, ').waitFor();
  await page.reload();
  await movement('bread').waitFor();
  await page.waitForFunction(() => !history.state?.walloSheet);
  assert.equal(await sheet.count(), 0);

  // It is no longer among the last ones: its sheet closes, as what it says is out of date.
  await movement('bread').tap();
  await sheet.waitFor();
  server.recent = ['metro', 'havn'];
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  await picker.getByText('Ropa y calzado').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await sheet.waitFor({ state: 'detached' });
  await movement('bread').waitFor({ state: 'detached' });
  await page.getByRole('status').getByText('Categoría actualizada en 4 movimientos').waitFor();
  await page.waitForFunction(() => !history.state.walloSheet);
  assert.equal(new URL(page.url()).pathname, '/dashboard');
  await close();
}

/** Where the balance of the savings comes from, and how to correct it. */
async function savings(browser, url) {
  const { page, server, row, asked, text, close } = await openPhone(browser, url, { home: 'six' });
  await row('Fondos monetarios flexibles').tap();
  const sheet = page.getByRole('dialog', { name: 'Fondos monetarios flexibles' });
  assert.match(await text(sheet), /Revolut 900,00 DKK ≈ 120,64 € Corregido el 1 dic .+ Inversión de bajo riesgo, sin garantía/);
  await sheet.getByRole('button', { name: 'Corregir saldo' }).tap();
  const dialog = page.getByRole('dialog', { name: 'Corregir saldo' });
  await dialog.getByRole('textbox').fill('950,10');
  server.home.savings = server.home.savings.map((one) => (one.product === 'money_market_fund' ? { ...one, balance: '950.10' } : one));
  await dialog.getByRole('button', { name: 'Guardar' }).tap();
  await dialog.waitFor({ state: 'detached' });
  await sheet.getByText('950,10').waitFor();
  assert.ok(asked.some((path) => path.startsWith('/transfers/savings')), asked.join());
  await sheet.getByRole('button', { name: 'Cerrar' }).tap();
  await sheet.waitFor({ state: 'detached' });
  await row('Fondos monetarios flexibles').getByText('950,10').waitFor();
  await close();
}

/** What is left comes first and in words, and everything of a computer can be done. */
async function budgets(browser, url) {
  const { page, main, row, text, server, close } = await openPhone(browser, url, { path: '/budgets' });
  await main.getByText('Disponible').waitFor();
  assert.match(await text(main), /Disponible \+150,38 € Gastado 579,62 € 79 % de 730,00 € Estás gastando un 12% menos/);
  assert.match(await text(row('Bares y restaurantes')), /^Bares y restaurantes Gastado ?186,30 € Superado por 26,30 € 116 % de 160,00 €$/);
  assert.match(await text(row('Supermercado')), /318,42 € Quedan 31,58 € 91 % de 350,00 €$/);
  assert.match(await text(row('Ropa y calzado')), /-19,90 € Quedan 119,90 € 0 % de 100,00 € Devoluciones y bonificaciones superan lo gastado$/);
  assert.match(await color(main.getByText('Superado por')), RED);
  await main.getByText('Incluye 2 movimientos pendientes').waitFor();
  assert.equal(await main.locator('svg circle[stroke-dasharray]').count(), 0, 'without the donut');

  await main.getByRole('button', { name: 'Editar presupuestos' }).tap();
  await page.getByRole('dialog', { name: 'Editar Presupuestos' }).waitFor();
  await page.keyboard.press('Escape');
  await page.locator('header').getByRole('button', { name: 'Nuevo presupuesto' }).tap();
  await page.getByRole('dialog', { name: 'Nuevo Presupuesto' }).waitFor();
  await page.keyboard.press('Escape');
  server.month = MONTHS.over;
  await main.getByRole('button', { name: 'Mes anterior' }).tap();
  await main.getByText('1.234.567,89 €').first().waitFor();
  assert.match(await text(main), /Superado por 1\.234\.567,89 € Gastado 2\.469\.135,78 € 200 % de/);
  server.month = { ...MONTHS.usual, status: 'CERCA DEL LÍMITE', percentage: 91 };
  await main.getByRole('button', { name: 'Mes siguiente' }).tap();
  await main.getByRole('button', { name: 'Mes siguiente' }).tap();
  await main.getByText('Cerca del límite').waitFor();

  await row('Bares y restaurantes').tap();
  await page.waitForURL('**/transactions?category_id=bars&date_from=2026-12-01&date_to=2026-12-31&counts_as=expense');
  await close();
}

/** With the eye closed, no amount is read in either of them, nor in what opens there. */
async function eyeClosed(browser, url) {
  const { page, main, row, movement, sheet, close } = await openPhone(browser, url, { home: 'six', budgets: 'over' });
  const AMOUNT = /\d[\d.,]*\s?(€|DKK|NOK)|\d,\d{2}(?! %)|\d{1,3}\.\d{3}/;
  const covered = async (locator, where) => {
    const all = await locator.evaluate((it) => [it.innerText, ...[...it.querySelectorAll('[title], [aria-label]')].map((one) => `${one.title} ${one.ariaLabel}`)].join('\n'));
    assert.doesNotMatch(all, AMOUNT, where);
  };
  await movement('metro').waitFor();
  await page.locator('header').getByRole('button', { name: 'Ocultar importes' }).filter({ visible: true }).tap();
  await main.locator('.amount-mosaic').first().waitFor();
  await page.waitForTimeout(600); // The digits go away little by little.
  await covered(main, 'Inicio');
  await shoot(page, `${browser.browserType().name()}-390-inicio-ojo`);
  await movement('havn').tap();
  await covered(sheet, 'the sheet of a movement');
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  await row('Cuenta remunerada').tap();
  await covered(page.getByRole('dialog', { name: 'Cuenta remunerada' }), 'the sheet of the savings');
  await page.goto(`${url}/budgets`);
  await main.getByText('Superado por').first().waitFor();
  await covered(main, 'Presupuestos');
  await shoot(page, `${browser.browserType().name()}-390-presupuestos-ojo`);
  await close();
}

/** On a computer, the cards of always. Turning a tablet changes from one to the other. */
async function computer(browser, url) {
  const { page, main, close } = await openPhone(browser, url, { viewport: { width: 1180, height: 820 } });
  await main.getByRole('heading', { name: 'Hola, Ana' }).waitFor();
  await main.getByText('Ver movimientos').first().waitFor();
  assert.equal(await page.locator('[data-movement]').count(), 0);
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.locator('[data-movement="bread"]').waitFor();
  assert.deepEqual(await misfits(page), []);
  await close();
}

const TESTS = { sizes, home, sheetAndBack, savings, budgets, eyeClosed, computer };

const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  await Promise.all(names.map(async (name) => {
    const browser = await playwright[name].launch();
    await Promise.all(Object.entries(TESTS).map(async ([title, test]) => {
      if (only && !only.includes(title)) return;
      try {
        await test(browser, app.url);
        console.log(name, title, 'ok');
      } catch (error) {
        console.log(name, title, error.stack ?? error);
        process.exitCode = 1;
      }
    }));
    await browser.close();
  }));
} finally {
  app.stop();
}
