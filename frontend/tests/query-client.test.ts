import assert from 'node:assert/strict';
import { it } from 'node:test';
import { QueryObserver } from '@tanstack/react-query';
import { ApiError, NetworkError, SessionChangedError } from '@/lib/api';
import { invalidateAfter, invalidateInvestments, setInvestmentConnection } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient, shouldRetry } from '@/lib/query-client';
import type { InvestmentConnectionResponse } from '@/types/investments';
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
  assert.equal(client.getQueryState(dashboard)?.isInvalidated, true);
  stop();
  client.clear();
});
