import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it } from 'node:test';
import { QueryObserver, type QueryClient } from '@tanstack/react-query';
import { api, investmentsApi, SessionChangedError } from '@/lib/api';
import { getToken } from '@/lib/auth';
import { finishBankCallback } from '@/lib/bank-callback';
import { captureBankArrival, consumePendingBankState, savePendingBankState } from '@/lib/banking-state';
import { startBrokerChange } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { endSession, rotateSession, startSession, watchSession } from '@/lib/session';
import { tellOtherTabs } from '@/lib/tabs';
import {
  deliverStorageEvents,
  everythingStored,
  goTo,
  installBrowser,
  inTab,
  openTab,
  requests,
  settle,
  type Tab,
} from './browser';

interface OpenTab {
  tab: Tab;
  client: QueryClient;
  seen: string[];
  close: () => void;
}

function open(tab: Tab): OpenTab {
  const client = createQueryClient();
  const seen: string[] = [];
  const stop = inTab(tab, () =>
    watchSession(client, {
      onExpired: () => seen.push('expired'),
      onChanged: () => seen.push('changed'),
    }),
  );
  return {
    tab,
    client,
    seen,
    close: () => {
      inTab(tab, stop);
      client.clear();
    },
  };
}

let first: OpenTab;
let second: OpenTab;

beforeEach(() => {
  first = open(installBrowser());
  second = open(openTab());
  startSession(first.client, 'token-ana');
  deliverStorageEvents();
  second.seen.length = 0;
});

afterEach(() => {
  first.close();
  second.close();
});

describe('the session, in two tabs', () => {
  it('ends in both, with what each one kept', async () => {
    inTab(second.tab, () => savePendingBankState('from-second', '/settings'));
    second.client.setQueryData<unknown>(queries.dashboard().queryKey, { total_balance: 'ana' });
    const loading = second.client.fetchQuery(queries.accounts());
    loading.catch(() => undefined);

    endSession(first.client);
    deliverStorageEvents();
    await settle();

    assert.deepEqual(second.seen, ['changed']);
    assert.equal(getToken(), null);
    assert.equal(requests[0].signal?.aborted, true);
    assert.equal(second.client.getQueryCache().getAll().length, 0);
    assert.equal(everythingStored().includes('from-second'), false);
  });

  it('goes on in both after changing the password, without the trips of the old one', () => {
    inTab(second.tab, () => savePendingBankState('from-second', '/settings'));
    second.client.setQueryData<unknown>(queries.dashboard().queryKey, {});
    rotateSession(first.client, 'token-new');
    deliverStorageEvents();
    assert.deepEqual([first.seen, second.seen], [[], ['changed']]);
    assert.equal(second.client.getQueryCache().getAll().length, 0);
    assert.equal(everythingStored().includes('from-second'), false);
    void second.client.prefetchQuery(queries.dashboard());
    assert.equal(requests.at(-1)?.token, 'token-new');
  });

  it('rejects an old answer before the tab has even heard of the change', async () => {
    const late = inTab(second.tab, () => api.post('/budgets/copy-previous'));
    rotateSession(first.client, 'token-new');
    requests[0].answer(401, {}); // The password change revoked it.
    await assert.rejects(late, SessionChangedError);
    assert.equal(getToken(), 'token-new');
    assert.deepEqual(second.seen, []);
  });

  it('is checked again in a page that the browser had put aside', () => {
    const show = (persisted: boolean) =>
      inTab(second.tab, () =>
        second.tab.window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted })),
      );
    const hide = () =>
      inTab(second.tab, () => second.tab.window.dispatchEvent(new Event('pagehide')));

    hide();
    show(true);
    assert.deepEqual(second.seen, []);

    hide();
    startSession(first.client, 'token-bruno'); // Its events never arrive.
    show(true);
    assert.deepEqual(second.seen, ['changed']);
  });

  it('is no longer followed once the provider is gone', () => {
    second.close();
    endSession(first.client);
    deliverStorageEvents();
    assert.deepEqual(second.seen, []);
  });
});

describe('trips to the bank, in two tabs', () => {
  it('belong to the tab that started each one', () => {
    savePendingBankState('from-first', '/dashboard');
    inTab(second.tab, () => savePendingBankState('from-second', '/settings'));

    assert.equal(consumePendingBankState('from-second').valid, false);
    inTab(second.tab, () => {
      assert.equal(consumePendingBankState('from-first').valid, false);
      assert.deepEqual(consumePendingBankState('from-second'), { valid: true, returnTo: '/settings' });
    });
    assert.deepEqual(consumePendingBankState('from-first'), { valid: true, returnTo: '/dashboard' });
  });

  it('are not completed by whoever signed in meanwhile in the other one', async () => {
    savePendingBankState('of-ana', '/dashboard');
    first.close(); // The page is at the bank: it hears nothing.
    inTab(second.tab, () => {
      endSession(second.client);
      startSession(second.client, 'token-bruno');
    });

    goTo(first.tab, '/banking/callback?code=c0de&state=of-ana');
    captureBankArrival();
    const answer = await finishBankCallback(first.client);
    assert.equal(answer.status, 'error');
    assert.equal(requests.length, 0);
  });
});

describe('disconnecting, in two tabs', () => {
  it('a bank: the other one drops its data and what it was prefetching', async () => {
    const connections = new QueryObserver(second.client, queries.connections());
    const stop = connections.subscribe(() => undefined);
    requests[0].answer(200, [{ id: 'gone' }]);
    await settle();
    second.client.setQueryData<unknown>(queries.reportsOverview('month', '2026-01-01').queryKey, {});
    void second.client.prefetchQuery(queries.dashboard());

    tellOtherTabs('bank-disconnected');
    assert.equal(requests[1].signal?.aborted, false);
    deliverStorageEvents();
    requests[1].answer(200, { total_balance: 'with the bank' });
    await settle();

    assert.equal(requests[1].signal?.aborted, true);
    const left = second.client.getQueryCache().getAll().map(({ queryKey }) => queryKey);
    assert.deepEqual(left, [['connections']]);
    assert.equal(connections.getCurrentResult().data, undefined);
    assert.equal(requests[2].path, '/banking/connections');
    // Neither a change of session nor a trace of it.
    assert.deepEqual(second.seen, []);
    assert.equal(everythingStored().includes('disconnected'), false);
    stop();
  });

  it('is told every time', async () => {
    for (let n = 0; n < 2; n += 1) {
      second.client.setQueryData<unknown>(queries.accounts().queryKey, []);
      tellOtherTabs('bank-disconnected');
      deliverStorageEvents();
      assert.equal(second.client.getQueryData(queries.accounts().queryKey), undefined);
    }
  });

  it('the broker: a late update of the other one does not bring it back', async () => {
    const connection = queries.investmentConnection().queryKey;
    second.client.setQueryData<unknown>(connection, { id: 'broker' });
    second.client.setQueryData<unknown>(queries.investmentPortfolio().queryKey, {});
    const publish = startBrokerChange(second.client);
    const sync = investmentsApi.sync().then(publish);

    tellOtherTabs('broker-disconnected');
    deliverStorageEvents();
    requests[0].answer(200, { id: 'broker', sync_status: 'running' });

    assert.equal(await sync, false);
    assert.equal(second.client.getQueryData(connection), undefined);
    assert.equal(second.client.getQueryCache().findAll({ queryKey: ['investments'] }).length, 0);
  });
});

describe('new data, in two tabs', () => {
  it('from the banks: the other one asks again for what it shows', async () => {
    const accounts = new QueryObserver(second.client, queries.accounts());
    const stop = accounts.subscribe(() => undefined);
    requests[0].answer(200, [{ id: 'old' }]);
    await settle();
    second.client.setQueryData<unknown>(queries.goals().queryKey, []);

    tellOtherTabs('bank-synced');
    deliverStorageEvents();
    await settle();

    assert.deepEqual(requests.map(({ path }) => path), ['/banking/accounts', '/banking/accounts']);
    // What was there stays on screen meanwhile.
    assert.deepEqual(accounts.getCurrentResult().data, [{ id: 'old' }]);
    assert.equal(second.client.getQueryState(queries.goals().queryKey)?.isInvalidated, false);
    assert.deepEqual(second.seen, []);
    stop();
  });

  it('from the broker: the investments, the net worth and their date', () => {
    const affected = [
      queries.dashboard().queryKey,
      queries.investmentPortfolio().queryKey,
      queries.investmentConnection().queryKey,
    ];
    const others = [queries.accounts().queryKey, queries.goals().queryKey];
    for (const key of [...affected, ...others]) second.client.setQueryData<unknown>(key, {});

    tellOtherTabs('investments-synced');
    deliverStorageEvents();

    const invalidated = (key: readonly unknown[]) =>
      second.client.getQueryState(key)?.isInvalidated;
    assert.deepEqual(affected.map(invalidated), [true, true, true]);
    assert.deepEqual(others.map(invalidated), [false, false]);
    // Nothing is on screen, so nothing is asked for.
    assert.equal(requests.length, 0);
  });
});
