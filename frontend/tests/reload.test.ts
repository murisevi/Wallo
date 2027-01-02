import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import type { QueryClient } from '@tanstack/react-query';
import {
  clearLoginSyncState,
  markExternalSessionChange,
  markLoginSyncPending,
  takeInitialSyncMode,
} from '@/lib/login-sync';
import { createQueryClient } from '@/lib/query-client';
import { captureReload, hasJustReloaded } from '@/lib/reload';
import { rotateSession, startSession } from '@/lib/session';
import { installBrowser, type Tab } from './browser';

const DAY_MS = 24 * 60 * 60_000;
const OPENED = { type: 'navigate', unloadEventStart: 0 };
const RELOADED = { type: 'reload', unloadEventStart: 12.5 };

let client: QueryClient;
let tab: Tab;

/** Start a page like the browser does, some time after the user asked for it. */
function load(
  entry: { type: string; unloadEventStart: number } | null = RELOADED,
  { after = 2_000, discarded = undefined as boolean | undefined } = {},
): void {
  mock.restoreAll();
  mock.method(performance, 'getEntriesByType', () => (entry ? [entry] : []));
  Object.assign(globalThis, { document: { wasDiscarded: discarded } });
  // The listeners of the page before are gone with it.
  tab.window = Object.assign(new EventTarget(), { location: tab.location });
  Object.assign(globalThis, { window: tab.window });
  clearLoginSyncState();
  setAge(after);
  captureReload();
}

function setAge(ms: number): void {
  mock.method(Date, 'now', () => performance.timeOrigin + ms);
}

function goBackTo(state: unknown): void {
  tab.window.dispatchEvent(Object.assign(new Event('popstate'), { state }));
}

/** Reading and deleting still work. Returns how to make room again. */
function fillStorage(): () => void {
  const write = sessionStorage.setItem;
  sessionStorage.setItem = () => {
    throw new DOMException('full', 'QuotaExceededError');
  };
  return () => {
    sessionStorage.setItem = write;
  };
}

beforeEach(() => {
  tab = installBrowser();
  client = createQueryClient();
  startSession(client, 'token-ana');
  load(OPENED);
});

afterEach(() => {
  mock.restoreAll();
  Reflect.deleteProperty(globalThis, 'document');
  client.clear();
});

describe('whether the user has just reloaded the page', () => {
  it('is sure of it, also in the browsers that never discard a tab', () => {
    load();
    assert.equal(hasJustReloaded(), true);
    load(RELOADED, { discarded: false });
    assert.equal(hasJustReloaded(), true);
  });

  for (const type of ['navigate', 'back_forward', 'prerender']) {
    it(`is not one of type ${type}`, () => {
      load({ type, unloadEventStart: 12.5 });
      assert.equal(hasJustReloaded(), false);
    });
  }

  it('is not a tab that the browser brings back, which had no page to unload', () => {
    load({ type: 'reload', unloadEventStart: 0 });
    assert.equal(hasJustReloaded(), false);
    load(RELOADED, { discarded: true });
    assert.equal(hasJustReloaded(), false);
  });

  it('is not known in a browser that does not tell', () => {
    load(null);
    assert.equal(hasJustReloaded(), false);
  });

  it('lasts a minute, and does not trust a clock that has been changed', () => {
    load();
    for (const [age, expected] of [
      [0, true], [60_000, true], [60_001, false], [-1, false], [DAY_MS, false], [-DAY_MS, false],
    ] as const) {
      setAge(age);
      assert.equal(hasJustReloaded(), expected, `${age} ms`);
    }
  });

  it('is only of the session that was open', () => {
    load();
    rotateSession(client, 'token-new');
    assert.equal(hasJustReloaded(), false);
  });

  it('is not the reload that Next does to go back to an entry that is not its own', () => {
    goBackTo({ other: 1 });
    load();
    assert.equal(hasJustReloaded(), false);
    // The next one is of the user again.
    load();
    assert.equal(hasJustReloaded(), true);
  });

  it('is not confused by the ordinary trips through the history', () => {
    load();
    goBackTo(null);
    goBackTo({ __NA: true });
    load();
    assert.equal(hasJustReloaded(), true);
  });

  it('is not that one either if the storage fills up after opening the page', () => {
    fillStorage();
    goBackTo({ other: 1 });
    load();
    assert.equal(hasJustReloaded(), false);
  });

  it('is not known until there has been room to note it', () => {
    tab.session.clear();
    const makeRoom = fillStorage();
    load(OPENED);
    load();
    assert.equal(hasJustReloaded(), false);
    makeRoom();
    load();
    assert.equal(hasJustReloaded(), false);
    load();
    assert.equal(hasJustReloaded(), true);
  });

  it('is never sure without the storage where that would be noted', () => {
    Object.defineProperty(globalThis, 'sessionStorage', {
      get: () => {
        throw new Error('blocked');
      },
      configurable: true,
    });
    load();
    assert.equal(hasJustReloaded(), false);
    goBackTo({ other: 1 });
  });
});

describe('the first sync after reloading', () => {
  const takeBoth = () => [takeInitialSyncMode('banking'), takeInitialSyncMode('investments')];

  it('is a request of the user, once for each source', () => {
    load();
    assert.deepEqual(takeBoth(), ['reload', 'reload']);
    // Mounted twice, or in the next section.
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
  });

  it('is an ordinary one if the page is looked at later', () => {
    load();
    setAge(61_000);
    assert.deepEqual(takeBoth(), ['automatic', 'automatic']);
  });

  it('is a login if the session had ended', () => {
    load();
    startSession(client, 'token-ana-2');
    markLoginSyncPending(Date.now());
    assert.deepEqual(takeBoth(), ['login', 'login']);
  });

  it('does not reach the session after a change of password', () => {
    load();
    takeBoth();
    rotateSession(client, 'token-new');
    assert.deepEqual(takeBoth(), ['automatic', 'automatic']);
  });

  it('is left to the other tab if it changes the session', () => {
    load();
    startSession(client, 'token-bruno');
    markExternalSessionChange();
    assert.deepEqual(takeBoth(), ['skip', 'skip']);
  });
});
