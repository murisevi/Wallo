import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import { environmentManager, QueryObserver, type QueryClient } from '@tanstack/react-query';
import { bankingApi, investmentsApi } from '@/lib/api';
import { startBrokerChange } from '@/lib/invalidation';
import { isInvestmentSyncRunning } from '@/lib/investment-sync';
import { getSessionMark } from '@/lib/auth';
import { syncInvestmentsWhenDue } from '@/hooks/useInvestments';
import {
  clearLoginSyncState,
  markExternalSessionChange,
  markLoginSyncPending,
  retryInitialSync,
  startedAt,
  takeInitialSyncMode,
} from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { endSession, rotateSession, startSession } from '@/lib/session';
import { everythingStored, installBrowser, requests, settle } from './browser';

let client: QueryClient;

beforeEach(() => {
  installBrowser();
  clearLoginSyncState();
  client = createQueryClient();
});

afterEach(() => client.clear());

function signIn(token = 'token-ana', at = Date.now()): void {
  startSession(client, token);
  markLoginSyncPending(at);
}

const takeBoth = () => [takeInitialSyncMode('banking'), takeInitialSyncMode('investments')];

describe('the first sync of a session', () => {
  it('knows that the user has just signed in, for each source', () => {
    signIn();
    assert.deepEqual(takeBoth(), ['login', 'login']);
  });

  for (const [name, age, mode] of [
    ['a minute ago', 60_000, 'login'],
    ['more than a minute ago', 60_001, 'automatic'],
    ['an hour ago', 3_600_000, 'automatic'],
    ['later than now', -1, 'automatic'],
    ['nobody knows when', NaN, 'automatic'],
  ] as const) {
    it(`is ${mode === 'login' ? 'a login' : 'an ordinary one'} if they signed in ${name}`, () => {
      mock.method(Date, 'now', () => 1_800_000_000_000);
      signIn('token-ana', Date.now() - age);
      assert.deepEqual(takeBoth(), [mode, mode]);
      mock.restoreAll();
    });
  }

  it('says when they did it, not when it starts', () => {
    const at = Date.now() - 50_000;
    signIn('token-ana', at);
    assert.equal(startedAt('login'), at);
    assert.equal(startedAt('reload'), performance.timeOrigin);
    endSession(client);
    assert.ok(Number.isNaN(startedAt('login')));
  });

  it('starts once, although React mounts everything twice in development', () => {
    signIn();
    takeBoth();
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
  });

  it('is an ordinary one after opening the page again', () => {
    signIn();
    takeBoth();
    // The memory of the page is lost, and nothing of this was in the storage.
    const stored = everythingStored();
    clearLoginSyncState();
    assert.equal(everythingStored(), stored);
    assert.deepEqual(takeBoth(), ['automatic', 'automatic']);
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
  });

  it('is an ordinary one for a new account', () => {
    startSession(client, 'token-new');
    assert.deepEqual(takeBoth(), ['automatic', 'automatic']);
  });

  it('is left to the tab that changed the session', () => {
    startSession(client, 'token-ana');
    markExternalSessionChange();
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
    // Signing in here afterwards is another session.
    signIn('token-bruno');
    assert.deepEqual(takeBoth(), ['login', 'login']);
  });

  it('does not exist without a session', () => {
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
    signIn();
    endSession(client);
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
  });

  it('happens again for each time that somebody signs in', () => {
    signIn();
    takeBoth();
    endSession(client);
    signIn();
    assert.deepEqual(takeBoth(), ['login', 'login']);
  });

  it('is not a login after changing the password', () => {
    signIn();
    takeBoth();
    rotateSession(client, 'token-new');
    assert.deepEqual(takeBoth(), ['automatic', 'automatic']);
  });

  it('can start again if it never reached the server, only for that source', () => {
    signIn();
    takeBoth();
    retryInitialSync('investments');
    assert.deepEqual(takeBoth(), ['skip', 'login']);
  });
});

describe('what each one asks the server', () => {
  it('has its own address, with the session and nothing else', async () => {
    signIn();
    const calls = [
      bankingApi.syncOnLogin(),
      bankingApi.syncOnReload(),
      bankingApi.syncAutomatically(),
      investmentsApi.syncAutomatically(),
    ];
    assert.deepEqual(
      requests.map(({ method, path, token, body }) => ({ method, path, token, body })),
      [
        '/banking/sync/login',
        '/banking/sync/reload',
        '/banking/sync/automatic',
        '/investments/sync/automatic',
      ].map((path) => ({ method: 'POST', path, token: 'token-ana', body: undefined })),
    );
    requests[0].answer(200, { updated: true });
    requests[1].answer(200, { updated: true });
    requests[2].answer(200, { updated: false });
    requests[3].answer(200, null);
    assert.deepEqual(await Promise.all(calls), [
      { updated: true }, { updated: true }, { updated: false }, null,
    ]);
  });
});

describe('following an update of the investments', () => {
  const connection = queries.investmentConnection().queryKey;
  let stop: () => void;

  beforeEach(() => {
    mock.timers.enable({ apis: ['setInterval'] });
    // There was no window when it was loaded, and a server never polls.
    environmentManager.setIsServer(() => false);
    startSession(client, 'token-ana');
    stop = new QueryObserver(client, queries.runningInvestmentSync()).subscribe(() => undefined);
  });

  afterEach(() => {
    stop();
    mock.timers.reset();
  });

  it('asks nothing without a broker or with nothing running', () => {
    mock.timers.tick(60_000);
    client.setQueryData<unknown>(connection, null);
    mock.timers.tick(60_000);
    client.setQueryData<unknown>(connection, { sync_status: 'idle' });
    mock.timers.tick(60_000);
    assert.equal(requests.length, 0);
  });

  it('stops when the server says that it was interrupted, until it starts again', () => {
    client.setQueryData<unknown>(connection, { sync_status: 'running', needs_sync: true });
    mock.timers.tick(60_000);
    assert.equal(requests.length, 0);

    client.setQueryData<unknown>(connection, { sync_status: 'running', needs_sync: false });
    mock.timers.tick(1_500);
    assert.equal(requests.length, 1);
  });

  for (const [data, last_report_date, every] of [
    ['the first data', null, 1_500],
    ['newer data', '2026-12-24', 3_000],
  ] as const) {
    it(`waits for ${data} until it ends`, async () => {
      client.setQueryData<unknown>(connection, { sync_status: 'running', last_report_date });
      await settle();
      mock.timers.tick(every - 1);
      assert.equal(requests.length, 0);
      mock.timers.tick(1);
      assert.deepEqual(requests.map(({ path }) => path), ['/investments/connection']);

      requests[0].answer(200, { sync_status: 'idle', last_report_date: '2026-12-25' });
      await settle();
      await settle();
      mock.timers.tick(60_000);
      assert.equal(requests.length, 1);
    });
  }
});

describe('overlapping investment visits and recovery', () => {
  const connection = queries.investmentConnection();
  const interrupted = { id: 'a', sync_status: 'running', needs_sync: true };
  const running = { ...interrupted, needs_sync: false };

  it('allows a manual retry if recovering an interrupted update fails', async () => {
    signIn();
    client.setQueryData<unknown>(connection.queryKey, interrupted);
    const recovery = syncInvestmentsWhenDue(client);
    assert.ok(isInvestmentSyncRunning(client.getQueryData(connection.queryKey), true));
    requests[0].answer(503, {});
    await assert.rejects(recovery);

    assert.equal(isInvestmentSyncRunning(client.getQueryData(connection.queryKey)), false);
    const publish = startBrokerChange(client);
    const retry = investmentsApi.sync();
    requests[1].answer(202, running);
    publish(await retry);
    assert.ok(isInvestmentSyncRunning(client.getQueryData(connection.queryKey)));
  });

  it('shares the visit, recovery and StrictMode replay, then permits a later recovery', async () => {
    signIn();
    client.setQueryData<unknown>(connection.queryKey, interrupted);
    const visits = Array.from({ length: 3 }, () => syncInvestmentsWhenDue(client));
    assert.equal(requests.length, 1);
    requests[0].answer(200, running);
    await Promise.all(visits);
    assert.deepEqual(client.getQueryData(connection.queryKey), running);

    client.setQueryData<unknown>(connection.queryKey, interrupted);
    const recovery = syncInvestmentsWhenDue(client);
    assert.equal(requests.length, 2);
    requests[1].answer(200, running);
    await recovery;
  });

  it('shares the POST when a concurrent GET reveals the interruption first', async () => {
    signIn();
    const get = client.fetchQuery(connection);
    const visit = syncInvestmentsWhenDue(client);
    requests[0].answer(200, interrupted);
    await get;
    const recovery = syncInvestmentsWhenDue(client);
    assert.deepEqual(requests.map(({ method }) => method), ['GET', 'POST']);
    requests[1].answer(200, running);
    await Promise.all([visit, recovery]);
    assert.deepEqual(client.getQueryData(connection.queryKey), running);
  });

  it('does not share requests or publish late answers across sessions', async () => {
    signIn();
    const oldMark = getSessionMark();
    const old = syncInvestmentsWhenDue(client);
    signIn('token-bruno');
    await syncInvestmentsWhenDue(client, oldMark);
    assert.equal(requests.length, 1);
    const current = syncInvestmentsWhenDue(client);
    requests[0].answer(200, running);
    await assert.rejects(old, { name: 'SessionChangedError' });
    assert.equal(client.getQueryData(connection.queryKey), undefined);
    const same = syncInvestmentsWhenDue(client);
    assert.equal(requests.length, 2);
    requests[1].answer(200, null);
    await Promise.all([current, same]);
  });
});
