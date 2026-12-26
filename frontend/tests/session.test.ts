import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it } from 'node:test';
import type { QueryClient } from '@tanstack/react-query';
import { QueryObserver } from '@tanstack/react-query';
import { api, ApiError, authApi, NetworkError, SessionChangedError, UNAUTHORIZED_EVENT } from '@/lib/api';
import { changesToken, getToken } from '@/lib/auth';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { endSession, startSession } from '@/lib/session';
import { installBrowser, requests, settle } from './browser';

const dashboardOf = (owner: string) => ({ total_balance: owner });

let client: QueryClient;
let expirations: number;
const countExpiration = () => {
  expirations += 1;
};

beforeEach(() => {
  installBrowser();
  client = createQueryClient();
  expirations = 0;
  window.addEventListener(UNAUTHORIZED_EVENT, countExpiration);
});

afterEach(() => client.clear());

describe('two users in the same tab', () => {
  it('leaves nothing of the first user for the second one', async () => {
    startSession(client, 'token-ana');
    const pending = client.fetchQuery(queries.dashboard());
    requests[0].answer(200, dashboardOf('ana'));
    await pending;

    endSession(client);
    assert.equal(getToken(), null);
    assert.equal(client.getQueryCache().getAll().length, 0);

    startSession(client, 'token-bruno');
    const second = client.fetchQuery(queries.dashboard());
    assert.equal(requests[1].token, 'token-bruno');
    requests[1].answer(200, dashboardOf('bruno'));
    assert.deepEqual(await second, dashboardOf('bruno'));
  });

  it('aborts the requests in flight when the session ends', async () => {
    startSession(client, 'token-ana');
    const pending = client.fetchQuery(queries.dashboard());
    pending.catch(() => undefined);
    endSession(client);
    await settle();
    assert.equal(requests[0].signal?.aborted, true);
  });

  it('discards an answer that arrives with the second user already in', async () => {
    startSession(client, 'token-ana');
    // A mutation: nothing aborts it.
    const late = api.post('/budgets/copy-previous');
    endSession(client);
    startSession(client, 'token-bruno');
    requests[0].answer(200, { owner: 'ana' });
    await assert.rejects(late, SessionChangedError);
  });

  it('does not close the session of the second user for a late 401 of the first', async () => {
    startSession(client, 'token-ana');
    const late = api.post('/banking/sync');
    startSession(client, 'token-bruno');
    requests[0].answer(401, {});
    await assert.rejects(late, SessionChangedError);
    assert.equal(getToken(), 'token-bruno');
    assert.equal(expirations, 0);
  });

  it('notices a session that changes in another tab', () => {
    const event = (values: Partial<StorageEvent>) => values as StorageEvent;
    assert.equal(changesToken(event({ key: 'access_token', oldValue: 'a', newValue: 'b' })), true);
    assert.equal(changesToken(event({ key: 'access_token', oldValue: 'a', newValue: null })), true);
    assert.equal(changesToken(event({ key: null })), true);
    assert.equal(changesToken(event({ key: 'theme', oldValue: 'a', newValue: 'b' })), false);
  });
});

describe('expired session', () => {
  it('ends once, however many requests are rejected', async () => {
    startSession(client, 'token-ana');
    const all = [api.get('/a'), api.get('/b'), api.getBlob('/reports/export-csv')];
    requests.forEach((request) => request.answer(401, {}));
    const results = await Promise.allSettled(all);
    assert.ok(results.every((result) => result.status === 'rejected'));
    assert.equal(expirations, 1);
    assert.equal(getToken(), null);
  });

  it('ends with a file download too', async () => {
    startSession(client, 'token-ana');
    const download = api.getBlob('/reports/export-csv');
    requests[0].answer(401, {});
    await assert.rejects(download, ApiError);
    assert.equal(expirations, 1);
  });

  it('is not what a wrong password means', async () => {
    const login = authApi.login('ana@example.com', 'wrong');
    requests[0].answer(401, { detail: 'Invalid email or password' });
    await assert.rejects(login, (error: unknown) => error instanceof ApiError && error.status === 401);
    assert.equal(expirations, 0);
  });

  it('is not what a lost connection means', async () => {
    startSession(client, 'token-ana');
    const me = authApi.me();
    requests[0].fail();
    await assert.rejects(me, NetworkError);
    assert.equal(getToken(), 'token-ana');
    assert.equal(expirations, 0);
  });
});

describe('queries', () => {
  it('asks once for what several components show at the same time', async () => {
    startSession(client, 'token-ana');
    void client.prefetchQuery(queries.transactions());
    const observer = new QueryObserver(client, queries.transactions({ page: 1, pageSize: 20 }));
    const stop = observer.subscribe(() => undefined);
    await settle();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].path, '/transactions/?page=1&page_size=20');
    stop();
  });

  it('keeps the previous period on screen, marked as such', async () => {
    startSession(client, 'token-ana');
    const observer = new QueryObserver(client, queries.budgets(1, 2026));
    const stop = observer.subscribe(() => undefined);
    requests[0].answer(200, { month: 1 });
    await settle();
    await settle();
    assert.equal(observer.getCurrentResult().isPlaceholderData, false);

    observer.setOptions(queries.budgets(2, 2026));
    const result = observer.getCurrentResult();
    assert.deepEqual(result.data, { month: 1 });
    assert.equal(result.isPlaceholderData, true);
    stop();
  });
});
