/** An invented bank with thousands of movements, for the browser tests: it is their server. */
const PAGE = 20;

const category = (id, display_name, icon, color, type = 'expense', quick_order = null) => ({
  id, name: display_name, display_name, icon, color, type, is_custom: false, selectable: true, budgetable: true,
  description: '', aliases: [], quick_order,
});
export const CATEGORIES = [
  category('food', 'Supermercado y alimentación', 'shopping-cart', '#22C55E', 'expense', 1),
  category('bars', 'Bares y restaurantes', 'utensils', '#F97316', 'expense', 2),
  category('transport', 'Transporte', 'car', '#3B82F6', 'expense', 3),
  category('fun', 'Ocio y deporte', 'gamepad-2', '#EC4899', 'expense', 4),
  category('clothes', 'Ropa y calzado', 'shirt', '#A855F7', 'expense', 5),
  category('salary', 'Sueldo', 'banknote', '#0EA5E9', 'income', 1),
];
const byId = (id) => CATEGORIES.find((one) => one.id === id) ?? null;

const account = (id, bank_name, iban, currency, balance_amount, converted_balance) => ({
  id, bank_name, iban, currency, balance_amount, converted_balance, name: 'ANA PÉREZ', account_type: 'CACC',
  balance_type: 'CLBD', last_synced_at: new Date().toISOString(),
});
export const ACCOUNTS = [
  account('norte', 'Banco Norte', 'ES0000000000000000004821', 'EUR', '1234567.89', '1234567.89'),
  account('nord', 'Nordbank', 'DK0000000000009305', 'DKK', '2410.75', '323.18'),
  account('largo', 'Caja Rural de Ahorros y Monte de Piedad de las Islas', 'ES0000000000000000000177', 'EUR', '-75.20', '-75.20'),
];

const SHOPS = [
  ['Panadería La Espiga', 'food'], ['Metro Billete', 'transport'], ['Restaurante El Olivo', 'bars'],
  ['Cine Lumen', 'fun'], ['Zapatería Paso', 'clothes'], ['Mercado Central', 'food'],
];

/** `daysAgo` in the calendar of this computer, as a bank writes it. */
export function dayOf(daysAgo) {
  const date = new Date();
  date.setDate(date.getDate() - daysAgo);
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map((part) => String(part).padStart(2, '0')).join('-');
}

function movement(id, daysAgo, values = {}) {
  const { amount = '-12.40', currency = 'EUR', category: categoryId = null, suggested = null, account: accountId = 'norte', ...rest } = values;
  const owner = ACCOUNTS.find((one) => one.id === accountId);
  const chosen = byId(categoryId);
  const suggestion = byId(suggested);
  return {
    id, account_id: accountId, entry_reference: `ref-${id}`, amount, amount_eur: currency === 'EUR' ? amount : (Number(amount) / 7.46).toFixed(2),
    currency, date: dayOf(daysAgo), value_date: dayOf(daysAgo), description: 'Comercio', debtor_name: null, creditor_name: null,
    credit_debit_indicator: Number(amount) < 0 ? 'DBIT' : 'CRDT', bank_transaction_code: 'CARD_PAYMENT', merchant_category_code: null,
    status: 'BOOK', account_iban: owner.iban, has_merchant: true, correction_scope: 'merchant_default',
    category_id: categoryId, category: chosen, category_name: chosen?.name ?? null, category_display_name: chosen?.display_name ?? null,
    category_icon: chosen?.icon ?? null, categorization_method: chosen ? 'global_dict' : null, confidence_score: chosen ? 0.9 : null,
    is_manually_corrected: false, suggested_category_id: suggested, suggested_category: suggestion,
    suggested_category_name: suggestion?.name ?? null, suggested_category_display_name: suggestion?.display_name ?? null,
    suggested_category_icon: suggestion?.icon ?? null, suggested_categorization_method: suggestion ? 'merchant_suggested' : null,
    suggested_confidence_score: suggestion ? 0.6 : null, transfer: null, is_cancelled: false, refund: null,
    recurring_charge_id: null, recurring_display_name: null, recurring_status: null, ...rest,
  };
}

const LONG = 'TRANSFERENCIA INMEDIATA A FAVOR DE COMUNIDAD DE PROPIETARIOS EDIFICIO LAS ACACIAS REF 000000000012345678';

/** One of each kind first, and then as many as asked, about five each day. */
function movements(count) {
  const charge = { transaction_id: 'shoes', amount: '-79.90', currency: 'EUR', date: dayOf(6) };
  const half = (transaction_id, bank_name, amount) => ({ transaction_id, bank_name, currency: 'EUR', amount, date: dayOf(2), description: 'Traspaso' });
  const special = [
    movement('bread', 0, { description: 'Panadería La Espiga', amount: '-4.80', category: 'food' }),
    movement('metro', 0, { description: 'Metro Billete', amount: '-12.20', category: 'transport', status: 'PDNG' }),
    movement('olivo', 1, { description: 'Restaurante El Olivo', amount: '-46.50', category: 'bars' }),
    movement('havn', 1, { description: 'Café Havn', amount: '-86.00', currency: 'DKK', account: 'nord', category: 'bars' }),
    movement('lumen', 1, { description: 'Tienda Lumen', amount: '-32.90', suggested: 'fun' }),
    movement('payroll', 2, { description: 'Nómina Taller Alba', amount: '1980.00', category: 'salary' }),
    movement('moved', 2, {
      description: 'Traspaso a Nordbank', amount: '-300.00',
      transfer: { id: 't1', status: 'active', reason: 'own_name', product: null, outflow: half('moved', 'Banco Norte', '-300.00'), inflow: half('other', 'Nordbank', '300.00') },
    }),
    movement('music', 2, { description: 'Música Onda', amount: '-10.99', category: 'fun', recurring_charge_id: 'r1', recurring_display_name: 'Música Onda', recurring_status: 'active' }),
    movement('refund', 3, {
      description: 'Zapatería Paso', amount: '39.90',
      refund: { kind: 'refund', refund_id: 'refund', can_reject: true, category: byId('clothes'), is_unassigned: false, other: charge },
    }),
    movement('cancelled', 3, { description: 'Hotel Bruma', amount: '-120.00', is_cancelled: true, status: 'CNCL' }),
    movement('unknown', 3, { description: 'XK 0092 PAGO', amount: '-7.15', correction_scope: 'single_only' }),
    movement('long', 4, { description: LONG, amount: '-1234567.89', category: 'food', account: 'largo' }),
    movement('longdkk', 4, { description: LONG, amount: '-1234567.89', currency: 'DKK', account: 'nord' }),
  ];
  const rest = Array.from({ length: Math.max(0, count - special.length) }, (_, index) => {
    const [description, categoryId] = SHOPS[index % SHOPS.length];
    return movement(`m${index}`, 5 + Math.floor(index / 5), {
      description, category: categoryId, amount: `-${3 + (index % 90)}.${String(index % 100).padStart(2, '0')}`,
    });
  });
  return [...special, ...rest].slice(0, Math.max(count, 0));
}

/** What the server says. `movements` can be changed to make something happen in the bank. */
export function createBank(count = 200) {
  const bank = {
    movements: movements(count),
    unconfirmed: ['lumen', 'unknown'].map((id) => {
      const { description, date, amount, currency, suggested_category, correction_scope } = movements(20).find((one) => one.id === id);
      return { transaction_id: id, name: description, date, amount, currency, movements: 1, suggested_category, correction_scope };
    }),
    add: (id, daysAgo, values) => bank.movements.unshift(movement(id, daysAgo, values)),
    setCategory(id, categoryId) {
      bank.movements = bank.movements.map((one) => {
        if (one.id !== id) return one;
        const chosen = byId(categoryId);
        return {
          ...one, category_id: categoryId, category: chosen, category_name: chosen?.name ?? null,
          category_display_name: chosen?.display_name ?? null, categorization_method: 'manual',
        };
      });
      bank.unconfirmed = bank.unconfirmed.filter((one) => one.transaction_id !== id);
    },
    list(filters) {
      const matchesCountsAs = (one) => {
        if (!filters.counts_as) return true;
        if (one.is_cancelled || one.transfer) return false;
        if (filters.counts_as === 'unassigned_refund') return Boolean(one.refund?.is_unassigned);
        if (filters.counts_as === 'expense') {
          return Number(one.amount) < 0 || Boolean(one.refund && !one.refund.is_unassigned);
        }
        if (filters.counts_as === 'income') return Number(one.amount) > 0 && !one.refund;
        return true;
      };
      const wanted = bank.movements.filter((one) =>
        (!filters.account_id || one.account_id === filters.account_id) &&
        (!filters.merchant_of || one.id === filters.merchant_of) &&
        (!filters.category_id || (filters.category_id === 'uncategorized' ? !one.category_id
          : filters.category_id === 'transfers' ? one.transfer : one.category_id === filters.category_id)) &&
        matchesCountsAs(one) &&
        (!filters.date_from || one.date >= filters.date_from) && (!filters.date_to || one.date <= filters.date_to) &&
        (!filters.search || one.description.toLowerCase().includes(filters.search.toLowerCase())));
      const page = Number(filters.page ?? 1);
      return {
        transactions: wanted.slice((page - 1) * PAGE, page * PAGE), total: wanted.length, page, page_size: PAGE,
        total_pages: Math.max(1, Math.ceil(wanted.length / PAGE)),
      };
    },
    /** For `answer` in app.mjs. */
    answer(path, request) {
      const body = () => request.postDataJSON();
      const [, id] = /^\/(?:transactions|categories\/transactions)\/([^/]+)/.exec(path) ?? [];
      if (path === '/transactions/') return { json: bank.list(Object.fromEntries(new URL(request.url()).searchParams)) };
      if (path === '/transactions/search') return { json: bank.list(body()) };
      if (path === '/banking/accounts') return { json: ACCOUNTS };
      if (path === '/categories/') return { json: CATEGORIES };
      if (path === '/categories/unconfirmed') return { json: bank.unconfirmed };
      if (path === '/categories/suggestions/accept') {
        const { suggestions } = body();
        for (const { transaction_id, category_id } of suggestions) bank.setCategory(transaction_id, category_id);
        return { json: { accepted: suggestions.length, skipped: 0, also_updated: 0 } };
      }
      if (id && ['PATCH', 'PUT', 'POST'].includes(request.method()) && body()?.category_id !== undefined) {
        bank.setCategory(id, body().category_id);
        return { json: { transaction_id: id, also_updated: 3 } };
      }
      if (path.startsWith('/refunds/')) {
        const { rejected } = body();
        const one = bank.movements.find((each) => path.endsWith(`/${each.id}`));
        one.refund = { ...one.refund, kind: rejected ? 'rejected' : 'refund' };
        return { status: 204 };
      }
      return null;
    },
  };
  return bank;
}
