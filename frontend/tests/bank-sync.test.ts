import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import {
  environmentManager,
  MutationObserver,
  QueryObserver,
  type QueryClient,
} from '@tanstack/react-query';
import { getSessionMark } from '@/lib/auth';
import { BANK_SYNC, syncBanksNow, syncBanksOnVisit, type BankVisit } from '@/lib/bank-sync';
import { finishBankSync } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { startSession } from '@/lib/session';
import { syncInvestmentsWhenDue } from '@/hooks/useInvestments';
import { installBrowser, requests, settle } from './browser';

let client: QueryClient;
let stops: Array<() => void>;

beforeEach(() => {
  installBrowser();
  // There was no window when it was loaded, and a server never polls nor reads again.
  environmentManager.setIsServer(() => false);
  mock.timers.enable({ apis: ['setInterval'] });
  client = createQueryClient();
  const { queries: options } = client.getDefaultOptions();
  client.setDefaultOptions({ queries: { ...options, retry: false } });
  startSession(client, 'token-ana');
  stops = [];
});

afterEach(() => {
  for (const stop of stops) stop();
  mock.timers.reset();
  mock.restoreAll();
  client.clear();
});

const paths = () => requests.map(({ path }) => path);
const bank = (is_syncing: boolean) => [{ id: 'a', status: 'active', is_syncing }];
const last = (path: string) => requests.filter((one) => one.path === path).at(-1);

/** What is on screen in Inicio, and what follows the server from every page. */
async function showDashboard(is_syncing = false): Promise<void> {
  client.setQueryData<unknown>(queries.dashboard().queryKey, {});
  client.setQueryData<unknown>(queries.connections().queryKey, bank(is_syncing));
  stops.push(
    new QueryObserver(client, { ...queries.dashboard(), staleTime: Infinity }).subscribe(() => {}),
    new QueryObserver(client, queries.runningBankSync()).subscribe(() => {}),
  );
  await settle();
  assert.deepEqual(paths(), []);
}

/** The mutation of useAutomaticBankSync, without React. */
function visit(kind: BankVisit['visit'], values: Partial<BankVisit> = {}): Promise<unknown> {
  const observer = new MutationObserver(client, {
    mutationKey: BANK_SYNC,
    mutationFn: (one: BankVisit) => syncBanksOnVisit(client, one),
    onSuccess: (result) => {
      if (result === 'updated') finishBankSync(client);
    },
  });
  return observer.mutate({ visit: kind, at: Date.now(), mark: getSessionMark(), ...values });
}

describe('what a visit asks the banks', () => {
  for (const [kind, path] of [
    ['login', '/banking/sync/login'],
    ['reload', '/banking/sync/reload'],
    ['automatic', '/banking/sync/automatic'],
    ['return', '/banking/sync/automatic'],
  ] as const) {
    it(`goes to ${path} for ${kind}`, async () => {
      const answer = visit(kind);
      await settle();
      assert.deepEqual(paths(), [path]);
      requests[0].answer(200, { updated: false });
      assert.equal(await answer, 'recent');
    });
  }

  it('no longer says that the user is waiting if it leaves later', async () => {
    const now = Date.now();
    for (const age of [61_000, -1_000]) {
      for (const kind of ['reload', 'login'] as const) void visit(kind, { at: now - age });
    }
    await settle();
    assert.deepEqual(new Set(paths()), new Set(['/banking/sync/automatic']));
    assert.equal(requests.length, 4);
  });

  it('is not sent with the session of somebody else, nor without any', async () => {
    const mark = getSessionMark();
    startSession(client, 'token-bruno');
    assert.equal(await visit('reload', { mark }), 'recent');
    assert.equal(await visit('reload', { mark: null }), 'recent');
    assert.equal(requests.length, 0);
  });

  it('changes nothing for the investments', async () => {
    const answer = syncInvestmentsWhenDue(client);
    assert.deepEqual(paths(), ['/investments/sync/automatic']);
    requests[0].answer(200, null);
    await answer;
  });
});

describe('when the answer of the banks arrives', () => {
  it('reads everything again, once', async () => {
    await showDashboard(true); // Read halfway
    const answer = visit('reload');
    await settle();
    requests[0].answer(200, { updated: true });
    assert.equal(await answer, 'updated');
    await settle();
    assert.deepEqual(paths().slice(1).sort(), ['/banking/connections', '/dashboard/']);
    last('/banking/connections')?.answer(200, bank(false));
    last('/dashboard/')?.answer(200, {});
    await settle();
    mock.timers.tick(60_000);
    await settle();
    assert.equal(requests.length, 3);
  });

  it('reads nothing if there is nothing new', async () => {
    await showDashboard();
    const answer = visit('reload');
    await settle();
    requests[0].answer(200, { updated: false });
    await answer;
    await settle();
    assert.equal(requests.length, 1);
  });
});

describe('when the answer is lost', () => {
  for (const [name, lose] of [
    ['the network fails', () => requests[0].fail()],
    ['the server answers 500', () => requests[0].answer(500, {})],
    ['nginx gets tired of waiting', () => requests[0].answer(504, {})],
  ] as const) {
    it(`follows the server until it ends if ${name}`, async () => {
      await showDashboard();
      const answer = visit('reload');
      await settle();
      lose();
      await settle();
      last('/banking/connections')?.answer(200, bank(true));
      assert.equal(await answer, 'running');
      await settle();
      // The bank is not asked twice, and what is stored is still the old data.
      assert.deepEqual(paths(), ['/banking/sync/reload', '/banking/connections']);

      mock.timers.tick(4_999);
      assert.equal(requests.length, 2);
      mock.timers.tick(1);
      await settle();
      assert.equal(requests.length, 3);
      last('/banking/connections')?.answer(200, bank(true));
      await settle();
      mock.timers.tick(5_000);
      await settle();
      last('/banking/connections')?.answer(200, bank(false));
      await settle();
      await settle();
      assert.equal(paths().filter((path) => path === '/dashboard/').length, 1);
      last('/banking/connections')?.answer(200, bank(false));
      last('/dashboard/')?.answer(200, {});
      await settle();
      const { length } = requests;
      mock.timers.tick(60_000);
      await settle();
      assert.equal(requests.length, length);
      assert.ok(!paths().includes('/banking/sync/automatic'));
    });
  }

  it('is a failure if the server is doing nothing, also for the button', async () => {
    await showDashboard();
    for (const ask of [() => visit('reload'), () => syncBanksNow(client)]) {
      requests.length = 0;
      const answer = assert.rejects(ask(), { name: 'NetworkError' });
      await settle();
      requests[0].fail();
      await settle();
      last('/banking/connections')?.answer(200, bank(false));
      await answer;
    }
  });

  it('is a failure if the server cannot be asked either', async () => {
    await showDashboard(true); // What was known before does not count
    const answer = assert.rejects(syncBanksNow(client), { name: 'NetworkError' });
    requests[0].fail();
    await settle();
    last('/banking/connections')?.fail();
    await answer;
  });

  it('asks nothing else after an answer that is final', async () => {
    await showDashboard();
    const answer = assert.rejects(visit('reload'), { status: 429 });
    await settle();
    requests[0].answer(429, { detail: 'x' });
    await answer;
    assert.equal(requests.length, 1);
  });
});
