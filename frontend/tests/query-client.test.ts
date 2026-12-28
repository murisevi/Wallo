import assert from 'node:assert/strict';
import { it } from 'node:test';
import { QueryObserver } from '@tanstack/react-query';
import { ApiError, NetworkError, SessionChangedError } from '@/lib/api';
import {
  forgetBankData,
  invalidateAfter,
  invalidateInvestments,
  setInvestmentConnection,
  startBrokerChange,
} from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient, shouldRetry } from '@/lib/query-client';
import type { InvestmentConnectionResponse } from '@/types/investments';
import type { BankConnection } from '@/types/settings';
import { installBrowser, requests, settle } from './browser';

it('retries once what may work the second time, and nothing else', () => {
  assert.equal(shouldRetry(0, new NetworkError()), true);
  assert.equal(shouldRetry(0, new ApiError(503, '')), true);
  assert.equal(shouldRetry(1, new NetworkError()), false);
  for (const status of [400, 401, 403, 404, 409, 422, 429]) {
    assert.equal(shouldRetry(0, new ApiError(status, '')), false);
  }
  assert.equal(shouldRetry(0, new SessionChangedError()), false);
});

it('refreshes budgets, reports and dashboard after a new category', async () => {
  const client = createQueryClient();
  const affected = [
    queries.transactions().queryKey,
    queries.budgets(1, 2026).queryKey,
    queries.reportsOverview('month', '2026-01-01').queryKey,
    queries.dashboard().queryKey,
  ];
  const untouched = [queries.categories().queryKey, queries.goals().queryKey];
  for (const key of [...affected, ...untouched]) client.setQueryData<unknown>(key, {});

  await invalidateAfter(client, 'categorization');

  for (const key of affected) assert.equal(client.getQueryState(key)?.isInvalidated, true);
  for (const key of untouched) assert.equal(client.getQueryState(key)?.isInvalidated, false);
  client.clear();
});

it('does not ask for the investments connection that has just arrived', async () => {
  const client = createQueryClient();
  const connection = queries.investmentConnection().queryKey;
  const overview = queries.investmentOverview('1y').queryKey;
  client.setQueryData(connection, null);
  client.setQueryData<unknown>(overview, {});

  await invalidateInvestments(client);

  assert.equal(client.getQueryState(connection)?.isInvalidated, false);
  assert.equal(client.getQueryState(overview)?.isInvalidated, true);
  client.clear();
});

const connection: InvestmentConnectionResponse = {
  id: 'demo', broker: 'ibkr', query_id: '42', status: 'active', sync_status: 'idle',
  last_synced_at: null, last_report_date: null, history_from: null, history_complete: false,
  last_error_code: null, last_error_message: null, token_expires_at: null, empty_sections: [],
  needs_sync: false, is_demo: true,
};

it('keeps the running state when an older connection GET finishes late', async () => {
  installBrowser();
  const client = createQueryClient();
  const options = queries.investmentConnection();
  client.setQueryData(options.queryKey, connection);
  const observer = new QueryObserver(client, options);
  const stop = observer.subscribe(() => undefined);
  const old = observer.refetch();
  setInvestmentConnection(client, { ...connection, sync_status: 'running' });
  assert.equal(requests[0].signal?.aborted, true);
  requests[0].answer(200, connection);
  await old;
  assert.equal(observer.getCurrentResult().data?.sync_status, 'running');
  const poll = observer.refetch();
  requests[1].answer(200, { ...connection, last_report_date: '2026-12-01' });
  await poll;
  assert.equal(observer.getCurrentResult().data?.sync_status, 'idle');
  stop();
  client.clear();
});

it('notifies the recovery screen on disconnect and drops the previous portfolio', async () => {
  installBrowser();
  const client = createQueryClient();
  const options = queries.investmentConnection();
  const overview = queries.investmentOverview('1y').queryKey;
  const dashboard = queries.dashboard().queryKey;
  client.setQueryData(options.queryKey, { ...connection, status: 'error' });
  client.setQueryData<unknown>(overview, {});
  client.setQueryData<unknown>(dashboard, {});
  const observer = new QueryObserver(client, options);
  const stop = observer.subscribe(() => undefined);
  const old = observer.refetch();
  setInvestmentConnection(client, null);
  requests[0].answer(200, connection);
  await old;
  await settle();
  assert.equal(observer.getCurrentResult().data, null);
  assert.equal(client.getQueryState(overview), undefined);
  // Not even marked as old: its net worth included the portfolio.
  assert.equal(client.getQueryState(dashboard), undefined);
  stop();
  client.clear();
});

it('does not take for new what a prefetch had asked for before a change', async () => {
  installBrowser();
  const client = createQueryClient();
  const { queryKey } = queries.dashboard();
  void client.prefetchQuery(queries.dashboard());
  await invalidateAfter(client, 'goals');
  requests[0].answer(200, { active_goal: 'before the change' });
  await settle();
  assert.equal(requests[0].signal?.aborted, true);
  assert.equal(client.getQueryData(queryKey), undefined);

  void client.prefetchQuery(queries.dashboard());
  assert.equal(requests.length, 2);
  client.clear();
});

it('asks again for a section that was loading for the first time during a change', async () => {
  installBrowser();
  const client = createQueryClient();
  const observer = new QueryObserver(client, queries.dashboard());
  const stop = observer.subscribe(() => undefined);
  void invalidateAfter(client, 'bankData');
  assert.equal(requests[0].signal?.aborted, true);
  requests[0].answer(200, { total_balance: 'before' });
  requests[1].answer(200, { total_balance: 'after' });
  await settle();
  await settle();
  assert.deepEqual(observer.getCurrentResult().data, { total_balance: 'after' });
  stop();
  client.clear();
});

const bank = (id: string): BankConnection => ({
  id, bank_name: `Banco ${id}`, bank_country: 'ES', bank_logo: null, status: 'active',
  accounts_count: 1, last_synced_at: null, session_valid_until: null, sync_error: null,
  created_at: '2026-01-01T00:00:00Z',
});

it('leaves nothing of a disconnected bank, also what was on its way', async () => {
  installBrowser();
  const client = createQueryClient();
  client.setQueryData(queries.connections().queryKey, [bank('a'), bank('b')]);
  client.setQueryData(queries.allConnections().queryKey, [bank('a'), bank('b')]);
  client.setQueryData<unknown>(queries.transactions().queryKey, { total: 9 });
  client.setQueryData<unknown>(queries.transactions({ search: 'texto' }).queryKey, { total: 1 });
  client.setQueryData<unknown>(queries.goals().queryKey, { goals: [] });
  void client.prefetchQuery(queries.accounts());
  // On screen, with its data already there.
  const report = new QueryObserver(client, queries.budgets(1, 2026));
  client.setQueryData<unknown>(queries.budgets(1, 2026).queryKey, { spent: 'with the bank' });
  const stop = report.subscribe(() => undefined);

  void forgetBankData(client, { id: 'a', historyPreserved: true });

  // At once, without waiting for anything.
  assert.equal(report.getCurrentResult().data, undefined);
  assert.equal(client.getQueryCache().findAll({ queryKey: ['transactions'] }).length, 0);
  const all = client.getQueryData(queries.allConnections().queryKey);
  assert.deepEqual(all?.map(({ id, status }) => [id, status]), [['a', 'disconnected'], ['b', 'active']]);
  const active = client.getQueryData(queries.connections().queryKey);
  assert.deepEqual(active?.map(({ id }) => id), ['b']);
  assert.equal(client.getQueryState(queries.connections().queryKey)?.isInvalidated, true);
  assert.equal(client.getQueryState(queries.goals().queryKey)?.isInvalidated, false);

  requests[0].answer(200, [{ id: 'account of a' }]);
  requests[1].answer(200, { spent: 'without it' });
  await settle();
  await settle();
  assert.equal(client.getQueryState(queries.accounts().queryKey), undefined);
  assert.deepEqual(report.getCurrentResult().data, { spent: 'without it' });
  stop();
  client.clear();
});

it('removes from every list a bank without any history', () => {
  installBrowser();
  const client = createQueryClient();
  client.setQueryData(queries.allConnections().queryKey, [bank('a'), bank('b')]);
  void forgetBankData(client, { id: 'a', historyPreserved: false });
  const all = client.getQueryData(queries.allConnections().queryKey);
  assert.deepEqual(all?.map(({ id }) => id), ['b']);
  // A list nobody has asked for is not made up.
  assert.equal(client.getQueryState(queries.connections().queryKey), undefined);
  client.clear();
});

it('does not bring the broker back with the answer of an update requested before leaving it', async () => {
  installBrowser();
  const client = createQueryClient();
  const { queryKey } = queries.investmentConnection();
  const observer = new QueryObserver(client, { ...queries.investmentConnection(), staleTime: Infinity });
  client.setQueryData(queryKey, connection);
  const stop = observer.subscribe(() => undefined);
  const update = startBrokerChange(client);
  const disconnect = startBrokerChange(client);
  const duringDisconnect = startBrokerChange(client);
  void client.prefetchQuery(queries.investmentOverview('1y'));

  assert.equal(disconnect(null), true);
  assert.equal(requests[0].signal?.aborted, true);
  for (const late of [update, duringDisconnect]) {
    assert.equal(late({ ...connection, sync_status: 'running' }), false);
    assert.equal(observer.getCurrentResult().data, null);
  }
  // The server has the last word.
  const check = requests.at(-1);
  assert.equal(check?.path, '/investments/connection');
  check?.answer(200, null);
  await settle();
  assert.equal(observer.getCurrentResult().data, null);
  assert.equal(client.getQueryState(queries.investmentOverview('1y').queryKey), undefined);

  // Connecting again afterwards is a new change.
  assert.equal(startBrokerChange(client)(connection), true);
  assert.equal(observer.getCurrentResult().data?.id, 'demo');
  stop();
  client.clear();
});

it('publishes the changes of the broker in the order they were requested', () => {
  installBrowser();
  const client = createQueryClient();
  const { queryKey } = queries.investmentConnection();
  const sync = startBrokerChange(client);
  const edit = startBrokerChange(client);
  assert.equal(edit({ ...connection, query_id: '43' }), true);
  assert.equal(sync({ ...connection, sync_status: 'running' }), false);
  assert.equal(client.getQueryData(queryKey)?.query_id, '43');
  client.clear();
});
