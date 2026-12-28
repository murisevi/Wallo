import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import type { QueryClient } from '@tanstack/react-query';
import nextConfig from '../next.config';
import { finishBankCallback } from '@/lib/bank-callback';
import {
  captureBankArrival,
  consumePendingBankState,
  isBankCallback,
  leaveForBank,
  PendingStateError,
  savePendingBankState,
} from '@/lib/banking-state';
import { createQueryClient } from '@/lib/query-client';
import { endSession, startSession } from '@/lib/session';
import { goTo, installBrowser, requests, settle, type Tab } from './browser';

const STORAGE_KEY = 'wallo:banking_oauth_states';
const CALLBACKS = ['/connect/callback', '/banking/callback', '/settings/callback'];

let client: QueryClient;
let tab: Tab;

beforeEach(() => {
  tab = installBrowser();
  client = createQueryClient();
  startSession(client, 'token-ana');
});

afterEach(() => {
  client.clear();
  mock.timers.reset();
});

/** The bank sends the user back: a new page, whose first code is instrumentation-client. */
function comeBack(query: string, pathname = '/banking/callback'): void {
  goTo(tab, `${pathname}${query}`);
  captureBankArrival();
}

describe('the address the bank sends the user back to', () => {
  for (const pathname of CALLBACKS) {
    it(`loses the code and the state on arrival at ${pathname}`, () => {
      comeBack('?code=c0de&state=st4te#fragment', pathname);
      assert.deepEqual([tab.location.pathname, tab.location.search, tab.location.hash], [pathname, '', '']);
    });

    it(`is a page of its own at ${pathname}, not a redirect that repeats them`, async () => {
      assert.ok(existsSync(new URL(`../src/app/(dashboard)${pathname}/page.tsx`, import.meta.url)));
      const { default: config } = await import(new URL('../next.config.ts', import.meta.url).href);
      assert.equal(config.redirects, undefined);
      assert.equal(isBankCallback(pathname), true);
    });
  }

  it('excludes all three callback routes from next dev incoming request logs', () => {
    const logging = nextConfig.logging;
    assert.ok(logging && typeof logging === 'object');
    const incoming = logging.incomingRequests;
    assert.ok(incoming && typeof incoming === 'object' && Array.isArray(incoming.ignore));
    const matches = (url: string) => incoming.ignore!.some((pattern) => pattern.test(url));

    assert.equal(matches('/banking/callback?code=c&state=s'), true);
    assert.equal(matches('/connect/callback?code=c&state=s'), true);
    assert.equal(matches('/settings/callback?code=c&state=s'), true);
    assert.equal(matches('/dashboard'), false);
    assert.equal(matches('/settings'), false);
  });

  it('leaves the other pages alone', () => {
    comeBack('?category_id=uncategorized', '/transactions');
    assert.equal(tab.location.search, '?category_id=uncategorized');
    assert.equal(isBankCallback('/dashboard'), false);
  });

  it('is of no use after the session has ended', async () => {
    savePendingBankState('st4te', '/dashboard');
    comeBack('?code=c0de&state=st4te');
    endSession(client);
    startSession(client, 'token-bruno');
    assert.equal((await finishBankCallback(client)).status, 'error');
    assert.equal(requests.length, 0);
  });
});

describe('a valid return', () => {
  it('is exchanged once, however many times the page is mounted', async () => {
    savePendingBankState('st4te', '/settings');
    comeBack('?code=c0de&state=st4te');
    const first = finishBankCallback(client);
    const second = finishBankCallback(client);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].path, '/banking/callback');
    assert.deepEqual(requests[0].body, { code: 'c0de', state: 'st4te' });
    requests[0].answer(200, [{ id: 'account' }]);
    assert.deepEqual(await first, { status: 'success', returnTo: '/settings' });
    assert.deepEqual(await second, await first);
    assert.deepEqual(await finishBankCallback(client), await first);
    assert.equal(requests.length, 1);
  });

  it('explains that the bank has no accounts', async () => {
    savePendingBankState('st4te', '/dashboard');
    comeBack('?code=c0de&state=st4te');
    const result = finishBankCallback(client);
    requests[0].answer(200, []);
    const answer = await result;
    assert.equal(answer.status === 'error' && answer.noAccounts, true);
  });

  it('shows the reason of the server when it refuses it', async () => {
    savePendingBankState('st4te', '/dashboard');
    comeBack('?code=c0de&state=st4te');
    const result = finishBankCallback(client);
    requests[0].answer(400, { detail: 'La autorización ha caducado.' });
    assert.deepEqual(await result, { status: 'error', message: 'La autorización ha caducado.' });
  });

  for (const [failure, respond] of [
    ['a server error', () => requests[0].answer(502, { detail: 'x' })],
    ['a lost connection', () => requests[0].fail()],
  ] as const) {
    it(`is not repeated after ${failure}: it may have worked`, async () => {
      savePendingBankState('st4te', '/dashboard');
      comeBack('?code=c0de&state=st4te');
      const result = finishBankCallback(client);
      respond();
      const answer = await result;
      assert.match(answer.status === 'error' ? answer.message : '', /Comprueba en Configuración/);
      await settle();
      assert.equal(requests.length, 1);
    });
  }
});

describe('a return that is not valid asks the server nothing', () => {
  async function refused(query: string): Promise<string> {
    comeBack(query);
    const answer = await finishBankCallback(client);
    await settle();
    assert.equal(requests.length, 0);
    assert.equal(answer.status, 'error');
    return answer.status === 'error' ? answer.message : '';
  }

  it('without parameters, or reloading the page', async () => {
    assert.match(await refused(''), /No hay ninguna autorización/);
  });

  it('with a state that this tab did not ask for', async () => {
    savePendingBankState('mine', '/dashboard');
    assert.match(await refused('?code=c0de&state=another'), /no corresponde/);
    assert.equal(consumePendingBankState('mine').valid, true);
  });

  // They exist in every object, so looking them up in one is not enough.
  for (const name of ['constructor', '__proto__', 'toString', 'hasOwnProperty', 'valueOf']) {
    it(`with the state "${name}"`, async () => {
      savePendingBankState('mine', '/dashboard');
      assert.match(await refused(`?code=c0de&state=${name}`), /no corresponde/);
    });
  }

  it('when the user did not give permission, and the state is spent', async () => {
    savePendingBankState('st4te', '/dashboard');
    const message = await refused('?error=access_denied&error_description=PRIVADO&state=st4te');
    assert.match(message, /no ha concedido el permiso/);
    assert.equal(message.includes('PRIVADO'), false);
    assert.equal(consumePendingBankState('st4te').valid, false);
  });

  it('when it has expired', async () => {
    mock.timers.enable({ apis: ['Date'], now: Date.parse('2026-06-01T12:00:00Z') });
    savePendingBankState('st4te', '/dashboard');
    mock.timers.tick(15 * 60_000 + 1);
    assert.match(await refused('?code=c0de&state=st4te'), /ya ha caducado/);
  });

  for (const [what, stored] of [
    ['that is not JSON', '{'],
    ['that is a list', '["st4te"]'],
    ['that is nothing', 'null'],
    ['without a session', '{"st4te":{"returnTo":"/dashboard","createdAt":1}}'],
    ['from the future', JSON.stringify({ st4te: { returnTo: '/dashboard', createdAt: 9e15, session: 'x' } })],
    ['with a date that is not one', '{"st4te":{"returnTo":"/dashboard","createdAt":"1","session":"x"}}'],
  ]) {
    it(`with something stored ${what}`, async () => {
      tab.session.set(STORAGE_KEY, stored);
      assert.match(await refused('?code=c0de&state=st4te'), /no corresponde/);
    });
  }

  it('with an address of someone else to go back to', async () => {
    savePendingBankState('st4te', '/dashboard');
    const stored = tab.session.get(STORAGE_KEY) ?? '';
    tab.session.set(STORAGE_KEY, stored.replace('/dashboard', 'https://evil.example/'));
    assert.match(await refused('?code=c0de&state=st4te'), /no corresponde/);
  });
});

describe('leaving for the bank', () => {
  const answer = { url: 'https://banco.test/entrar', authorization_id: 'a', state: 'st4te' };

  it('remembers the trip first', () => {
    leaveForBank(answer, '/settings');
    assert.deepEqual(tab.visited, ['https://banco.test/entrar']);
    assert.deepEqual(consumePendingBankState('st4te'), { valid: true, returnTo: '/settings' });
  });

  const full = () => {
    throw new DOMException('full', 'QuotaExceededError');
  };
  for (const [problem, breakStorage] of [
    ['full', () => Object.assign(sessionStorage, { setItem: full })],
    ['silently ignored', () => Object.assign(sessionStorage, { setItem: () => undefined })],
    [
      'blocked',
      () =>
        Object.defineProperty(globalThis, 'sessionStorage', {
          configurable: true,
          get: () => {
            throw new DOMException('blocked', 'SecurityError');
          },
        }),
    ],
  ] as const) {
    it(`stays, and can be tried again, if the storage is ${problem}`, () => {
      breakStorage();
      assert.throws(() => leaveForBank(answer, '/settings'), PendingStateError);
      assert.deepEqual(tab.visited, []);
      assert.deepEqual(consumePendingBankState('st4te'), { valid: false, returnTo: null });
      endSession(client); // Does not fail either.
    });
  }

  it('replaces what cannot be read', () => {
    tab.session.set(STORAGE_KEY, '{');
    leaveForBank(answer, '/settings');
    assert.equal(consumePendingBankState('st4te').valid, true);
  });

  it('keeps a limited number of trips, the most recent ones', () => {
    for (let n = 0; n < 12; n += 1) savePendingBankState(`trip-${n}`, '/dashboard');
    assert.equal(consumePendingBankState('trip-1').valid, false);
    assert.equal(consumePendingBankState('trip-2').valid, true);
    assert.equal(consumePendingBankState('trip-11').valid, true);
  });
});
