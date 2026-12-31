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
import { waitFor } from './browser';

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
  await act(async () => {
    root = createRoot(container as unknown as HTMLElement);
    root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Host)));
  });

  return {
    doc: doc as unknown as Document,
    async setBudgets(next: Budget[]) {
      currentBudgets = next;
      await act(async () => {
        setHostBudgets?.(next);
      });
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

const BUDGETS = [
  makeBudget('b1', 'Alimentación'),
  makeBudget('b2', 'Transporte'),
  makeBudget('b3', 'Ocio'),
];

/** The modal with deletes that stay unanswered until the test answers them. */
async function mountWithHeldDeletes() {
  const deletes: { id: string; answer: (status: number, statusText?: string) => void }[] = [];
  const h = await mountEditBudgetsModal({
    initialBudgets: BUDGETS,
    onDeleteRequest: (id) =>
      new Promise<Response>((resolve) => {
        deletes.push({
          id,
          answer: (status, statusText) => resolve(new Response(null, { status, statusText })),
        });
      }),
  });

  const button = (label: string) =>
    h.doc.querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement;
  const trash = (name: string) => button(`Eliminar presupuesto de ${name}`);
  const input = (name: string) =>
    h.doc.querySelector(`input[aria-label="Límite de ${name}"]`) as HTMLInputElement;

  return {
    ...h,
    deletes,
    button,
    trash,
    input,
    /** Click a trash button and wait until the request is on its way. */
    async remove(name: string) {
      const target = trash(name);
      target.focus();
      await act(async () => {
        target.click();
      });
      await waitFor(() => assert.equal(trash('Ocio').disabled, true, 'delete is pending'));
    },
    /** Answer the delete and wait until the modal is usable again. */
    async answer(status: number, statusText?: string) {
      await act(async () => {
        deletes.at(-1)!.answer(status, statusText);
      });
      await waitFor(() => assert.equal(trash('Ocio').disabled, false, 'delete has finished'));
    },
  };
}

function assertOnTitle(doc: Document, when: string): void {
  const active = doc.activeElement as HTMLElement | null;
  assert.equal(active?.tagName, 'H2', `focus must be on the title ${when}`);
}

it('opens with initial focus on the Close button (L4)', async () => {
  const h = await mountWithHeldDeletes();
  try {
    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Cerrar',
    );
    assert.equal(h.doc.querySelector('h2')?.hasAttribute('tabindex'), false);
  } finally {
    await h.unmount();
  }
});

it('never leaves focus on a button that Enter would trigger after a delete (B2)', async () => {
  const h = await mountWithHeldDeletes();
  try {
    await h.remove('Alimentación');
    assertOnTitle(h.doc, 'while the delete is pending');
    await h.answer(204);
    assertOnTitle(h.doc, 'before the list refreshes');
    await h.setBudgets(BUDGETS.slice(1));
    assertOnTitle(h.doc, 'after the list refreshes');

    await h.remove('Transporte');
    await h.answer(204);
    await h.setBudgets([]);
    assertOnTitle(h.doc, 'when no rows are left');
    assert.deepEqual(h.deletes.map((d) => d.id), ['b1', 'b2']);
  } finally {
    await h.unmount();
  }
});

it('moves focus to the title when the focused field of the deleted row goes away (B2)', async () => {
  const h = await mountWithHeldDeletes();
  try {
    await h.remove('Alimentación');
    await h.answer(204);
    await act(async () => {
      h.input('Alimentación').focus();
    });
    await h.setBudgets(BUDGETS.slice(1));
    assertOnTitle(h.doc, 'after its row is removed');
  } finally {
    await h.unmount();
  }
});

it('does not steal focus from another field when a delayed budget list refresh arrives after delete (B1)', async () => {
  const h = await mountWithHeldDeletes();
  try {
    await h.remove('Alimentación');
    await h.answer(204);
    await act(async () => {
      h.input('Transporte').focus();
    });
    await h.setBudgets(BUDGETS.slice(1));
    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Límite de Transporte',
    );
  } finally {
    await h.unmount();
  }
});

it('shows a Spanish role="alert" error and stays off the buttons when deleting fails (L5)', async () => {
  const h = await mountWithHeldDeletes();
  try {
    await h.remove('Alimentación');
    await h.answer(500, 'Internal Server Error');
    await waitFor(() => {
      const alert = h.doc.querySelector('[role="alert"]');
      assert.match(alert?.textContent ?? '', /No se pudo eliminar el presupuesto/);
      assert.ok(alert?.className.includes('text-red-600'), 'the error is red');
    });
    assertOnTitle(h.doc, 'after a failed delete');

    // A failure does not take the user away from where they have gone.
    await h.remove('Alimentación');
    await act(async () => {
      h.input('Transporte').focus();
    });
    await h.answer(500, 'Internal Server Error');
    await waitFor(() => assert.ok(h.doc.querySelector('[role="alert"]'), 'error is shown'));
    assert.equal(
      (h.doc.activeElement as HTMLElement | null)?.getAttribute('aria-label'),
      'Límite de Transporte',
    );
  } finally {
    await h.unmount();
  }
});
