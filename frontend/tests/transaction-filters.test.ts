import assert from 'node:assert/strict';
import { it } from 'node:test';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { readTransactionFilters, transactionsHref, unconfirmedOf } from '@/lib/transaction-filters';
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
