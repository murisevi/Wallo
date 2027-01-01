/**
 * With the eye closed, a name that somebody wrote with an amount or an IBAN is not read
 * anywhere: recurring charges, goals, accounts, the greeting and the notices. After npm run
 * build, with Playwright and its browsers installed:
 *   node tests/privacy/names.mjs [webkit|chromium ...]
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';

const engines = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const IBAN = 'DK0000000000000000';
/** All of them invented. The last two are as the server leaves them after cleaning a name. */
const PRIVATE = ['49,90 €', IBAN, '123.45 Dkk', 'Dk0000000000000000'];
const SECRET = /49,90|79,90|79,00|123\.45|0{6}/i;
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
        remaining_this_month_expenses: '0', remaining_this_month_income: '0', active_count: 4, suggested_count: 4, overdue_count: 0,
      } } };
    }
    if (path === '/recurring-charges/cold-start-hints') return { json: [] };
    const found = charges.find(({ id }) => path.startsWith(`/recurring-charges/${id}`));
    if (found) return { json: request.method() === 'GET' ? found : { ...found, status: 'active' } };
    if (path === '/goals/') {
      return { json: {
        goals: PRIVATE.map((_, index) => goal(index)), total_saved: '40', total_target: '400', total_balance: '1', reserved_for_goals: '40',
        available_to_reserve: '1', active_count: 4, completed_count: 0,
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
    return found.join('\n');
  });
}

async function namesAreCovered(browser, url, where, options, first) {
  const closed = await newPage(browser, url, options);
  const { page } = closed;
  closed.answer = answer(first);
  await page.addInitScript(() => localStorage.setItem('wallo:hide_amounts', '1'));
  const isPhone = where === 'phone';
  const nothingIn = async (what) => {
    const text = await readable(page);
    const leaks = text.split('\n').filter((line) => SECRET.test(line));
    assert.deepEqual(leaks, [], `${what}, ${where}, ${PRIVATE[first]}`);
  };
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
