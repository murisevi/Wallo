/**
 * With the eye closed, no amount and no IBAN is read in what a person, a bank or an error
 * says, in any kind of digits: names, descriptions, references, categories and notices. After
 * npm run build, with Playwright and its browsers installed:
 *   node tests/privacy/names.mjs [webkit|chromium ...]
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { CATEGORIES, createBank } from '../mobile/bank.mjs';

const engines = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const IBAN = 'DK0000000000000000';
/** All of them invented. The third and the fourth, as the server leaves them after cleaning a name. */
const PRIVATE = ['49,90 €', IBAN, '123.45 Dkk', 'Dk0000000000000000', '１２３,４５ €', '€54321'];
/** With almost only letters, and the check digits that it needs. */
const LETTERS = (() => {
  const account = 'TEST12345ABCDEFGHIJKLMNOPQ1';
  const digits = Array.from(`${account}MT00`, (char) => parseInt(char, 36)).join('');
  return `MT${String(98n - (BigInt(digits) % 97n)).padStart(2, '0')}${account}`;
})();
const SECRET = /49,90|79,90|79,00|123[.,]45|54321|0{6}|TEST ?1234/i;
const NEUTRAL = 'No se pudo completar la operación. Inténtalo de nuevo.';
const PHONE = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' };
const COMPUTER = { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' };

const today = new Date().toISOString().slice(0, 10);
const charge = (index, status) => ({
  id: `${status}${index}`, display_name: `Gimnasio ${PRIVATE[index]}`, merchant_key: 'x', direction: 'DBIT', source: 'manual',
  amount: '10.00', amount_min: null, amount_max: null, amount_type: 'fixed', currency: 'EUR', converted_amount: '10.00',
  monthly_equivalent: '10.00', periodicity: 'MONTHLY', anchor_type: 'FIXED_DOM', anchor_value: 1, weekend_mode: 'none', status,
  end_reason: null, user_confirmed: true, confidence: 1, occurrence_count: 2, first_seen_date: today, last_seen_date: today,
  next_predicted_date: today, previous_amount: null, price_changed_at: null, paused_at: null, ended_at: null,
  is_user_modified: false, is_installment: false, installment_total: null, installment_paid: null, installment_start_date: null,
  contract_end_date: null, category_id: null, category_name: null, category_icon: null, account_id: null,
  notes: `Me cobran ${PRIVATE[0]} en ${IBAN}`, signals: [], occurrences: [],
});
const charges = ['active', 'suggested', 'paused'].flatMap((status) => PRIVATE.map((_, index) => charge(index, status)));
const goal = (index) => ({
  id: `g${index}`, user_id: 'u', name: `Viaje ${PRIVATE[index]}`, icon: 'plane', color: '#3B82F6', target_amount: '100', current_amount: '10',
  monthly_contribution: null, deadline: null, priority: 0, status: 'active', completed_at: null, created_at: today, updated_at: today,
  percentage: 10, days_remaining: null, estimated_completion_date: null, pace_status: null, motivational_message: '',
  recent_contributions: [{ id: `c${index}`, goal_id: `g${index}`, amount: '10', note: `De ${IBAN}`, created_at: today }],
});

/** The same answers as the other tests, with names that say too much. */
function answer(first) {
  const person = { name: '79,90€ Prueba', full_name: '79,90€ Prueba', email: 'ana@example.com', currency: 'EUR' };
  const totals = { currency: 'EUR', unconverted_currencies: [] };
  return (path, request) => {
    if (path === '/auth/me') return { json: { id: 'u', ...person } };
    if (path === '/auth/profile') return { json: { id: 'u', timezone: '', ...person } };
    if (path === '/dashboard/') {
      return { json: {
        ...totals, total_balance: '1', available_balance: '1', net_worth: '1', reserved_for_goals: '0', savings: [],
        recent_transactions: [], upcoming_charges: [charge(first, 'active')], active_goal: goal(first),
        accounts: [{ id: 'a', bank_name: 'Demo', name: `Nómina ${PRIVATE[first]}`, currency: 'EUR', balance: '1.00', iban: null }],
      } };
    }
    if (path === '/recurring-charges/') {
      return { json: { items: charges, summary: {
        ...totals, monthly_expenses: '0', monthly_income: '0', monthly_net: '0', annual_expenses: '0', annual_income: '0',
        remaining_this_month_expenses: '0', remaining_this_month_income: '0', active_count: PRIVATE.length, suggested_count: PRIVATE.length, overdue_count: 0,
      } } };
    }
    if (path === '/recurring-charges/cold-start-hints') return { json: [] };
    const found = charges.find(({ id }) => path.startsWith(`/recurring-charges/${id}`));
    if (found) return { json: request.method() === 'GET' ? found : { ...found, status: 'active' } };
    if (path === '/goals/') {
      return { json: {
        goals: PRIVATE.map((_, index) => goal(index)), total_saved: '40', total_target: '400', total_balance: '1', reserved_for_goals: '40',
        available_to_reserve: '1', active_count: PRIVATE.length, completed_count: 0,
      } };
    }
    // To open the page of a bank, which fails and says why.
    if (path.startsWith('/banking/') && request.method() === 'POST') return { status: 502, json: { detail: 'Ejemplo 79,00 € y 49,90 EUR' } };
    return null;
  };
}

/** What can be read: texts, labels and options, and the fields that do not show dots. */
function readable(page) {
  return page.evaluate(() => {
    const found = [document.body.innerText, document.title];
    for (const element of document.querySelectorAll('[title], [aria-label], option')) {
      found.push(element.title, element.ariaLabel ?? '', element.textContent);
    }
    for (const field of document.querySelectorAll('input:not([data-amount-input]), textarea')) {
      if (getComputedStyle(field).webkitTextSecurity !== 'disc') found.push(field.value);
    }
    return found.join('\n').normalize('NFKC');
  });
}

async function nothingIsRead(page, what) {
  const text = await readable(page);
  assert.deepEqual(text.split('\n').filter((line) => SECRET.test(line)), [], what);
}

/** What the bank says of a movement, the categories of the user, and why something failed. */
async function movementsAreCovered(browser, url, isPhone) {
  const bank = createBank(20);
  const own = { ...CATEGORIES[3], name: 'Viaje 54321 €', display_name: 'Viaje 54321 €', is_custom: true };
  const says = ['Cobro 54321 DKK', '€49,90', 'Comercio dk0000000000000000', 'Tienda 1365 １２３,４５ €',
    'Pago 54321    EUR', 'Ingreso DKK     54321', `IBAN: ${LETTERS.match(/.{1,4}/g).join(' ')}`, `Ref ${LETTERS}`];
  bank.movements = bank.movements.map((one, index) => ({
    ...one,
    description: says[index % says.length],
    creditor_name: [...PRIVATE, ...says.slice(4)][index % (PRIVATE.length + 4)],
    debtor_name: 'Ana ٥٤٣٢١ €'.replace('٥٤٣٢١', index % 2 ? '٥٤٣٢١' : '５４３２１'),
    entry_reference: index % 2 ? 'Ref ES0000000000000000004567' : says[6],
    bank_transaction_code: index % 2 ? 'PAGO kr     54321' : 'PAGO 54321 \n\t  kr',
    recurring_display_name: one.recurring_display_name && 'Gimnasio 54321',
    ...(one.category?.id === own.id && { category: own, category_display_name: own.display_name }),
    ...(one.suggested_category && { suggested_category: own, suggested_category_display_name: own.display_name }),
    ...(one.refund?.category && { refund: { ...one.refund, category: own } }),
  }));
  bank.unconfirmed = bank.unconfirmed.map((one) => ({ ...one, name: says[0], suggested_category: own }));
  const closed = await newPage(browser, url, isPhone ? PHONE : COMPUTER);
  const { page } = closed;
  page.setDefaultTimeout(15_000);
  closed.answer = (path, request) => {
    if (path === '/categories/') return { json: [...CATEGORIES.slice(0, 3), own, ...CATEGORIES.slice(4)] };
    if (request.method() === 'GET' || path === '/transactions/search') return bank.answer(path, request);
    return { status: 400, json: { detail: 'Ejemplo 79,00 € DK0000000000000000' } };
  };
  await page.addInitScript(() => localStorage.setItem('wallo:hide_amounts', '1'));
  const nothingIn = (what) => nothingIsRead(page, `${what}, ${isPhone ? 'phone' : 'computer'}`);
  const dialog = page.locator('dialog[open]');
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  await page.goto(`${url}/transactions`);
  await page.getByText('Cobro •••• DKK').first().waitFor();
  assert.ok((await readable(page)).includes('Tienda 1365 •••• €'), 'the number of a shop is still read');
  const rowsRead = await readable(page);
  for (const covered of ['Pago •••• EUR', 'Ingreso DKK ••••', 'IBAN: **** OPQ1', 'Ref **** OPQ1']) {
    assert.ok(rowsRead.includes(covered), `${covered} is in the list`);
  }
  await nothingIn('the movements');

  if (isPhone) {
    const rows = page.locator('[data-movement]');
    for (const id of ['bread', 'lumen', 'refund', 'music']) {
      await page.locator(`[data-movement="${id}"]`).tap();
      await dialog.locator('summary').tap();
      await nothingIn(`the sheet of ${id}`);
      if (id === 'lumen') {
        await dialog.getByRole('button', { name: /^Confirmar/ }).tap();
        await dialog.getByText(NEUTRAL).waitFor();
        await nothingIn('the error of a sheet');
        await dialog.getByRole('button', { name: 'Elegir categoría' }).tap();
      }
      if (id === 'refund') {
        await dialog.getByRole('button', { name: /^No es una devolución/ }).tap();
        await dialog.getByText(NEUTRAL).waitFor();
        await nothingIn('the error of a refund');
      }
      if (id !== 'lumen') {
        await page.keyboard.press('Escape');
        await dialog.waitFor({ state: 'detached' });
        continue;
      }
      // It opens with the suggestion, and the list is behind "Cambiar".
      await nothingIn('the suggested category');
      await picker.getByRole('button', { name: /Cambiar$/ }).tap();
      await nothingIn('the categories');
      await picker.getByText('Transporte').tap();
      await picker.getByRole('button', { name: 'Guardar' }).tap();
      await picker.getByText(NEUTRAL).waitFor();
      await nothingIn('choosing a category, and its error');
      await page.reload();
      await rows.first().waitFor();
      if (await dialog.count()) await page.keyboard.press('Escape');
      await dialog.first().waitFor({ state: 'detached' });
    }
    await page.locator('header').getByRole('button', { name: 'Filtros' }).tap();
    await nothingIn('the filters');
    await page.goto(`${url}/transactions?category_id=${own.id}`);
    await page.getByText(/^Viaje ••••/).first().waitFor();
    await nothingIn('a filter that is on');
  } else {
    // Only one is open at a time. The fifth is the one with a suggestion.
    for (const index of [0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 4]) {
      await page.locator('tbody tr.cursor-pointer').nth(index).getByRole('button', { name: 'Ver detalles' }).click();
      await nothingIn(`the details of ${index}`);
    }
    await page.getByRole('button', { name: 'Elegir categoría' }).click();
    await dialog.getByText('Transporte').click();
    await dialog.getByRole('button', { name: 'Guardar' }).click();
    await dialog.getByText(NEUTRAL).waitFor();
    await nothingIn('choosing a category, and its error');
  }
  await page.context().close();
}

/** The budgets and the reports, which draw the categories of the user. */
async function categoriesAreCovered(browser, url, isPhone) {
  const name = 'Viaje 54321 €';
  const closed = await newPage(browser, url, isPhone ? PHONE : COMPUTER);
  const { page } = closed;
  page.setDefaultTimeout(15_000);
  const month = new Date();
  const totals = { currency: 'EUR', unconverted_currencies: [] };
  closed.answer = (path, request) => {
    if (path === '/budgets/' && request.method() === 'GET') {
      return { json: {
        ...totals, month: month.getMonth() + 1, year: month.getFullYear(), total_limit: '100.00', total_spent: '40.00', percentage: 40,
        total_available: '60.00', status: 'DENTRO DEL LÍMITE', comparison_message: 'Llevas １２３,４５ €', pending_count: 0,
        budgets: [{
          id: 'b', category_id: 'c', category_name: name, category_icon: 'car', category_color: '#3B82F6', amount_limit: '100.00',
          amount_spent: '40.00', percentage: 40, month: month.getMonth() + 1, year: month.getFullYear(),
        }],
      } };
    }
    if (path.startsWith('/budgets/') && request.method() !== 'GET') return { status: 400, json: { detail: 'Ejemplo 79,00 €' } };
    if (path === '/reports/overview') {
      const categories = [{ category_id: 'c', name, display_name: name, amount: '40.00', percentage: 100, color: '#3B82F6' }];
      return { json: {
        spending: { total_spending: '40.00', unassigned_refunds: '0', categories }, income: { period: 'month', total_income: '40.00', categories },
        income_vs_expenses: { data_points: [] }, transfers: { count: 0, amount: '0' }, unconverted_currencies: [], pending_count: 0,
        balance: { period: 'month', data_points: [], start_balance: '0', end_balance: '0', total_change: '0', total_change_percent: 0 },
      } };
    }
    if (path === '/reports/cashflow') {
      return { json: {
        income: [{ category_id: 'i', label: 'Nómina １２３,４５ €', amount: '40.00', color: '#10B981' }],
        expenses: [{ category_id: 'c', label: name, amount: '40.00', color: '#3B82F6' }],
        unassigned_refunds: '0',
        invested: '0',
        left_in_accounts: '0',
      } };
    }
    return null;
  };
  await page.addInitScript(() => localStorage.setItem('wallo:hide_amounts', '1'));
  await page.goto(`${url}/budgets`);
  await page.getByText('Viaje •••• €').first().waitFor();
  await nothingIsRead(page, 'the budgets');
  await page.getByRole('button', { name: 'Editar Presupuestos' }).click();
  const dialog = page.locator('dialog[open]');
  await dialog.locator('input').first().fill('7');
  await dialog.getByRole('button', { name: 'Guardar Cambios' }).click();
  await dialog.getByText(NEUTRAL).waitFor();
  await nothingIsRead(page, 'editing the budgets, and its error');
  await page.goto(`${url}/reports`);
  await page.getByText('Viaje •••• €').first().waitFor();
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await page.locator('[data-chart] text').first().waitFor();
  await nothingIsRead(page, 'the reports');
  await page.context().close();
}

async function namesAreCovered(browser, url, where, options, first) {
  const closed = await newPage(browser, url, options);
  const { page } = closed;
  page.setDefaultTimeout(15_000);
  closed.answer = answer(first);
  await page.addInitScript(() => localStorage.setItem('wallo:hide_amounts', '1'));
  const isPhone = where === 'phone';
  const nothingIn = (what) => nothingIsRead(page, `${what}, ${where}, ${PRIVATE[first]}`);
  const dialog = page.locator('dialog[open]');

  await page.goto(`${url}/dashboard`);
  await page.getByText('Gimnasio').or(page.getByText('Nombre oculto')).first().waitFor();
  await nothingIn('Inicio');
  if (isPhone) {
    await page.getByRole('button', { name: 'Más', exact: true }).tap();
    await dialog.getByText('Próximo').waitFor();
    await nothingIn('Más');
  }

  await page.goto(`${url}/recurring`);
  const series = page.getByRole('button', { name: /^Ver detalles de/ });
  await series.first().waitFor();
  await nothingIn('the recurring charges');
  await series.nth(first).click();
  await dialog.getByRole('button', { name: 'Editar' }).click();
  await nothingIn('a recurring charge and its form');
  await page.keyboard.press('Escape');
  await dialog.getByRole('button', { name: 'Fusionar' }).click();
  await dialog.getByRole('button', { name: 'Eliminar' }).click();
  await nothingIn('merging and removing it');
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'detached' });
  await page.getByRole('button', { name: 'Calendario' }).click();
  await nothingIn('the calendar');
  await page.getByRole('button', { name: /Por revisar/ }).click();
  await nothingIn('what is to be reviewed');
  await page.getByRole('button', { name: 'Confirmar' }).nth(first).click();
  await page.getByText(/confirmado$/).waitFor();
  await nothingIn('the notice of a recurring charge');
  await page.getByRole('button', { name: /Archivo/ }).click();
  await nothingIn('the archive');

  await page.goto(`${url}/goals`);
  await page.getByRole('button', { name: 'Ver historial' }).nth(first).click();
  await nothingIn('the goals');
  for (const name of [/^Editar objetivo/, /^Eliminar objetivo/]) {
    await page.getByRole('button', { name }).nth(first).click();
    await nothingIn(`${name}`);
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
  }

  await page.goto(`${url}/settings`);
  await page.getByRole('button', { name: 'Renovar' }).click();
  await page.getByText('No se pudo abrir la página del banco').waitFor();
  await nothingIn('Ajustes and its notice');
  await page.context().close();
}

const app = await startApp();
try {
  const results = await Promise.allSettled(engines.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      await Promise.all([true, false].flatMap((isPhone) => [
        movementsAreCovered(browser, app.url, isPhone),
        categoriesAreCovered(browser, app.url, isPhone),
      ]));
      await Promise.all(PRIVATE.flatMap((_, first) => [
        namesAreCovered(browser, app.url, 'phone', PHONE, first),
        ...(first < 2 ? [namesAreCovered(browser, app.url, 'computer', COMPUTER, first)] : []),
      ]));
    } finally {
      await browser.close();
    }
  }));
  for (const [index, { status, reason }] of results.entries()) {
    console.log(engines[index], status === 'fulfilled' ? 'ok' : reason);
    if (status !== 'fulfilled') process.exitCode = 1;
  }
} finally {
  app.stop();
}
