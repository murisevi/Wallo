import assert from 'node:assert/strict';
import { it } from 'node:test';
import { UNAUTHORIZED_EVENT } from '@/lib/api';
import { setToken } from '@/lib/auth';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { endSession, rotateSession, signOut, startSession, watchSession } from '@/lib/session';
import {
  countsAsLabel,
  quickRanges,
  rangeLabel,
  readTransactionFilters,
  transactionsHref,
  unconfirmedOf,
} from '@/lib/transaction-filters';
import {
  applyTransactionFilters,
  createViewHistory,
  emptyTransactionsMessage,
  restoreReturnFocus,
  transactionsViewHistory,
  type FocusableElement,
  type HistoryLikeWindow,
} from '@/lib/transactions-view';
import { deliverStorageEvents, installBrowser, inTab, openTab, requests } from './browser';

const read = (href: string) => readTransactionFilters(new URL(href, 'http://wallo').searchParams);

it('reads from an address the same URL-safe filters and omits private search', () => {
  const filters = {
    accountId: 'revolut-dkk',
    search: 'café & té',
    categoryId: 'uncategorized',
    dateFrom: '2026-12-01',
    dateTo: '2026-12-31',
    page: 3,
  };
  const href = transactionsHref(filters);
  assert.ok(!href.includes('search='), 'search must not leak into URL');
  assert.deepEqual(read(href), {
    accountId: 'revolut-dkk',
    categoryId: 'uncategorized',
    dateFrom: '2026-12-01',
    dateTo: '2026-12-31',
    page: 3,
  });
});

it('keeps the address clean without filters', () => {
  assert.equal(transactionsHref({}), '/transactions');
  assert.equal(transactionsHref({ search: '', page: 1 }), '/transactions');
  assert.equal(transactionsHref({ search: 'clínica privada', page: 1 }), '/transactions');
  assert.equal(transactionsHref({ accountId: 'a' }), '/transactions?account_id=a');
});

it('understands the links of budgets and reports', () => {
  assert.deepEqual(
    read('/transactions?category_id=c&date_from=2026-01-01&date_to=2026-01-31&counts_as=expense'),
    {
      page: 1,
      categoryId: 'c',
      dateFrom: '2026-01-01',
      dateTo: '2026-01-31',
      countsAs: 'expense',
    },
  );
  assert.deepEqual(
    read('/transactions?date_from=2026-01-01&date_to=2026-01-31&counts_as=unassigned_refund'),
    {
      page: 1,
      dateFrom: '2026-01-01',
      dateTo: '2026-01-31',
      countsAs: 'unassigned_refund',
    },
  );
  assert.deepEqual(read('/transactions?counts_as=bogus'), { page: 1 });
  assert.equal(countsAsLabel('expense'), 'Solo gastos y devoluciones');
  assert.equal(countsAsLabel('income'), 'Solo ingresos');
  assert.equal(countsAsLabel('unassigned_refund'), 'Devoluciones sin asignar');
});

it('sends counts_as on both GET /transactions/ and POST /transactions/search', () => {
  installBrowser();
  const client = createQueryClient();
  const base = { categoryId: 'c1', dateFrom: '2026-01-01', dateTo: '2026-01-31', countsAs: 'expense' as const };
  void client.prefetchQuery(queries.transactions(base));
  void client.prefetchQuery(queries.transactions({ ...base, search: 'café' }));

  assert.match(requests[0].path, /[?&]counts_as=expense(&|$)/);
  assert.equal((requests[1].body as { counts_as?: string }).counts_as, 'expense');
  client.clear();
});

it('opens what is waiting in the shop of a movement, on any of its pages', () => {
  const href = transactionsHref({ ...unconfirmedOf('m1'), page: 2 });
  assert.equal(href, '/transactions?category_id=uncategorized&merchant_of=m1&page=2');
  assert.deepEqual(read(href), { page: 2, categoryId: 'uncategorized', merchantOf: 'm1' });
});

it('asks for the movements of that shop, also with a text to search', () => {
  installBrowser();
  const client = createQueryClient();
  void client.prefetchQuery(queries.transactions(unconfirmedOf('m1')));
  void client.prefetchQuery(queries.transactions({ ...unconfirmedOf('m1'), search: 'té' }));

  assert.match(requests[0].path, /[?&]merchant_of=m1(&|$)/);
  assert.equal((requests[1].body as { merchant_of?: string }).merchant_of, 'm1');
  client.clear();
});

it('takes a page that makes no sense for the first one', () => {
  for (const page of ['0', '-2', '1.5', 'x', '']) {
    assert.equal(read(`/transactions?page=${page}`).page, 1);
  }
});

it('asks once for the movements of an account, when its card is about to be opened', () => {
  installBrowser();
  const client = createQueryClient();
  const filters = read(transactionsHref({ accountId: 'revolut-dkk' }));

  void client.prefetchQuery(queries.transactions(filters)); // lib/prefetch.ts
  void client.prefetchQuery(queries.transactions({ ...filters, pageSize: 20 })); // The page

  assert.deepEqual(
    requests.map((request) => request.path),
    ['/transactions/?account_id=revolut-dkk&page=1&page_size=20'],
  );
  client.clear();
});

it('converts the balances of the accounts again when the main currency changes', async () => {
  const client = createQueryClient();
  const { queryKey } = queries.accounts();
  client.setQueryData(queryKey, []);

  await invalidateAfter(client, 'profile');

  assert.equal(client.getQueryState(queryKey)?.isInvalidated, true);
  client.clear();
});

it('keeps merchantOf on Apply for text or dates, and exits the shop when category changes', () => {
  const shopView = unconfirmedOf('m1');

  assert.deepEqual(
    applyTransactionFilters(shopView, {
      search: '',
      categoryId: 'uncategorized',
      dateFrom: '',
      dateTo: '',
    }),
    {
      accountId: undefined,
      categoryId: 'uncategorized',
      countsAs: undefined,
      dateFrom: undefined,
      dateTo: undefined,
      merchantOf: 'm1',
      search: undefined,
      page: 1,
    },
  );

  assert.deepEqual(
    applyTransactionFilters(shopView, {
      search: '  Tienda  ',
      categoryId: 'uncategorized',
      dateFrom: '2026-11-01',
      dateTo: '2026-11-30',
    }),
    {
      accountId: undefined,
      categoryId: 'uncategorized',
      countsAs: undefined,
      dateFrom: '2026-11-01',
      dateTo: '2026-11-30',
      merchantOf: 'm1',
      search: 'Tienda',
      page: 1,
    },
  );

  for (const nextCategory of ['', 'transfers', 'cat-ocio']) {
    const applied = applyTransactionFilters(shopView, {
      search: '',
      categoryId: nextCategory,
      dateFrom: '',
      dateTo: '',
    });
    assert.equal(applied.merchantOf, undefined);
    assert.equal(applied.categoryId, nextCategory || undefined);
  }
});

it('distinguishes a search with no matches from a shop that has no gaps left', () => {
  const base = unconfirmedOf('m1');
  assert.equal(
    emptyTransactionsMessage({ accountGone: false, pageGone: false, filters: base }),
    'Este comercio ya no tiene movimientos sin categoría.',
  );
  for (const narrowed of [
    { ...base, search: 'Tienda' },
    { ...base, dateFrom: '2026-11-01' },
    { ...base, dateTo: '2026-11-30' },
    { ...base, accountId: 'acc-dkk' },
  ]) {
    assert.equal(
      emptyTransactionsMessage({ accountGone: false, pageGone: false, filters: narrowed }),
      'No se encontraron transacciones con los filtros actuales.',
    );
  }
});

it('preserves per-entry scroll, expansion, shop name and search across Back and Forward without leaking to URL or history.state', () => {
  interface Entry {
    state: unknown;
    url: string;
  }
  const stack: Entry[] = [{ state: null, url: '/transactions' }];
  let idx = 0;
  const win: HistoryLikeWindow = {
    location: { pathname: '/transactions', search: '' },
    history: {
      get state() {
        return stack[idx].state;
      },
      pushState(state, _unused, url) {
        const next = new URL(String(url), 'https://wallo.test');
        stack.splice(idx + 1);
        stack.push({ state, url: next.pathname + next.search });
        idx = stack.length - 1;
        win.location.pathname = next.pathname;
        win.location.search = next.search;
      },
      replaceState(state, _unused, url) {
        const next = new URL(String(url ?? win.location.pathname + win.location.search), 'https://wallo.test');
        stack[idx] = { state, url: next.pathname + next.search };
        win.location.pathname = next.pathname;
        win.location.search = next.search;
      },
    },
  };
  const go = (delta: number) => {
    idx += delta;
    const next = new URL(stack[idx].url, 'https://wallo.test');
    win.location.pathname = next.pathname;
    win.location.search = next.search;
  };
  const currentMerchant = () =>
    readTransactionFilters(new URLSearchParams(win.location.search)).merchantOf;

  const history = createViewHistory();

  // Open shop A from y = 1275.
  history.navigate(
    win,
    unconfirmedOf('mA'),
    { expandedTxnId: 'mA', shopName: 'Shop Secreto A', returnScrollY: 1275, returnShopId: 'mA' },
    { scrollY: 1275, focusShopId: 'mA', expandedTxnId: null },
  );
  // Switch account inside A, then "Volver a todos" must return to /transactions (all accounts).
  const inA = history.resolve(win.history.state, currentMerchant());
  history.navigate(win, { ...unconfirmedOf('mA'), accountId: 'acc-dkk' }, {
    expandedTxnId: 'mA',
    shopName: inA.shopName,
    returnScrollY: inA.returnScrollY,
    returnShopId: inA.returnShopId,
  });
  const inADkk = history.resolve(win.history.state, currentMerchant());
  history.navigate(win, {}, {
    expandedTxnId: null,
    scrollY: inADkk.returnScrollY,
    focusShopId: inADkk.returnShopId,
  });
  assert.equal(win.location.pathname + win.location.search, '/transactions');
  assert.equal(history.resolve(win.history.state, currentMerchant()).scrollY, 1275);

  // Open shop B from y = 910, and run a private search that changes category to exit B.
  history.navigate(
    win,
    unconfirmedOf('mB'),
    { expandedTxnId: 'mB', shopName: 'Shop Secreto B', returnScrollY: 910, returnShopId: 'mB' },
    { scrollY: 910, focusShopId: 'mB', expandedTxnId: null },
  );
  history.navigate(win, { categoryId: 'cat-ocio', page: 1 }, { search: 'consulta privada', expandedTxnId: null });

  // Neither URL nor history.state may ever contain shop names or private search text.
  const serialized = JSON.stringify(stack);
  assert.ok(!serialized.includes('Shop Secreto'), 'shop name must not enter URL or history.state');
  assert.ok(!serialized.includes('consulta privada'), 'search must not enter URL or history.state');

  // Back to B: private search does not leak, B is expanded.
  go(-1);
  assert.equal(currentMerchant(), 'mB');
  let resolved = history.resolve(win.history.state, currentMerchant());
  assert.equal(resolved.search, '');
  assert.equal(resolved.expandedTxnId, 'mB');
  assert.equal(resolved.shopName, 'Shop Secreto B');

  // Back to list before B: y = 910, nothing expanded, focus B.
  go(-1);
  assert.equal(currentMerchant(), undefined);
  resolved = history.resolve(win.history.state, currentMerchant());
  assert.equal(resolved.scrollY, 910);
  assert.equal(resolved.expandedTxnId, null);
  assert.equal(resolved.focusShopId, 'mB');

  // Back to A (account filtered) and A (all accounts): A is expanded.
  go(-2);
  assert.equal(currentMerchant(), 'mA');
  resolved = history.resolve(win.history.state, currentMerchant());
  assert.equal(resolved.expandedTxnId, 'mA');
  assert.equal(resolved.shopName, 'Shop Secreto A');

  // Back to original list: y = 1275 (not 910), nothing expanded (not B), focus A.
  go(-1);
  assert.equal(currentMerchant(), undefined);
  resolved = history.resolve(win.history.state, currentMerchant());
  assert.equal(resolved.scrollY, 1275);
  assert.equal(resolved.expandedTxnId, null);
  assert.equal(resolved.focusShopId, 'mA');

  // Forward to A: A is expanded again.
  go(1);
  assert.equal(currentMerchant(), 'mA');
  resolved = history.resolve(win.history.state, currentMerchant());
  assert.equal(resolved.expandedTxnId, 'mA');
});

it('restores focus to the origin shop, then to the section heading, then to the page heading without scrolling', () => {
  const calls: Array<{ who: string; options: { preventScroll?: boolean } | undefined }> = [];
  const makeEl = (who: string, shopId?: string): FocusableElement => ({
    dataset: shopId ? { unconfirmedShop: shopId } : undefined,
    focus(options) {
      calls.push({ who, options });
    },
  });

  const shopA = makeEl('shop-mA', 'mA');
  const sectionTitle = makeEl('unconfirmed-title');
  const pageTitle = makeEl('page-title');

  assert.equal(
    restoreReturnFocus({
      root: { querySelector: () => sectionTitle, querySelectorAll: () => [shopA] },
      shopId: 'mA',
      fallbackHeading: pageTitle,
    }),
    'shop',
  );
  assert.equal(
    restoreReturnFocus({
      root: { querySelector: () => sectionTitle, querySelectorAll: () => [] },
      shopId: 'mA',
      fallbackHeading: pageTitle,
    }),
    'section',
  );
  assert.equal(
    restoreReturnFocus({
      root: { querySelector: () => null, querySelectorAll: () => [] },
      shopId: 'mA',
      fallbackHeading: pageTitle,
    }),
    'page',
  );
  assert.deepEqual(calls, [
    { who: 'shop-mA', options: { preventScroll: true } },
    { who: 'unconfirmed-title', options: { preventScroll: true } },
    { who: 'page-title', options: { preventScroll: true } },
  ]);
});

it('clears view history memory on endSession, signOut, startSession and watchSession changes (N1)', async () => {
  const firstTab = installBrowser();
  const secondTab = openTab();
  const client = createQueryClient();

  function makeWindow() {
    const win: HistoryLikeWindow = {
      location: { pathname: '/transactions', search: '' },
      history: {
        state: null as unknown,
        pushState(state, _unused, url) {
          const next = new URL(String(url), 'https://wallo.test');
          this.state = state;
          win.location.pathname = next.pathname;
          win.location.search = next.search;
        },
        replaceState(state, _unused, url) {
          const next = new URL(String(url ?? win.location.pathname + win.location.search), 'https://wallo.test');
          this.state = state;
          win.location.pathname = next.pathname;
          win.location.search = next.search;
        },
      },
    };
    return win;
  }

  function seedAnaEntry() {
    const win = makeWindow();
    transactionsViewHistory.navigate(win, unconfirmedOf('m-tiendex'), {
      search: 'clinica privada',
      shopName: 'Tiendex',
      expandedTxnId: 'm-tiendex',
    });
    const state = win.history.state;
    assert.equal(transactionsViewHistory.resolve(state, 'm-tiendex').shopName, 'Tiendex');
    assert.equal(transactionsViewHistory.resolve(state, 'm-tiendex').search, 'clinica privada');
    return state;
  }

  // 1. endSession clears it.
  let anaState = seedAnaEntry();
  endSession(client);
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, '');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, undefined);

  // 2. startSession clears it.
  anaState = seedAnaEntry();
  startSession(client, 'token-bea');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, '');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, undefined);

  // 3. signOut clears it.
  anaState = seedAnaEntry();
  const signingOut = signOut(client);
  requests.at(-1)?.answer(204, null);
  await signingOut;
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, '');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, undefined);

  // 4. watchSession clears it on expiration (UNAUTHORIZED_EVENT) and on another tab changing token.
  startSession(client, 'token-ana');
  let expired = 0;
  let changed = 0;
  const stop = inTab(firstTab, () =>
    watchSession(client, {
      onExpired: () => {
        expired += 1;
      },
      onChanged: () => {
        changed += 1;
      },
    }),
  );

  anaState = seedAnaEntry();
  inTab(firstTab, () => firstTab.window.dispatchEvent(new Event(UNAUTHORIZED_EVENT)));
  assert.equal(expired, 1);
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, '');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, undefined);

  startSession(client, 'token-ana-2');
  anaState = seedAnaEntry();
  // Another browser tab has its own JS memory: writing the new token to localStorage queues
  // a storage event without touching this tab's transactionsViewHistory until watchSession runs.
  inTab(secondTab, () => setToken('token-bea-2'));
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, 'clinica privada');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, 'Tiendex');
  deliverStorageEvents();
  assert.equal(changed, 1);
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').search, '');
  assert.equal(transactionsViewHistory.resolve(anaState, 'm-tiendex').shopName, undefined);

  // 5. rotateSession (same user changing password) keeps the current tab's view history intact.
  startSession(client, 'token-ana-3');
  anaState = seedAnaEntry();
  rotateSession(client, 'token-ana-3-rotated');
  const afterRotate = transactionsViewHistory.resolve(anaState, 'm-tiendex');
  assert.equal(afterRotate.search, 'clinica privada');
  assert.equal(afterRotate.shopName, 'Tiendex');
  assert.equal(afterRotate.expandedTxnId, 'm-tiendex');

  stop();
  client.clear();
});

it('never collides history keys across page reloads (N2)', () => {
  interface Entry {
    state: unknown;
    url: string;
  }
  const stack: Entry[] = [{ state: null, url: '/transactions' }];
  let idx = 0;
  const win: HistoryLikeWindow = {
    location: { pathname: '/transactions', search: '' },
    history: {
      get state() {
        return stack[idx].state;
      },
      pushState(state, _unused, url) {
        const next = new URL(String(url), 'https://wallo.test');
        stack.splice(idx + 1);
        stack.push({ state, url: next.pathname + next.search });
        idx = stack.length - 1;
        win.location.pathname = next.pathname;
        win.location.search = next.search;
      },
      replaceState(state, _unused, url) {
        const next = new URL(String(url ?? win.location.pathname + win.location.search), 'https://wallo.test');
        stack[idx] = { state, url: next.pathname + next.search };
        win.location.pathname = next.pathname;
        win.location.search = next.search;
      },
    },
  };
  const go = (delta: number) => {
    idx += delta;
    const next = new URL(stack[idx].url, 'https://wallo.test');
    win.location.pathname = next.pathname;
    win.location.search = next.search;
  };

  // First page load: open Tiendex.
  const firstLoad = createViewHistory();
  firstLoad.navigate(
    win,
    unconfirmedOf('m-tiendex'),
    { expandedTxnId: 'm-tiendex', shopName: 'Tiendex', returnScrollY: 200, returnShopId: 'm-tiendex' },
    { scrollY: 200, focusShopId: 'm-tiendex', expandedTxnId: null },
  );

  // Page reload: new history instance over the SAME browser history stack.
  const afterReload = createViewHistory();
  // Immediately after reload on Tiendex, old state key is treated as unknown.
  const onReload = afterReload.resolve(win.history.state, 'm-tiendex');
  assert.equal(onReload.key, undefined);
  assert.equal(onReload.shopName, undefined);
  assert.equal(onReload.search, '');
  assert.equal(onReload.expandedTxnId, 'm-tiendex');

  // "Volver a todos" -> open Jagtex -> search "jag".
  afterReload.navigate(win, {}, { expandedTxnId: null });
  afterReload.navigate(
    win,
    unconfirmedOf('m-jagtex'),
    { expandedTxnId: 'm-jagtex', shopName: 'Jagtex', search: 'jag' },
    { scrollY: 0, focusShopId: 'm-jagtex', expandedTxnId: null },
  );

  // Back twice to Tiendex: must NOT inherit Jagtex's name, search or null expansion!
  go(-2);
  assert.equal(
    readTransactionFilters(new URLSearchParams(win.location.search)).merchantOf,
    'm-tiendex',
  );
  const backOnTiendex = afterReload.resolve(win.history.state, 'm-tiendex');
  assert.equal(backOnTiendex.shopName, undefined);
  assert.equal(backOnTiendex.search, '');
  assert.equal(backOnTiendex.expandedTxnId, 'm-tiendex');
});

it('offers whole months, also around the end of a year and on the 31st', () => {
  const ranges = (now: Date) => quickRanges(now).map(({ dateFrom, dateTo }) => [dateFrom, dateTo]);
  assert.deepEqual(ranges(new Date(2026, 11, 31, 23, 59)), [
    ['2026-12-01', '2026-12-31'],
    ['2026-11-01', '2026-11-30'],
    ['2026-09-30', '2026-12-31'],
  ]);
  assert.deepEqual(ranges(new Date(2027, 0, 1)), [
    ['2027-01-01', '2027-01-31'],
    ['2026-12-01', '2026-12-31'],
    ['2026-10-01', '2027-01-01'],
  ]);
  assert.deepEqual(ranges(new Date(2028, 4, 31))[2], ['2028-02-29', '2028-05-31']);
});

it('says the dates of the filters, with the year only when it is another one', () => {
  const now = new Date(2026, 11, 31);
  assert.equal(rangeLabel({}, now), null);
  assert.equal(rangeLabel({ dateFrom: '2026-12-01', dateTo: '2026-12-31' }, now), '1 dic – 31 dic');
  assert.equal(rangeLabel({ dateFrom: '2025-12-01' }, now), 'Desde 1 dic 2025');
  assert.equal(rangeLabel({ dateTo: '2026-01-05' }, now), 'Hasta 5 ene');
});
