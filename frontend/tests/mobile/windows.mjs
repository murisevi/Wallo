/** Every window where something is written, for the tests of closing them and of the keyboard. */
import { CATEGORIES, createBank } from './bank.mjs';

const today = new Date().toISOString().slice(0, 10);
const TOTALS = { currency: 'EUR', unconverted_currencies: [] };
const CHARGE = {
  id: 'gym', display_name: 'Gimnasio', merchant_key: 'x', direction: 'DBIT', source: 'manual', amount: '10.00',
  amount_min: null, amount_max: null, amount_type: 'fixed', currency: 'EUR', converted_amount: '10.00', monthly_equivalent: '10.00',
  periodicity: 'MONTHLY', anchor_type: 'FIXED_DOM', anchor_value: 1, weekend_mode: 'none', status: 'active', end_reason: null,
  user_confirmed: true, confidence: 1, occurrence_count: 2, first_seen_date: today, last_seen_date: today, next_predicted_date: today,
  previous_amount: null, price_changed_at: null, paused_at: null, ended_at: null, is_user_modified: false, is_installment: false,
  installment_total: null, installment_paid: null, installment_start_date: null, contract_end_date: null, category_id: null,
  category_name: null, category_icon: null, account_id: null, notes: null, signals: [], occurrences: [],
};
const GOAL = {
  id: 'trip', user_id: 'u', name: 'Viaje', icon: 'plane', color: '#3B82F6', target_amount: '100.00', current_amount: '10.00',
  monthly_contribution: null, deadline: null, priority: 0, status: 'active', completed_at: null, created_at: today, updated_at: today,
  percentage: 10, days_remaining: null, estimated_completion_date: null, pace_status: null, motivational_message: '', recent_contributions: [],
};
export const CONNECTION = {
  id: 'ib', broker: 'ibkr', query_id: '42', status: 'active', sync_status: 'idle', last_synced_at: new Date().toISOString(),
  last_report_date: today, history_from: today, history_complete: true, last_error_code: null, last_error_message: null,
  token_expires_at: null, empty_sections: [], needs_sync: false, is_demo: false,
};
const GETS = {
  '/dashboard/': {
    ...TOTALS, total_balance: '1', available_balance: '1', net_worth: '1', reserved_for_goals: '0', recent_transactions: [],
    upcoming_charges: [], accounts: [{ id: 'a', bank_name: 'Demo', currency: 'EUR', balance: '1.00', iban: null }],
    savings: [{ account_id: 'a', product: 'savings_account', bank_name: 'Revolut', bank_logo: null, balance: '10.00', currency: 'EUR', converted_balance: '10.00', corrected_on: null }],
  },
  '/goals/': {
    goals: [GOAL], total_saved: '10', total_target: '100', total_balance: '1', reserved_for_goals: '10', available_to_reserve: '1',
    active_count: 1, completed_count: 0,
  },
  '/recurring-charges/': { items: [CHARGE], summary: {
    ...TOTALS, monthly_expenses: '0', monthly_income: '0', monthly_net: '0', annual_expenses: '0', annual_income: '0',
    remaining_this_month_expenses: '0', remaining_this_month_income: '0', active_count: 1, suggested_count: 0, overdue_count: 0,
  } },
  '/recurring-charges/gym': CHARGE,
  '/investments/connection': CONNECTION,
  '/budgets/categories': CATEGORIES,
  '/banking/institutions': [{ name: 'Banco Norte', country: 'ES' }, { name: 'Nordbank', country: 'ES' }],
};

/**
 * Answers what is read at once, and what is changed when the test says: `held` has the
 * changes that wait, and each one is ended with what the server answers.
 */
export function slowServer() {
  const bank = createBank(20);
  const held = [];
  return {
    held,
    /** End the next change. */
    async end(answer) {
      const deadline = Date.now() + 5000;
      while (held.length === 0) {
        if (Date.now() > deadline) throw new Error('nothing was sent');
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      held.shift().resolve(answer);
    },
    answer(path, request) {
      // What the page asks by itself is not a change.
      if (path === '/investments/sync/automatic') return { json: CONNECTION };
      if (request.method() === 'GET' || path === '/transactions/search') {
        if (path in GETS) return { json: GETS[path] };
        if (path.startsWith('/banking/institutions')) return { json: GETS['/banking/institutions'] };
        if (path.startsWith('/transfers/')) return { json: [] };
        return path.startsWith('/transactions') || path.startsWith('/categories') ? bank.answer(path, request) : null;
      }
      return new Promise((resolve) => held.push({ path, method: request.method(), body: request.postDataJSON(), resolve }));
    },
  };
}

/**
 * `open` is from its page, `change` writes something, and `save` is its main button, with what
 * the window says while it saves. In `kept`, what was written.
 */
export const WINDOWS = [
  {
    name: 'Editar Presupuestos', path: 'budgets', open: (page) => page.getByRole('button', { name: 'Editar presupuestos' }).click(),
    field: (it) => it.getByRole('spinbutton').first(), value: '54321', save: 'Guardar Cambios', says: 'Guardando los cambios…',
  },
  {
    name: 'Nuevo Presupuesto', path: 'budgets',
    open: (page) => page.getByRole('button', { name: 'Nuevo presupuesto' }).filter({ visible: true }).click(),
    field: (it) => it.getByLabel(/Límite mensual/), value: '321', save: 'Crear Presupuesto', says: 'Creando el presupuesto…',
    before: async (it) => {
      // Once chosen, on a phone it is what opens the list again.
      if ((await it.getByRole('button', { name: /Cambiar$/ }).count()) === 0) await it.getByText('Ocio y deporte', { exact: true }).click();
    },
  },
  {
    name: 'Configurar objetivo', path: 'goals', opened: 'Nuevo objetivo',
    open: async (page) => {
      await page.getByRole('button', { name: 'Nuevo objetivo' }).filter({ visible: true }).first().click();
      await page.getByRole('button', { name: 'Otro...' }).click();
    },
    before: (it) => it.getByLabel(/Importe objetivo/).fill('100'),
    field: (it) => it.getByLabel(/Nombre/), value: 'Viaje largo', save: 'Crear objetivo', says: 'Creando el objetivo…',
  },
  {
    name: 'Editar objetivo', path: 'goals', open: (page) => page.getByRole('button', { name: 'Editar objetivo Viaje' }).click(),
    field: (it) => it.getByLabel(/Nombre/), value: 'Viaje largo', save: 'Guardar cambios', says: 'Guardando el objetivo…',
  },
  {
    name: 'Nuevo pago o cobro recurrente', path: 'recurring',
    open: (page) => page.getByRole('button', { name: 'Añadir recurrente' }).filter({ visible: true }).click(),
    before: (it) => it.getByLabel('Importe').fill('12'),
    field: (it) => it.getByLabel('Nombre'), value: 'Borrador', save: 'Guardar', says: 'Guardando el recurrente…',
  },
  {
    name: 'Gimnasio', path: 'recurring',
    open: async (page) => {
      await page.getByRole('button', { name: 'Ver detalles de Gimnasio' }).click();
      await page.getByRole('dialog').getByRole('button', { name: 'Editar' }).click();
    },
    field: (it) => it.getByLabel('Nombre'), value: 'Gimnasio nuevo', save: 'Guardar cambios', says: 'Guardando los cambios…',
    /** Escape and "Cancelar" leave its form, and not the window, when nothing has changed. */
    isForm: true,
  },
  {
    name: 'Gestionar conexión', path: 'investments',
    open: (page) => page.getByRole('button', { name: /conexión$/i }).filter({ visible: true }).first().click(),
    field: (it) => it.getByLabel('ID de consulta'), value: '3451234', save: 'Guardar cambios', says: 'Guardando los cambios…',
  },
  {
    name: 'Corregir saldo', path: 'dashboard',
    /** On a phone, from the sheet of the savings. */
    open: async (page) => {
      const correct = page.getByRole('button', { name: 'Corregir saldo' });
      const row = page.getByRole('button', { name: /^Cuenta remunerada/ });
      await correct.or(row).first().waitFor();
      if (!(await correct.isVisible())) await row.click();
      await correct.click();
    },
    field: (it) => it.getByRole('textbox'), value: '20,50', save: 'Guardar', says: 'Guardando el saldo…',
  },
];
