import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it } from 'node:test';
import type { QueryClient } from '@tanstack/react-query';
import { QueryObserver } from '@tanstack/react-query';
import { api, ApiError, authApi, bankingApi, NetworkError, SessionChangedError, UNAUTHORIZED_EVENT } from '@/lib/api';
import { changesToken, getToken } from '@/lib/auth';
import { consumePendingBankState, savePendingBankState } from '@/lib/banking-state';
import { markLoginSyncPending, takeInitialSyncMode } from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { createAuthAttempts, endSession, rotateSession, signOut, startSession } from '@/lib/session';
import { everythingStored, installBrowser, requests, settle } from './browser';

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
  for (const action of ['login', 'register'] as const) {
    it(`discards a late ${action} when another tab has authenticated`, async () => {
      startSession(client, 'original');
      const data = { email: 'ana@example.com', password: 'pass', name: 'Ana' };
      const late = action === 'login'
        ? authApi.login(data.email, data.password)
        : authApi.register(data);
      assert.equal(requests[0].token, null);
      startSession(client, 'bruno');
      requests[0].answer(200, { access_token: 'ana' });
      await assert.rejects(late, SessionChangedError);
      assert.equal(getToken(), 'bruno');
    });
  }

  it('only accepts the latest attempt even if neither has installed a token yet', async () => {
    const attempts = createAuthAttempts();
    const accepted: string[] = [];
    const login = (name: string) => attempts.run(
      () => authApi.login(name, 'pass'),
      ({ access_token }) => accepted.push(access_token),
    );
    const first = login('ana');
    const second = login('bruno');
    requests[0].answer(200, { access_token: 'ana' });
    await first;
    assert.deepEqual(accepted, []);
    requests[1].answer(200, { access_token: 'bruno' });
    await second;
    assert.deepEqual(accepted, ['bruno']);
    const cancelled = login('carla');
    attempts.invalidate();
    requests[2].answer(200, { access_token: 'carla' });
    await cancelled;
    assert.deepEqual(accepted, ['bruno']);
  });

  it('ignores a network failure from a superseded verification', async () => {
    const attempts = createAuthAttempts();
    startSession(client, 'ana');
    const old = attempts.run(authApi.me, () => assert.fail('superseded'));
    const current = attempts.run(authApi.me, (user) => assert.equal(user.name, 'Ana'));
    requests[1].answer(200, { name: 'Ana' });
    await current;
    requests[0].fail();
    await old;

    const late = authApi.me();
    startSession(client, 'bruno');
    requests[2].fail();
    await assert.rejects(late, SessionChangedError);
  });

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

  it('keeps private transaction search text out of the transport URL (T3.2)', async () => {
    startSession(client, 'token-ana');
    const pending = client.fetchQuery(
      queries.transactions({ page: 1, pageSize: 20, search: 'CLINICA_PRIVADA_99' }),
    );
    await settle();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'POST');
    assert.equal(requests[0].path, '/transactions/search');
    assert.equal(requests[0].path.includes('CLINICA_PRIVADA_99'), false);
    requests[0].answer(200, { transactions: [], total: 0, page: 1, page_size: 20, total_pages: 1 });
    await pending;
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

describe('bank OAuth state and disconnect security (T3.4, T3.5)', () => {
  it('supports two pending trips returning in reverse order and rejects reuse', () => {
    startSession(client, 'token-ana');
    savePendingBankState('state-tab-1', '/dashboard');
    savePendingBankState('state-tab-2', '/settings');

    const second = consumePendingBankState('state-tab-2');
    assert.deepEqual(second, { valid: true, returnTo: '/settings' });

    const first = consumePendingBankState('state-tab-1');
    assert.deepEqual(first, { valid: true, returnTo: '/dashboard' });

    // Reusing either state fails
    assert.deepEqual(consumePendingBankState('state-tab-1'), { valid: false, returnTo: null });
    assert.deepEqual(consumePendingBankState(null), { valid: false, returnTo: null });
  });

  it('clears pending bank OAuth states when ending a session', () => {
    startSession(client, 'token-ana');
    savePendingBankState('state-pending-logout', '/settings');
    assert.ok(everythingStored().includes('state-pending-logout'));
    endSession(client);
    // Not only useless: gone.
    assert.equal(everythingStored().includes('state-pending-logout'), false);
    assert.deepEqual(consumePendingBankState('state-pending-logout'), {
      valid: false,
      returnTo: null,
    });
  });

  it('uses detailed disconnect endpoint with delete_history=false by default', async () => {
    startSession(client, 'token-ana');
    const pending = bankingApi.disconnect('conn-123');
    await settle();
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'POST');
    assert.equal(requests[0].path, '/banking/connections/conn-123/disconnect');
    assert.deepEqual(requests[0].body, { delete_history: false });
    requests[0].answer(200, {
      connection_id: 'conn-123',
      local_disconnected: true,
      external_closure_status: 'closed',
      history_preserved: true,
      history_deletion_available: false,
      bank_consent_notice: 'Revisa el consentimiento en tu banco.',
    });
    const res = await pending;
    assert.equal(res.local_disconnected, true);
    assert.equal(res.history_deletion_available, false);
  });

  it('names the connection to renew, and none when connecting a new bank', async () => {
    startSession(client, 'token-ana');
    const bank = { id: 'conn-123', bank_name: 'Banco Sintético', bank_country: 'ES' };
    const answer = { url: 'https://banco.test/', authorization_id: 'a', state: 's' };
    const calls = [bankingApi.renew(bank), bankingApi.connect(bank.bank_name, bank.bank_country)];
    assert.deepEqual(
      requests.map(({ method, path, body }) => ({ method, path, body })),
      [
        {
          method: 'POST',
          path: '/banking/connect',
          body: {
            bank_name: 'Banco Sintético',
            bank_country: 'ES',
            operation: 'renew',
            source_connection_id: 'conn-123',
          },
        },
        {
          method: 'POST',
          path: '/banking/connect',
          body: { bank_name: 'Banco Sintético', bank_country: 'ES', operation: 'connect' },
        },
      ],
    );
    requests.forEach((request) => request.answer(200, answer));
    await Promise.all(calls);
  });

  it('asks for the disconnected banks only where their history is offered', async () => {
    startSession(client, 'token-ana');
    void client.prefetchQuery(queries.connections());
    void client.prefetchQuery(queries.allConnections());
    await settle();
    assert.deepEqual(
      requests.map(({ path }) => path),
      ['/banking/connections', '/banking/connections?include_disconnected=true'],
    );
  });
});

describe('signing out', () => {
  it('forgets that somebody had just signed in', () => {
    startSession(client, 'token-ana');
    markLoginSyncPending(Date.now());
    endSession(client);
    startSession(client, 'token-bruno'); // Without signing in: a new account.
    assert.equal(takeInitialSyncMode('banking'), 'automatic');
  });

  it('forgets the credential at once and revokes it with the last request', async () => {
    startSession(client, 'token-ana');
    const confirmed = signOut(client);
    assert.equal(getToken(), null);
    assert.deepEqual(
      requests.map(({ method, path, token }) => ({ method, path, token })),
      [{ method: 'POST', path: '/auth/logout', token: 'token-ana' }],
    );
    requests[0].answer(204, null);
    assert.equal(await confirmed, true);
  });

  it('counts a session that the server no longer accepted as revoked, without a second exit', async () => {
    startSession(client, 'token-ana');
    const confirmed = signOut(client);
    requests[0].answer(401, {});
    assert.equal(await confirmed, true);
    assert.equal(expirations, 0);
  });

  for (const [failure, respond] of [
    ['a server error', () => requests[0].answer(503, {})],
    ['a lost connection', () => requests[0].fail()],
  ] as const) {
    it(`says that it is not confirmed after ${failure}, keeping no credential to retry`, async () => {
      startSession(client, 'token-ana');
      const confirmed = signOut(client);
      respond();
      assert.equal(await confirmed, false);
      await settle();
      assert.equal(requests.length, 1);
      assert.equal(everythingStored().includes('token-ana'), false);
    });
  }

  it('does not touch the next session when its answer arrives late', async () => {
    startSession(client, 'token-ana');
    const confirmed = signOut(client);
    startSession(client, 'token-bruno');
    requests[0].answer(401, {});
    assert.equal(await confirmed, true);
    assert.equal(getToken(), 'token-bruno');
    assert.equal(expirations, 0);
  });

  it('asks nothing without a session', async () => {
    assert.equal(await signOut(client), true);
    assert.equal(requests.length, 0);
  });
});

describe('changing the password', () => {
  it('keeps the session when the current one is wrong', async () => {
    startSession(client, 'token-ana');
    savePendingBankState('state-pending', '/settings');
    const change = authApi.changePassword('equivocada', 'una frase larga y nueva');
    assert.deepEqual(requests[0].body, {
      current_password: 'equivocada',
      new_password: 'una frase larga y nueva',
    });
    requests[0].answer(403, { detail: 'La contraseña actual no es correcta.' });
    await assert.rejects(
      change,
      (error: unknown) =>
        error instanceof ApiError &&
        error.status === 403 &&
        error.message === 'La contraseña actual no es correcta.',
    );
    assert.equal(getToken(), 'token-ana');
    assert.equal(expirations, 0);
    assert.equal(consumePendingBankState('state-pending').valid, true);
  });

  it('goes on with the new token and asks again for what was on its way', async () => {
    startSession(client, 'old');
    client.setQueryData<unknown>(queries.profile().queryKey, { full_name: 'Ana' });
    const observer = new QueryObserver(client, queries.sessions());
    const stop = observer.subscribe(() => undefined);
    const mutation = api.post('/banking/sync');
    savePendingBankState('state-of-the-old-session', '/settings');

    rotateSession(client, 'new');

    assert.equal(requests[0].signal?.aborted, true);
    // Everything the user had on screen is still theirs.
    assert.deepEqual(client.getQueryData(queries.profile().queryKey), { full_name: 'Ana' });
    assert.equal(consumePendingBankState('state-of-the-old-session').valid, false);
    // The old session is already revoked: that does not end the new one.
    requests[1].answer(401, {});
    await assert.rejects(mutation, SessionChangedError);
    assert.equal(expirations, 0);
    assert.equal(requests[2].path, '/auth/sessions');
    assert.equal(requests[2].token, 'new');
    requests[2].answer(200, [{ id: 'current' }]);
    await settle();
    await settle();
    assert.deepEqual(observer.getCurrentResult().data, [{ id: 'current' }]);
    stop();
  });

  it('surfaces a server error on active sessions instead of an empty list and recovers on retry', async () => {
    startSession(client, 'ok');
    const observer = new QueryObserver(client, { ...queries.sessions(), retry: false });
    const stop = observer.subscribe(() => undefined);

    await settle();
    assert.equal(requests[0].path, '/auth/sessions');
    requests[0].answer(500, { detail: 'Error interno del servidor.' });
    await settle();
    await settle();

    assert.equal(observer.getCurrentResult().isError, true);
    assert.equal(observer.getCurrentResult().data, undefined);

    const retry = observer.refetch();
    await settle();
    assert.equal(requests[1].path, '/auth/sessions');
    requests[1].answer(200, [{ id: 'sess-1', is_current: true }]);
    await retry;
    assert.equal(observer.getCurrentResult().isError, false);
    assert.deepEqual(observer.getCurrentResult().data, [{ id: 'sess-1', is_current: true }]);
    stop();
  });
});
