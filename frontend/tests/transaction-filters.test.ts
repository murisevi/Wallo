import assert from 'node:assert/strict';
import { it } from 'node:test';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { readTransactionFilters, transactionsHref, unconfirmedOf } from '@/lib/transaction-filters';
import {
  applyTransactionFilters,
  createViewHistory,
  emptyTransactionsMessage,
  restoreReturnFocus,
  type FocusableElement,
  type HistoryLikeWindow,
} from '@/lib/transactions-view';
import { installBrowser, requests } from './browser';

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
  assert.deepEqual(read('/transactions?category_id=c&date_from=2026-01-01&date_to=2026-01-31'), {
    page: 1,
    categoryId: 'c',
    dateFrom: '2026-01-01',
    dateTo: '2026-01-31',
  });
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
