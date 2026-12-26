import assert from 'node:assert/strict';
import { it } from 'node:test';
import { ApiError, NetworkError, SessionChangedError } from '@/lib/api';
import { invalidateAfter, invalidateInvestments } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient, shouldRetry } from '@/lib/query-client';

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
