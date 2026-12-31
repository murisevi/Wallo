import assert from 'node:assert/strict';
import { it } from 'node:test';
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { Window } from 'happy-dom';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import { createQueryClient } from '@/lib/query-client';
import { endSession, startSession } from '@/lib/session';
import type { GoalSummary, SavingsGoal } from '@/types/goals';

(globalThis as { __WALLO_COMPONENT_STUBS__?: boolean }).__WALLO_COMPONENT_STUBS__ = true;
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface RecordedRequest {
  method: string;
  path: string;
  body: unknown;
  resolve: (status: number, body?: unknown, statusText?: string) => void;
  reject: () => void;
}

interface GoalsHarness {
  window: Window;
  document: Document;
  container: HTMLElement;
  requests: RecordedRequest[];
  unmount: () => Promise<void>;
  flush: () => Promise<void>;
}

function makeGoal(overrides: Partial<SavingsGoal> = {}): SavingsGoal {
  return {
    id: 'goal-a',
    user_id: 'u1',
    name: 'Viaje A',
    icon: 'plane',
    color: '#3B82F6',
    target_amount: '1000.00',
    current_amount: '100.00',
    monthly_contribution: null,
    deadline: null,
    priority: 0,
    status: 'active',
    completed_at: null,
    created_at: '2026-01-01T10:00:00Z',
    updated_at: '2026-01-01T10:00:00Z',
    percentage: 10,
    days_remaining: null,
    estimated_completion_date: null,
    pace_status: null,
    motivational_message: 'Buen comienzo',
    recent_contributions: [],
    ...overrides,
  };
}

function makeSummary(goals: SavingsGoal[]): GoalSummary {
  return {
    goals,
    total_saved: '100.00',
    total_target: '2000.00',
    total_balance: '5000.00',
    reserved_for_goals: '100.00',
    available_to_reserve: '4900.00',
    active_count: goals.filter((g) => g.status === 'active').length,
    completed_count: goals.filter((g) => g.status === 'completed').length,
  };
}

async function mountGoalsPage(
  responder: (req: RecordedRequest) => void,
): Promise<GoalsHarness> {
  const win = new Window({ url: 'http://wallo.test/goals' });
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
    HTMLSelectElement: win.HTMLSelectElement,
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

  const requests: RecordedRequest[] = [];
  globalThis.fetch = ((url: string | URL, init?: RequestInit) =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      signal?.addEventListener('abort', () => reject(signal.reason));
      const req: RecordedRequest = {
        method: init?.method ?? 'GET',
        path: String(url).replace(/^.*\/api\/v1/, ''),
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
        resolve: (status, body, statusText = '') => {
          if (status === 204) {
            resolve(new Response(null, { status, statusText }));
          } else if (body === undefined) {
            resolve(new Response(null, { status, statusText }));
          } else {
            resolve(Response.json(body, { status, statusText }));
          }
        },
        reject: () => reject(new TypeError('Failed to fetch')),
      };
      requests.push(req);
      responder(req);
    })) as typeof fetch;

  const client = createQueryClient();
  startSession(client, 'token-ana');
  setAmountsHidden(false);

  const container = doc.createElement('div');
  doc.body.appendChild(container);

  const [{ createRoot }, { default: GoalsPage }] = await Promise.all([
    import('react-dom/client'),
    import('@/app/(dashboard)/goals/page'),
  ]);

  let root: Root;
  const flush = async () => {
    await act(async () => {
      for (let i = 0; i < 6; i += 1) {
        await new Promise((r) => setImmediate(r));
      }
    });
  };

  await act(async () => {
    root = createRoot(container as unknown as HTMLElement);
    root.render(
      React.createElement(QueryClientProvider, { client }, React.createElement(GoalsPage)),
    );
  });
  for (let i = 0; i < 20; i += 1) {
    await flush();
    if (doc.body.textContent?.includes('Objetivos de ahorro')) break;
    await new Promise((r) => setTimeout(r, 10));
  }

  return {
    window: win,
    document: doc as unknown as Document,
    container: container as unknown as HTMLElement,
    requests,
    flush,
    async unmount() {
      await act(async () => {
        root.unmount();
      });
      endSession(client);
      client.clear();
      await win.happyDOM.close();
    },
  };
}

function findButton(root: ParentNode, text: string): HTMLButtonElement {
  const buttons = [...root.querySelectorAll('button')] as HTMLButtonElement[];
  const found = buttons.find((b) => b.textContent?.trim().includes(text));
  assert.ok(found, `Button containing "${text}" not found`);
  return found;
}

function setInputValue(win: Window, input: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'value')?.set;
  assert.ok(setter, 'HTMLInputElement value setter missing');
  setter.call(input, value);
  input.dispatchEvent(new win.Event('input', { bubbles: true }) as unknown as Event);
  input.dispatchEvent(new win.Event('change', { bubbles: true }) as unknown as Event);
}

function submitForm(win: Window, dialog: Element): void {
  const form = dialog.querySelector('form');
  assert.ok(form, 'Expected form inside dialog');
  form.dispatchEvent(new win.Event('submit', { bubbles: true, cancelable: true }) as unknown as Event);
}

it('slow save on goal A does not close edit modal of goal B or lose typed text', async () => {
  const goalA = makeGoal({ id: 'goal-a', name: 'Viaje A', target_amount: '1000.00' });
  const goalB = makeGoal({ id: 'goal-b', name: 'Coche B', target_amount: '5000.00' });
  let pendingPatchA: RecordedRequest | null = null;

  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([goalA, goalB]));
    } else if (req.method === 'PATCH' && req.path === '/goals/goal-a') {
      pendingPatchA = req;
    }
  });

  try {
    // Open Edit modal for A and submit (stays pending).
    await act(async () => {
      (h.document.querySelector('button[aria-label="Editar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    const dialogA = h.document.querySelector('dialog[open]')!;
    await act(async () => {
      submitForm(h.window, dialogA);
    });
    await h.flush();
    assert.ok(pendingPatchA, 'Expected pending PATCH for goal A');

    // Close A while PATCH is in flight, then open B and type new text.
    await act(async () => {
      findButton(dialogA, 'Cancelar').click();
    });
    await h.flush();
    assert.equal(h.document.querySelector('dialog[open]'), null);

    await act(async () => {
      (h.document.querySelector('button[aria-label="Editar objetivo Coche B"]') as HTMLButtonElement).click();
    });
    await h.flush();

    const dialogB = h.document.querySelector('dialog[open]')!;
    const nameInputB = dialogB.querySelector('input[type="text"]') as HTMLInputElement;
    assert.equal(nameInputB.value, 'Coche B');
    await act(async () => {
      setInputValue(h.window, nameInputB, 'Coche eléctrico nuevo');
    });
    assert.equal(nameInputB.value, 'Coche eléctrico nuevo');

    // Now A's slow PATCH succeeds: B must stay open with its typed text intact.
    await act(async () => {
      pendingPatchA!.resolve(200, goalA);
    });
    await h.flush();

    const openDialog = h.document.querySelector('dialog[open]');
    assert.ok(openDialog, 'Goal B edit modal must remain open after goal A save completes');
    const currentNameInput = openDialog.querySelector('input[type="text"]') as HTMLInputElement;
    assert.equal(currentNameInput.value, 'Coche eléctrico nuevo');
    assert.equal(findButton(openDialog, 'Guardar cambios').disabled, false);
  } finally {
    await h.unmount();
  }
});

it('slow create or delete does not close a freshly reopened modal', async () => {
  const goalA = makeGoal({ id: 'goal-a', name: 'Viaje A' });
  const goalB = makeGoal({ id: 'goal-b', name: 'Coche B' });
  let pendingPost: RecordedRequest | null = null;
  let pendingDeleteA: RecordedRequest | null = null;

  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([goalA, goalB]));
    } else if (req.method === 'POST' && req.path === '/goals/') {
      pendingPost = req;
    } else if (req.method === 'DELETE' && req.path === '/goals/goal-a') {
      pendingDeleteA = req;
    }
  });

  try {
    // New modal: submit, close before response, reopen and type.
    await act(async () => {
      findButton(h.document, 'Nuevo objetivo').click();
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Vacaciones').click();
    });
    await h.flush();
    let dialog = h.document.querySelector('dialog[open]')!;
    const targetInput = dialog.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, targetInput, '1500');
    });
    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();
    assert.ok(pendingPost, 'Expected pending POST');

    await act(async () => {
      (dialog.querySelector('button[aria-label="Cerrar"]') as HTMLButtonElement).click();
    });
    await h.flush();

    await act(async () => {
      findButton(h.document, 'Nuevo objetivo').click();
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Otro...').click();
    });
    await h.flush();
    dialog = h.document.querySelector('dialog[open]')!;
    const nameInput2 = dialog.querySelector('input[type="text"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, nameInput2, 'Borrador segundo objetivo');
    });

    await act(async () => {
      pendingPost!.resolve(201, makeGoal({ id: 'goal-c', name: 'Vacaciones' }));
    });
    await h.flush();

    const stillOpenNew = h.document.querySelector('dialog[open]');
    assert.ok(stillOpenNew, 'Second new-goal modal must stay open after first POST resolves');
    assert.equal(
      (stillOpenNew.querySelector('input[type="text"]') as HTMLInputElement).value,
      'Borrador segundo objetivo',
    );

    // Close new modal, test delete A -> close -> open delete B -> A resolves -> B stays open.
    await act(async () => {
      (stillOpenNew.querySelector('button[aria-label="Cerrar"]') as HTMLButtonElement).click();
    });
    await h.flush();

    await act(async () => {
      (h.document.querySelector('button[aria-label="Eliminar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    const deleteDialogA = h.document.querySelector('dialog[open]')!;
    await act(async () => {
      findButton(deleteDialogA, 'Eliminar').click();
    });
    await h.flush();
    assert.ok(pendingDeleteA, 'Expected pending DELETE for goal A');

    await act(async () => {
      findButton(deleteDialogA, 'Cancelar').click();
    });
    await h.flush();

    await act(async () => {
      (h.document.querySelector('button[aria-label="Eliminar objetivo Coche B"]') as HTMLButtonElement).click();
    });
    await h.flush();
    await act(async () => {
      pendingDeleteA!.resolve(204);
    });
    await h.flush();

    const deleteDialogB = h.document.querySelector('dialog[open]');
    assert.ok(deleteDialogB, 'Delete dialog for goal B must stay open after goal A delete finishes');
    assert.ok(deleteDialogB.textContent?.includes('Coche B'));
  } finally {
    await h.unmount();
  }
});

it('two near-simultaneous submits on NewGoalModal send only one POST', async () => {
  const posts: RecordedRequest[] = [];
  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([]));
    } else if (req.method === 'POST' && req.path === '/goals/') {
      posts.push(req);
    }
  });

  try {
    await act(async () => {
      findButton(h.document, 'Nuevo objetivo').click();
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Vacaciones').click();
    });
    await h.flush();

    const dialog = h.document.querySelector('dialog[open]')!;
    const targetInput = dialog.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, targetInput, '2000');
    });

    // Dispatch two submits synchronously before React re-renders disabled={isLoading}.
    await act(async () => {
      submitForm(h.window, dialog);
      submitForm(h.window, dialog);
    });
    await h.flush();

    assert.equal(posts.length, 1, 'Double submit must only send one POST /goals/');

    // If the first POST fails, a subsequent retry must work.
    await act(async () => {
      posts[0].resolve(500, undefined, 'Internal Server Error');
    });
    await h.flush();

    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();
    assert.equal(posts.length, 2, 'Retry after failed POST must be allowed');
  } finally {
    await h.unmount();
  }
});

it('shows Spanish role="alert" error inside create, edit, and delete modals on failure', async () => {
  const goalA = makeGoal({ id: 'goal-a', name: 'Viaje A', target_amount: '1000.00' });

  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([goalA]));
    } else if (req.method === 'POST' && req.path === '/goals/') {
      req.resolve(500, undefined, 'Internal Server Error');
    } else if (req.method === 'PATCH' && req.path === '/goals/goal-a') {
      req.resolve(500, undefined, '');
    } else if (req.method === 'DELETE' && req.path === '/goals/goal-a') {
      req.resolve(500, undefined, 'Internal Server Error');
    }
  });

  try {
    // 1. Create failure
    await act(async () => {
      findButton(h.document, 'Nuevo objetivo').click();
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Vacaciones').click();
    });
    await h.flush();
    let dialog = h.document.querySelector('dialog[open]')!;
    const nameInput = dialog.querySelector('input[type="text"]') as HTMLInputElement;
    const targetInput = dialog.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, nameInput, 'Japón 2027');
      setInputValue(h.window, targetInput, '3000');
    });
    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();

    dialog = h.document.querySelector('dialog[open]')!;
    assert.ok(dialog, 'Create modal must stay open on error');
    assert.equal((dialog.querySelector('input[type="text"]') as HTMLInputElement).value, 'Japón 2027');
    const createAlert = dialog.querySelector('[role="alert"]');
    assert.ok(createAlert, 'Create modal must render role="alert" on error');
    assert.match(createAlert.textContent ?? '', /No se pudo crear el objetivo/);
    assert.ok(createAlert.className.includes('text-red-600'));

    await act(async () => {
      (dialog.querySelector('button[aria-label="Cerrar"]') as HTMLButtonElement).click();
    });
    await h.flush();

    // 2. Edit failure
    await act(async () => {
      (h.document.querySelector('button[aria-label="Editar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    dialog = h.document.querySelector('dialog[open]')!;
    const editName = dialog.querySelector('input[type="text"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, editName, 'Viaje A editado');
    });
    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();

    dialog = h.document.querySelector('dialog[open]')!;
    assert.ok(dialog, 'Edit modal must stay open on error');
    assert.equal((dialog.querySelector('input[type="text"]') as HTMLInputElement).value, 'Viaje A editado');
    const editAlert = dialog.querySelector('[role="alert"]');
    assert.ok(editAlert, 'Edit modal must render role="alert" on error');
    assert.match(editAlert.textContent ?? '', /No se pudieron guardar los cambios/);
    assert.ok(editAlert.className.includes('text-red-600'));

    await act(async () => {
      findButton(dialog, 'Cancelar').click();
    });
    await h.flush();

    // 3. Delete failure
    await act(async () => {
      (h.document.querySelector('button[aria-label="Eliminar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    dialog = h.document.querySelector('dialog[open]')!;
    await act(async () => {
      findButton(dialog, 'Eliminar').click();
    });
    await h.flush();

    dialog = h.document.querySelector('dialog[open]')!;
    assert.ok(dialog, 'Delete dialog must stay open on error');
    const deleteAlert = dialog.querySelector('[role="alert"]');
    assert.ok(deleteAlert, 'Delete dialog must render role="alert" on error');
    assert.match(deleteAlert.textContent ?? '', /No se pudo eliminar el objetivo/);
    assert.ok(deleteAlert.className.includes('text-red-600'));
  } finally {
    await h.unmount();
  }
});

it('strips the Pydantic "Value error," prefix from 422 validation errors on goals (L1)', async () => {
  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([]));
    } else if (req.method === 'POST' && req.path === '/goals/') {
      req.resolve(422, {
        detail: [
          {
            type: 'value_error',
            loc: ['body', 'target_amount'],
            msg: 'Value error, El importe está fuera del rango admitido.',
          },
        ],
      });
    }
  });

  try {
    await act(async () => {
      findButton(h.document, 'Nuevo objetivo').click();
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Vacaciones').click();
    });
    await h.flush();

    const dialog = h.document.querySelector('dialog[open]')!;
    const targetInput = dialog.querySelector('input[type="number"]') as HTMLInputElement;
    await act(async () => {
      setInputValue(h.window, targetInput, '99999999999');
    });
    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();

    const alert = h.document.querySelector('dialog[open] [role="alert"]');
    assert.ok(alert, 'Create modal must render role="alert" on 422 error');
    assert.equal(alert.textContent, 'El importe está fuera del rango admitido.');
  } finally {
    await h.unmount();
  }
});

it('two near-simultaneous submits on EditGoalModal and DeleteGoalDialog send only one request (L2)', async () => {
  const goalA = makeGoal({ id: 'goal-a', name: 'Viaje A', target_amount: '1000.00' });
  const patches: RecordedRequest[] = [];
  const deletes: RecordedRequest[] = [];

  const h = await mountGoalsPage((req) => {
    if (req.method === 'GET' && req.path.startsWith('/goals/')) {
      req.resolve(200, makeSummary([goalA]));
    } else if (req.method === 'PATCH' && req.path === '/goals/goal-a') {
      patches.push(req);
    } else if (req.method === 'DELETE' && req.path === '/goals/goal-a') {
      deletes.push(req);
    }
  });

  try {
    // 1. Edit double submit
    await act(async () => {
      (h.document.querySelector('button[aria-label="Editar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    let dialog = h.document.querySelector('dialog[open]')!;
    await act(async () => {
      submitForm(h.window, dialog);
      submitForm(h.window, dialog);
    });
    await h.flush();
    assert.equal(patches.length, 1, 'Double submit on EditGoalModal must only send one PATCH');

    // Retry after failed PATCH must work
    await act(async () => {
      patches[0].resolve(500, undefined, 'Internal Server Error');
    });
    await h.flush();
    await act(async () => {
      submitForm(h.window, dialog);
    });
    await h.flush();
    assert.equal(patches.length, 2, 'Retry after failed PATCH must be allowed');

    await act(async () => {
      patches[1].resolve(200, goalA);
    });
    await h.flush();
    assert.equal(Boolean(h.document.querySelector('dialog[open]')), false);

    // 2. Delete double click
    await act(async () => {
      (h.document.querySelector('button[aria-label="Eliminar objetivo Viaje A"]') as HTMLButtonElement).click();
    });
    await h.flush();
    dialog = h.document.querySelector('dialog[open]')!;
    const confirmDelete = findButton(dialog, 'Eliminar');
    await act(async () => {
      confirmDelete.click();
      confirmDelete.click();
    });
    await h.flush();
    assert.equal(deletes.length, 1, 'Double click on DeleteGoalDialog must only send one DELETE');

    // Retry after failed DELETE must work
    await act(async () => {
      deletes[0].resolve(500, undefined, 'Internal Server Error');
    });
    await h.flush();
    await act(async () => {
      findButton(h.document.querySelector('dialog[open]')!, 'Eliminar').click();
    });
    await h.flush();
    assert.equal(deletes.length, 2, 'Retry after failed DELETE must be allowed');

    await act(async () => {
      deletes[1].resolve(204);
    });
    await h.flush();
  } finally {
    await h.unmount();
  }
});
