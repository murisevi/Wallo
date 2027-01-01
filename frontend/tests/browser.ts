/**
 * The few browser globals that lib/ uses, and a server whose answers the test controls.
 * There can be several tabs: they share localStorage, and each has its own window,
 * sessionStorage and address.
 */

import { act } from 'react';

const values = new Map<string, string>();

export interface Tab {
  window: EventTarget;
  session: Map<string, string>;
  location: { pathname: string; search: string; hash: string; assign: (url: string) => void };
  /** Where the page has asked to go. */
  visited: string[];
}

let tabs: Tab[] = [];
let current: Tab;
/** Like in a browser, the other tabs hear of a change later, and in order. */
let undelivered: Array<{ to: Tab; key: string | null; oldValue: string | null; newValue: string | null }> = [];

function write(key: string, newValue: string | null): void {
  const oldValue = values.get(key) ?? null;
  if (newValue === null) values.delete(key);
  else values.set(key, newValue);
  if (oldValue === newValue) return;
  for (const to of tabs) if (to !== current) undelivered.push({ to, key, oldValue, newValue });
}

export const storage = {
  getItem: (key: string) => values.get(key) ?? null,
  setItem: (key: string, value: string) => write(key, value),
  removeItem: (key: string) => write(key, null),
};

const sessionStorageOf = ({ session }: Tab) => ({
  getItem: (key: string) => session.get(key) ?? null,
  setItem: (key: string, value: string) => void session.set(key, value),
  removeItem: (key: string) => void session.delete(key),
});

function switchTo(tab: Tab): void {
  current = tab;
  // configurable, because a test may replace it with one that fails.
  Object.defineProperty(globalThis, 'sessionStorage', {
    value: sessionStorageOf(tab),
    configurable: true,
    writable: true,
  });
  Object.assign(globalThis, { window: tab.window });
}

export function openTab(): Tab {
  const visited: string[] = [];
  const location = {
    pathname: '/',
    search: '',
    hash: '',
    assign: (url: string) => void visited.push(url),
  };
  const history = {
    state: null as unknown,
    replaceState(state: unknown, _title: string, url: string) {
      history.state = state;
      const next = new URL(url, 'https://wallo.test');
      Object.assign(location, { pathname: next.pathname, search: next.search, hash: next.hash });
    },
  };
  const window = Object.assign(new EventTarget(), { location, history });
  const tab = { window, session: new Map<string, string>(), location, visited };
  tabs.push(tab);
  return tab;
}

/** Run something as if it happened in that tab. */
export function inTab<T>(tab: Tab, action: () => T): T {
  const previous = current;
  switchTo(tab);
  try {
    return action();
  } finally {
    switchTo(previous);
  }
}

export function goTo(tab: Tab, url: string): void {
  const next = new URL(url, 'https://wallo.test');
  Object.assign(tab.location, { pathname: next.pathname, search: next.search, hash: next.hash });
}

/** Let the other tabs hear of what has changed in localStorage. */
export function deliverStorageEvents(): void {
  const events = undelivered;
  undelivered = [];
  for (const { to, ...change } of events) {
    inTab(to, () => to.window.dispatchEvent(Object.assign(new Event('storage'), change)));
  }
}

/** All that this browser keeps, wherever it is. */
export function everythingStored(): string {
  return JSON.stringify([[...values], tabs.map(({ session }) => [...session])]);
}

export interface PendingRequest {
  path: string;
  method: string;
  token: string | null;
  body: unknown;
  signal: AbortSignal | undefined;
  answer: (status: number, body: unknown) => void;
  fail: () => void;
}

export const requests: PendingRequest[] = [];

export function installBrowser(): Tab {
  values.clear();
  requests.length = 0;
  tabs = [];
  undelivered = [];
  const tab = openTab();
  switchTo(tab);
  Object.assign(globalThis, {
    localStorage: storage,
    fetch: (url: string, init: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        const headers = init.headers as Record<string, string>;
        const signal = init.signal ?? undefined;
        signal?.addEventListener('abort', () => reject(signal.reason));
        requests.push({
          path: url.replace(/^.*\/api\/v1/, ''),
          method: init.method ?? 'GET',
          token: headers.Authorization?.replace('Bearer ', '') ?? null,
          body: init.body ? JSON.parse(String(init.body)) : undefined,
          signal,
          answer: (status, body) =>
            resolve(status === 204 ? new Response(null, { status }) : Response.json(body, { status })),
          fail: () => reject(new TypeError('Failed to fetch')),
        });
      }),
  });
  return tab;
}

/** Let the pending promise callbacks run. */
export const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

/** Wait, rendering with React, until `check` stops throwing. */
export async function waitFor(check: () => void): Promise<void> {
  const deadline = Date.now() + 5000;
  for (;;) {
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 1)));
    try {
      return check();
    } catch (err) {
      if (Date.now() > deadline) throw err;
    }
  }
}
