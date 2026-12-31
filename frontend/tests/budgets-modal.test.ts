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

interface ModalHarness {
  doc: Document;
  setBudgets: (next: Budget[]) => Promise<void>;
  flush: () => Promise<void>;
  unmount: () => Promise<void>;
}

async function mountEditBudgetsModal(options: {
  initialBudgets: Budget[];
  onDeleteRequest: (id: string) => Promise<Response>;
}): Promise<ModalHarness> {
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
  // Mirror native HTMLDialogElement.showModal initial focus: first focusable element
  // inside the dialog (including elements with an explicit tabindex attribute, such as tabindex="-1").
  dialogProto.showModal = function showModal(this: HTMLElement) {
    this.setAttribute('open', '');
    const firstFocusable = this.querySelector(
      '[tabindex], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href]',
    ) as HTMLElement | null;
    firstFocusable?.focus();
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

  let currentBudgets = [...options.initialBudgets];
  let setHostBudgets: ((next: Budget[]) => void) | null = null;

  globalThis.fetch = (async (url: string | URL, init?: RequestInit) => {
    const path = String(url).replace(/^.*\/api\/v1/, '');
    const method = init?.method ?? 'GET';
    if (method === 'DELETE' && path.startsWith('/budgets/')) {
      const id = path.split('/').pop()!;
      return options.onDeleteRequest(id);
    }
    if (method === 'GET' && path.startsWith('/budgets')) {
      return Response.json(makeSummary(currentBudgets), { status: 200 });
    }
    return Response.json({}, { status: 200 });
  }) as typeof fetch;

  const client = createQueryClient();
  startSession(client, 'token-ana');
  setAmountsHidden(false);
  client.setQueryData(queries.budgets(12, 2026).queryKey, makeSummary(currentBudgets));

  const container = doc.createElement('div');
  doc.body.appendChild(container);

  const [{ createRoot }, { EditBudgetsModal }] = await Promise.all([
    import('react-dom/client'),
    import('@/components/features/budgets/EditBudgetsModal'),
  ]);

  function Host() {
    const [budgets, setBudgets] = useState(currentBudgets);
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

  await act(async () => {
    root = createRoot(container as unknown as HTMLElement);
    root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Host)));
  });
  await flush();

  return {
    doc: doc as unknown as Document,
    flush,
    async setBudgets(next: Budget[]) {
      currentBudgets = next;
      await act(async () => {
        setHostBudgets?.(next);
      });
      await flush();
    },
    async unmount() {
      await act(async () => {
        root?.unmount();
      });
      endSession(client);
      client.clear();
      await win.happyDOM.close();
    },
  };
}

it('opens with initial focus on the Close button and restores focus when deleting budgets', async () => {
  const b1 = makeBudget('b1', 'Alimentación');
  const b2 = makeBudget('b2', 'Transporte');
  let remaining = [b1, b2];

  const h = await mountEditBudgetsModal({
    initialBudgets: remaining,
    onDeleteRequest: async (id) => {
      remaining = remaining.filter((b) => b.id !== id);
      return new Response(null, { status: 204 });
    },
  });

  try {
    // L4: Initial focus on open must land on the Close button (same as main), not the heading.
    const initialActive = h.doc.activeElement as HTMLElement | null;
    assert.equal(
      initialActive?.getAttribute('aria-label'),
      'Cerrar',
      'Initial focus when opening EditBudgetsModal must start on the Close button',
    );
    const heading = h.doc.querySelector('h2');
    assert.equal(heading?.hasAttribute('tabindex'), false, 'Heading must not have tabindex on open');

    // 1. Delete first budget -> focus moves to the next row ("Transporte"), not body.
    const deleteFirst = h.doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Alimentación"]',
    ) as HTMLButtonElement;
    deleteFirst.focus();
    await act(async () => {
      deleteFirst.click();
    });
    await h.setBudgets(remaining);

    const activeAfterFirst = h.doc.activeElement as HTMLElement | null;
    assert.notEqual(activeAfterFirst?.tagName, 'BODY', 'Focus must not fall to body after deleting first budget');
    assert.equal(
      activeAfterFirst?.getAttribute('aria-label'),
      'Eliminar presupuesto de Transporte',
    );

    // 2. Delete the last remaining budget -> focus moves to the modal heading.
    const deleteLast = h.doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Transporte"]',
    ) as HTMLButtonElement;
    deleteLast.focus();
    await act(async () => {
      deleteLast.click();
    });
    await h.setBudgets(remaining);

    const activeAfterLast = h.doc.activeElement as HTMLElement | null;
    assert.notEqual(activeAfterLast?.tagName, 'BODY', 'Focus must not fall to body after deleting last budget');
    assert.equal(activeAfterLast?.tagName, 'H2');
    assert.equal(activeAfterLast?.textContent?.trim(), 'Editar Presupuestos');
  } finally {
    await h.unmount();
  }
});

it('does not steal focus from another field when a delayed budget list refresh arrives after delete (B1)', async () => {
  const b1 = makeBudget('b1', 'Alimentación');
  const b2 = makeBudget('b2', 'Transporte');
  const b3 = makeBudget('b3', 'Ocio');

  const h = await mountEditBudgetsModal({
    initialBudgets: [b1, b2, b3],
    onDeleteRequest: async () => new Response(null, { status: 204 }),
  });

  try {
    const deleteFirst = h.doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Alimentación"]',
    ) as HTMLButtonElement;
    deleteFirst.focus();

    // DELETE succeeds, but the refreshed list has not arrived yet (slow network).
    await act(async () => {
      deleteFirst.click();
    });
    await h.flush();

    // Before the list refreshes, the user focuses the limit input of Transporte to edit it.
    const transportInput = h.doc.querySelector(
      'input[aria-label="Límite de Transporte"]',
    ) as HTMLInputElement;
    assert.ok(transportInput);
    await act(async () => {
      transportInput.focus();
    });
    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Límite de Transporte',
    );

    // Now the delayed list refresh arrives without b1: focus must stay on Transporte's input!
    await h.setBudgets([b2, b3]);

    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Límite de Transporte',
      'Delayed list refresh after delete must not pull focus away from another field',
    );
  } finally {
    await h.unmount();
  }
});

it('shows a Spanish role="alert" error inside EditBudgetsModal when deleting a budget fails (L5)', async () => {
  const b1 = makeBudget('b1', 'Alimentación');
  const b2 = makeBudget('b2', 'Transporte');
  let resolveDelete!: (res: Response) => void;

  const h = await mountEditBudgetsModal({
    initialBudgets: [b1, b2],
    onDeleteRequest: () =>
      new Promise<Response>((resolve) => {
        resolveDelete = resolve;
      }),
  });

  try {
    const deleteFirst = h.doc.querySelector(
      'button[aria-label="Eliminar presupuesto de Alimentación"]',
    ) as HTMLButtonElement;
    deleteFirst.focus();
    await act(async () => {
      deleteFirst.click();
    });
    await h.flush();
    // Simulate Chromium blurring the focused button while disabled={isPending} is true.
    assert.equal(deleteFirst.disabled, true);
    (h.doc.body as HTMLElement).focus();

    await act(async () => {
      resolveDelete(new Response(null, { status: 500, statusText: 'Internal Server Error' }));
    });
    await h.flush();

    const alert = h.doc.querySelector('[role="alert"]');
    assert.ok(alert, 'EditBudgetsModal must show role="alert" when delete fails');
    assert.match(alert.textContent ?? '', /No se pudo eliminar el presupuesto/);
    assert.ok(alert.className.includes('text-red-600'));
    assert.notEqual(
      (h.doc.activeElement as HTMLElement | null)?.tagName,
      'BODY',
      'Focus must not remain on body after a failed delete',
    );
    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Eliminar presupuesto de Alimentación',
    );
  } finally {
    await h.unmount();
  }
});
