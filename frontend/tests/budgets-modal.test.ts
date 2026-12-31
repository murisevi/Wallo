import assert from 'node:assert/strict';
import { it } from 'node:test';
import React, { act, useState } from 'react';
import type { Root } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { Window } from 'happy-dom';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import { createQueryClient } from '@/lib/query-client';
import { queries } from '@/lib/queries';
import { endSession, startSession } from '@/lib/session';
import type { Budget, BudgetSummary } from '@/types/budget';

(globalThis as { __WALLO_COMPONENT_STUBS__?: boolean }).__WALLO_COMPONENT_STUBS__ = true;
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function makeBudget(id: string, name: string): Budget {
  return {
    id,
    category_id: `cat-${id}`,
    category_name: name,
    category_display_name: name,
    category_icon: 'utensils',
    category_color: '#F97316',
    amount_limit: '200.00',
    amount_spent: '50.00',
    percentage: 25,
    month: 12,
    year: 2026,
  };
}

function makeSummary(budgets: Budget[]): BudgetSummary {
  return {
    month: 12,
    year: 2026,
    total_limit: String(budgets.length * 200),
    total_spent: '0.00',
    total_available: String(budgets.length * 200),
    percentage: 0,
    status: 'DENTRO DEL LÍMITE',
    budgets,
    comparison_message: '',
    unconverted_currencies: [],
    pending_count: 0,
  };
}

it('moves focus to the next row and then the title when deleting budgets in EditBudgetsModal', async () => {
  const win = new Window({ url: 'http://wallo.test/budgets' });
  const doc = win.document;

  const dialogProto = win.HTMLDialogElement.prototype as unknown as {
    open: boolean;
    showModal?: () => void;
    close?: () => void;
  };
  Object.defineProperty(dialogProto, 'open', {
    get(this: HTMLElement) {
      return this.hasAttribute('open');
    },
    configurable: true,
  });
  dialogProto.showModal = function showModal(this: HTMLElement) {
    this.setAttribute('open', '');
  };
  dialogProto.close = function close(this: HTMLElement) {
    this.removeAttribute('open');
    this.dispatchEvent(new win.Event('close') as unknown as Event);
  };

  const globals: Record<string, unknown> = {
    window: win,
    document: doc,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    HTMLElement: win.HTMLElement,
    HTMLInputElement: win.HTMLInputElement,
    HTMLButtonElement: win.HTMLButtonElement,
    HTMLDialogElement: win.HTMLDialogElement,
    Node: win.Node,
    Element: win.Element,
    Event: win.Event,
    MouseEvent: win.MouseEvent,
    KeyboardEvent: win.KeyboardEvent,
    CustomEvent: win.CustomEvent,
    MutationObserver: win.MutationObserver,
    navigator: win.navigator,
    getComputedStyle: win.getComputedStyle.bind(win),
    requestAnimationFrame: (cb: () => void) => setTimeout(cb, 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
  };
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }

  let serverBudgets = [makeBudget('b1', 'Alimentación'), makeBudget('b2', 'Transporte')];
  let setHostBudgets: ((next: Budget[]) => void) | null = null;

  globalThis.fetch = (async (url: string | URL, init?: RequestInit) => {
    const path = String(url).replace(/^.*\/api\/v1/, '');
    const method = init?.method ?? 'GET';
    if (method === 'DELETE' && path.startsWith('/budgets/')) {
      const id = path.split('/').pop()!;
      serverBudgets = serverBudgets.filter((b) => b.id !== id);
      return new Response(null, { status: 204 });
    }
    if (method === 'GET' && path.startsWith('/budgets')) {
      setHostBudgets?.(serverBudgets);
      return Response.json(makeSummary(serverBudgets), { status: 200 });
    }
    return Response.json({}, { status: 200 });
  }) as typeof fetch;

  const client = createQueryClient();
  startSession(client, 'token-ana');
  setAmountsHidden(false);
  client.setQueryData(queries.budgets(12, 2026).queryKey, makeSummary(serverBudgets));

  const container = doc.createElement('div');
  doc.body.appendChild(container);

  const [{ createRoot }, { EditBudgetsModal }] = await Promise.all([
    import('react-dom/client'),
    import('@/components/features/budgets/EditBudgetsModal'),
  ]);

  function Host() {
    const [budgets, setBudgets] = useState(serverBudgets);
    setHostBudgets = setBudgets;
    return React.createElement(EditBudgetsModal, {
      budgets,
      onClose: () => undefined,
    });
  }

  let root!: Root;
  const flush = async () => {
    await act(async () => {
      for (let i = 0; i < 6; i += 1) {
        await new Promise((r) => setImmediate(r));
      }
    });
  };

  try {
    await act(async () => {
      root = createRoot(container as unknown as HTMLElement);
      root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Host)));
    });
    await flush();

    // 1. Delete first budget ("Alimentación") -> focus must move to the next row ("Transporte"), not body.
    const deleteFirst = doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Alimentación"]',
    ) as unknown as HTMLButtonElement;
    assert.ok(deleteFirst);
    deleteFirst.focus();
    await act(async () => {
      deleteFirst.click();
    });
    // Simulate parent re-render once query refetch returns updated budgets.
    await act(async () => {
      setHostBudgets?.(serverBudgets);
    });
    await flush();

    const activeAfterFirst = doc.activeElement as unknown as HTMLElement | null;
    assert.notEqual(activeAfterFirst, doc.body, 'Focus must not fall to body after deleting first budget');
    assert.equal(
      activeAfterFirst?.getAttribute('aria-label'),
      'Eliminar presupuesto de Transporte',
      'Focus must move to the next row delete button',
    );

    // 2. Delete the last remaining budget ("Transporte") -> focus must move to the modal heading.
    const deleteLast = doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Transporte"]',
    ) as unknown as HTMLButtonElement;
    assert.ok(deleteLast);
    deleteLast.focus();
    await act(async () => {
      deleteLast.click();
    });
    await act(async () => {
      setHostBudgets?.(serverBudgets);
    });
    await flush();

    const activeAfterLast = doc.activeElement as unknown as HTMLElement | null;
    assert.notEqual(activeAfterLast, doc.body, 'Focus must not fall to body after deleting last budget');
    assert.equal(activeAfterLast?.tagName, 'H2', 'Focus must move to the dialog title when no rows remain');
    assert.equal(activeAfterLast?.textContent?.trim(), 'Editar Presupuestos');
  } finally {
    await act(async () => {
      root?.unmount();
    });
    endSession(client);
    client.clear();
    await win.happyDOM.close();
  }
});
