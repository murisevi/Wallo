import assert from 'node:assert/strict';
import { it } from 'node:test';
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { Window } from 'happy-dom';
import { createQueryClient } from '@/lib/query-client';
import { queries } from '@/lib/queries';
import { endSession, startSession } from '@/lib/session';
import type { InvestmentConnectionResponse } from '@/types/investments';
import { waitFor } from './browser';

(globalThis as { __WALLO_COMPONENT_STUBS__?: boolean }).__WALLO_COMPONENT_STUBS__ = true;
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface PendingReq {
  method: string;
  path: string;
  resolve: (status: number, body: unknown) => void;
}

const IDLE_CONNECTION: InvestmentConnectionResponse = {
  id: 'conn-1',
  broker: 'ibkr',
  query_id: 'demo-query',
  status: 'active',
  sync_status: 'idle',
  last_synced_at: '2026-12-30T10:00:00Z',
  last_report_date: '2026-12-30',
  history_from: '2025-01-01',
  history_complete: true,
  last_error_code: null,
  last_error_message: null,
  token_expires_at: null,
  empty_sections: [],
  needs_sync: false,
  is_demo: true,
};

it('useSyncInvestments invalidates connection after 409 even when the caller has unmounted', async () => {
  const win = new Window({ url: 'http://wallo.test/investments' });
  const doc = win.document;

  const globals: Record<string, unknown> = {
    window: win,
    document: doc,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    HTMLElement: win.HTMLElement,
    Node: win.Node,
    Element: win.Element,
    Event: win.Event,
    CustomEvent: win.CustomEvent,
    navigator: win.navigator,
    requestAnimationFrame: (cb: () => void) => setTimeout(cb, 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
  };
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }

  const pendingSyncs: PendingReq[] = [];
  let connectionFetches = 0;

  globalThis.fetch = ((url: string | URL, init?: RequestInit) =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      signal?.addEventListener('abort', () => reject(signal.reason));
      const path = String(url).replace(/^.*\/api\/v1/, '');
      const method = init?.method ?? 'GET';
      if (method === 'POST' && path === '/investments/sync') {
        pendingSyncs.push({
          method,
          path,
          resolve: (status, body) => resolve(Response.json(body, { status })),
        });
        return;
      }
      if (method === 'GET' && path === '/investments/connection') {
        connectionFetches += 1;
        resolve(Response.json({ ...IDLE_CONNECTION, sync_status: 'running' }, { status: 200 }));
        return;
      }
      resolve(Response.json({}, { status: 200 }));
    })) as typeof fetch;

  const client = createQueryClient();
  startSession(client, 'token-ana');
  client.setQueryData(queries.investmentConnection().queryKey, IDLE_CONNECTION);

  const container = doc.createElement('div');
  doc.body.appendChild(container);

  const [{ createRoot }, { useInvestmentConnection, useSyncInvestments }] = await Promise.all([
    import('react-dom/client'),
    import('@/hooks/useInvestments'),
  ]);

  let triggerSync: (() => void) | null = null;
  function SyncTrigger() {
    const sync = useSyncInvestments();
    triggerSync = () => sync.mutate();
    return null;
  }

  function LayoutWatcher({ showPage }: { showPage: boolean }) {
    useInvestmentConnection();
    return showPage ? React.createElement(SyncTrigger) : null;
  }

  let root!: Root;
  const idle = () => {
    assert.equal(client.isMutating(), 0);
    assert.equal(client.isFetching(), 0);
  };

  try {
    await act(async () => {
      root = createRoot(container as unknown as HTMLElement);
      root.render(
        React.createElement(
          QueryClientProvider,
          { client },
          React.createElement(LayoutWatcher, { showPage: true }),
        ),
      );
    });
    await waitFor(idle);
    const initialFetches = connectionFetches;

    // 1. Trigger sync, then leave the page (unmount SyncTrigger) before the 409 arrives.
    await act(async () => {
      triggerSync!();
    });
    await waitFor(() => assert.equal(pendingSyncs.length, 1));

    await act(async () => {
      root.render(
        React.createElement(
          QueryClientProvider,
          { client },
          React.createElement(LayoutWatcher, { showPage: false }),
        ),
      );
    });

    await act(async () => {
      pendingSyncs[0].resolve(409, { detail: 'Ya hay una sincronización en curso.' });
    });
    await waitFor(() => {
      assert.equal(
        connectionFetches,
        initialFetches + 1,
        'A 409 from POST /investments/sync must invalidate and refetch investmentConnection even after unmounting the page',
      );
      assert.equal(
        client.getQueryData<InvestmentConnectionResponse>(queries.investmentConnection().queryKey)
          ?.sync_status,
        'running',
      );
    });

    // 2. Non-409 4xx (e.g. 400) must NOT trigger a connection refetch.
    await act(async () => {
      root.render(
        React.createElement(
          QueryClientProvider,
          { client },
          React.createElement(LayoutWatcher, { showPage: true }),
        ),
      );
    });
    await waitFor(idle);
    const fetchesBefore400 = connectionFetches;

    await act(async () => {
      triggerSync!();
    });
    await waitFor(() => assert.equal(pendingSyncs.length, 2));

    await act(async () => {
      pendingSyncs[1].resolve(400, { detail: 'Solicitud no válida' });
    });
    await waitFor(idle);

    assert.equal(
      connectionFetches,
      fetchesBefore400,
      'A 400 error must not invalidate investmentConnection',
    );
  } finally {
    await act(async () => {
      root?.unmount();
    });
    endSession(client);
    client.clear();
    await win.happyDOM.close();
  }
});
