import assert from 'node:assert/strict';
import { it } from 'node:test';
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { Window } from 'happy-dom';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import { createQueryClient } from '@/lib/query-client';
import { endSession, startSession } from '@/lib/session';
import { clearTransactionViewHistory } from '@/lib/transactions-view';
import type { ConnectedAccount, Transaction, TransactionList } from '@/types';
import type { Category, UnconfirmedMerchant } from '@/types/categories';

(globalThis as { __WALLO_COMPONENT_STUBS__?: boolean }).__WALLO_COMPONENT_STUBS__ = true;
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface RecordedRequest {
  method: string;
  path: string;
  body: unknown;
  resolve: (status: number, body: unknown) => void;
}

interface TestHarness {
  window: Window;
  document: Document;
  container: HTMLElement;
  client: ReturnType<typeof createQueryClient>;
  requests: RecordedRequest[];
  back: () => Promise<void>;
  forward: () => Promise<void>;
  unmount: () => Promise<void>;
  flush: () => Promise<void>;
}

const OCIO: Category = {
  id: 'cat-ocio',
  name: 'Ocio',
  display_name: 'Ocio y deporte',
  icon: 'gamepad-2',
  color: '#EC4899',
  type: 'expense',
  is_custom: false,
  selectable: true,
};

const RESTAURANTES: Category = {
  id: 'cat-rest',
  name: 'Restaurantes',
  display_name: 'Bares y restaurantes',
  icon: 'utensils',
  color: '#F97316',
  type: 'expense',
  is_custom: false,
  selectable: true,
};

const ACCOUNTS: ConnectedAccount[] = [
  {
    id: 'acc-eur',
    bank_name: 'Banco Inventado',
    iban: 'ES0000000000000000001234',
    name: 'ANA',
    account_type: 'CACC',
    currency: 'EUR',
    balance_amount: '1000.00',
    balance_type: 'CLBD',
    last_synced_at: '2026-12-30T10:00:00Z',
    converted_balance: '1000.00',
  },
  {
    id: 'acc-dkk',
    bank_name: 'Banco Danés',
    iban: 'DK0000000000000000005678',
    name: 'ANA',
    account_type: 'CACC',
    currency: 'DKK',
    balance_amount: '2000.00',
    balance_type: 'CLBD',
    last_synced_at: '2026-12-30T10:00:00Z',
    converted_balance: '268.00',
  },
];

function makeTxn(overrides: Partial<Transaction>): Transaction {
  return {
    id: 'm1',
    account_id: 'acc-eur',
    entry_reference: 'ref-1',
    amount: '-12.40',
    amount_eur: '-12.40',
    currency: 'EUR',
    date: '2026-11-22',
    value_date: null,
    description: 'Glovo',
    debtor_name: null,
    creditor_name: 'Glovo',
    credit_debit_indicator: 'DBIT',
    bank_transaction_code: 'CARD_PAYMENT',
    merchant_category_code: null,
    status: 'BOOK',
    account_iban: 'ES0000000000000000001234',
    has_merchant: true,
    correction_scope: 'single_default',
    category_id: null,
    category: null,
    category_name: null,
    category_display_name: null,
    category_icon: null,
    categorization_method: null,
    confidence_score: 0,
    is_manually_corrected: false,
    suggested_category_id: RESTAURANTES.id,
    suggested_category: RESTAURANTES,
    suggested_category_name: RESTAURANTES.name,
    suggested_category_display_name: RESTAURANTES.display_name ?? RESTAURANTES.name,
    suggested_category_icon: RESTAURANTES.icon,
    suggested_categorization_method: 'merchant_suggested',
    suggested_confidence_score: 0.6,
    transfer: null,
    is_cancelled: false,
    refund: null,
    recurring_charge_id: null,
    recurring_display_name: null,
    recurring_status: null,
    ...overrides,
  };
}

function emptyList(): TransactionList {
  return { transactions: [], total: 0, page: 1, page_size: 20, total_pages: 1 };
}

/**
 * Mounts the real TransactionsPage inside happy-dom with reactive history navigation
 * and controllable network answers so tests actually click buttons and verify DOM/API behavior.
 */
async function mountTransactionsPage({
  initialUrl = '/transactions',
  hidden = false,
  responder,
}: {
  initialUrl?: string;
  hidden?: boolean;
  responder: (req: RecordedRequest) => boolean | void;
}): Promise<TestHarness> {
  clearTransactionViewHistory();
  delete (globalThis as { __TEST_SEARCH__?: string }).__TEST_SEARCH__;

  const win = new Window({ url: `http://wallo.test${initialUrl}` });
  const doc = win.document;

  // Track a deterministic browser history stack so pushState/replaceState/back/forward work synchronously.
  const stack: Array<{ state: unknown; url: string }> = [{ state: null, url: initialUrl }];
  let idx = 0;

  const syncLocation = (url: string) => {
    win.happyDOM.setURL(`http://wallo.test${url}`);
  };
  const notifyNav = () => {
    win.dispatchEvent(new win.Event('__wallo_test_nav__'));
  };

  Object.defineProperty(win, 'history', {
    configurable: true,
    value: {
      get state() {
        return stack[idx].state;
      },
      pushState(state: unknown, _unused: string, url?: string | URL | null) {
        const nextUrl = url ? String(url) : stack[idx].url;
        stack.splice(idx + 1);
        stack.push({ state, url: nextUrl });
        idx = stack.length - 1;
        syncLocation(nextUrl);
        notifyNav();
      },
      replaceState(state: unknown, _unused: string, url?: string | URL | null) {
        const nextUrl = url ? String(url) : stack[idx].url;
        stack[idx] = { state, url: nextUrl };
        syncLocation(nextUrl);
        notifyNav();
      },
      back() {
        if (idx > 0) {
          idx -= 1;
          syncLocation(stack[idx].url);
          win.dispatchEvent(new win.Event('popstate'));
        }
      },
      forward() {
        if (idx < stack.length - 1) {
          idx += 1;
          syncLocation(stack[idx].url);
          win.dispatchEvent(new win.Event('popstate'));
        }
      },
    },
  });

  // Polyfill scroll helpers and HTMLDialogElement.showModal/close if missing.
  win.scrollTo = ((arg: unknown) => {
    if (typeof arg === 'object' && arg !== null && 'top' in arg) {
      Object.defineProperty(win, 'scrollY', { value: (arg as { top: number }).top, configurable: true });
    }
  }) as typeof win.scrollTo;
  if (!win.HTMLElement.prototype.scrollIntoView) {
    win.HTMLElement.prototype.scrollIntoView = () => undefined;
  }
  const dialogProto = win.HTMLDialogElement.prototype as unknown as {
    open: boolean;
    showModal?: () => void;
    close?: () => void;
  };
  dialogProto.showModal = function showModal(this: HTMLElement & { open: boolean }) {
    this.setAttribute('open', '');
  };
  dialogProto.close = function close(this: HTMLElement & { open: boolean }) {
    this.removeAttribute('open');
    this.dispatchEvent(new win.Event('close') as unknown as Event);
  };

  // Expose DOM globals for React 19 + TanStack Query + lib/hidden-amounts.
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
        resolve: (status, body) =>
          resolve(
            status === 204
              ? new Response(null, { status })
              : Response.json(body, { status }),
          ),
      };
      requests.push(req);
      responder(req);
    })) as typeof fetch;

  setAmountsHidden(hidden);
  const client = createQueryClient();
  startSession(client, 'token-ana');

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const { createRoot } = await import('react-dom/client');
  const { default: TransactionsPage } = await import('@/app/(dashboard)/transactions/page');

  let root: Root;
  const flush = async () => {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 15));
    });
  };

  await act(async () => {
    root = createRoot(container as unknown as HTMLElement);
    root.render(
      React.createElement(
        QueryClientProvider,
        { client },
        React.createElement(TransactionsPage),
      ),
    );
  });
  await flush();

  return {
    window: win,
    document: doc as unknown as Document,
    container: container as unknown as HTMLElement,
    client,
    requests,
    flush,
    async back() {
      await act(async () => {
        win.history.back();
      });
      await flush();
    },
    async forward() {
      await act(async () => {
        win.history.forward();
      });
      await flush();
    },
    async unmount() {
      await act(async () => {
        root.unmount();
      });
      client.clear();
      await win.happyDOM.close();
    },
  };
}

function findButton(root: ParentNode, text: string): HTMLButtonElement {
  const btn = [...root.querySelectorAll('button')].find((el) =>
    el.textContent?.includes(text),
  ) as HTMLButtonElement | undefined;
  assert.ok(btn, `Button containing "${text}" not found`);
  return btn;
}

it('opens a shop, focuses its heading, expands the second purchase, shows its date/amount in the dialog, and PATCHes the second id (P1 #1, #5, #6)', async () => {
  const m1 = makeTxn({ id: 'm1', date: '2026-11-22', amount: '-12.40', currency: 'DKK', amount_eur: '-1.66' });
  const m2 = makeTxn({ id: 'm2', date: '2026-11-19', amount: '-61.34', currency: 'EUR', amount_eur: '-61.34' });
  const shops: UnconfirmedMerchant[] = [
    {
      transaction_id: 'm1',
      name: 'Glovo',
      movements: 2,
      correction_scope: 'single_default',
      date: '2026-11-22',
      amount: '-12.40',
      currency: 'DKK',
      suggested_category: RESTAURANTES,
    },
  ];

  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO, RESTAURANTES]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, shops);
      if (req.path.startsWith('/transactions/?') && req.path.includes('merchant_of=m1')) {
        return void req.resolve(200, { transactions: [m1, m2], total: 2, page: 1, page_size: 20, total_pages: 1 });
      }
      if (req.path.startsWith('/transactions/')) {
        if (req.method === 'PATCH') return void req.resolve(200, { ...m2, category_id: OCIO.id, category: OCIO });
        return void req.resolve(200, { transactions: [m1, m2], total: 2, page: 1, page_size: 20, total_pages: 1 });
      }
    },
  });

  // Click Glovo in "Por confirmar".
  const shopBtn = h.document.querySelector('[data-unconfirmed-shop="m1"]') as HTMLButtonElement | null;
  assert.ok(shopBtn, 'Glovo shop button should render');
  await act(async () => {
    shopBtn.click();
  });
  await h.flush();

  // P1 #6: Focus lands on the shop heading (#opened-shop-title), not body.
  assert.equal(h.document.activeElement?.id, 'opened-shop-title');

  // Shop bar must NOT contain "Elegir categoría".
  const bar = h.document.querySelector('[aria-labelledby="opened-shop-title"]');
  assert.ok(bar && !bar.textContent?.includes('Elegir categoría'));

  // Expand the SECOND purchase (m2: row index 2 because index 0 is m1, index 1 is m1 detail).
  const rows = h.document.querySelectorAll('tbody tr');
  assert.equal(rows.length, 3);
  await act(async () => {
    (rows[2] as HTMLElement).click();
  });
  await h.flush();

  // Click "Elegir categoría" inside m2's expanded detail.
  const detailCell = h.document.querySelector('tbody tr td[colspan]');
  assert.ok(detailCell, 'Expanded detail cell for m2 should exist');
  const chooseBtn = findButton(detailCell as unknown as ParentNode, 'Elegir categoría');
  await act(async () => {
    chooseBtn.click();
  });
  await h.flush();

  // P1 #5: Dialog displays m2's date and amount (19 de noviembre de 2026 · -61,34 €).
  const dialog = h.document.querySelector('dialog[open]');
  assert.ok(dialog, 'CategoryDialog should open');
  assert.ok(dialog.textContent?.includes('19 de noviembre de 2026'), `Missing date in dialog: ${dialog.textContent}`);
  assert.ok(dialog.textContent?.includes('61,34'), `Missing amount in dialog: ${dialog.textContent}`);

  // Choose Ocio (radio label in CategoryPicker) and click Guardar ("Solo este movimiento" is already selected).
  const ocioLabel = [...dialog.querySelectorAll('label')].find((el) =>
    el.textContent?.includes('Ocio'),
  ) as HTMLLabelElement | undefined;
  assert.ok(ocioLabel, 'Ocio option label should render in CategoryDialog');
  await act(async () => {
    ocioLabel.click();
  });
  await h.flush();
  await act(async () => {
    findButton(dialog as unknown as ParentNode, 'Guardar').click();
  });
  await h.flush();

  // P1 #1: PATCH must target m2, NOT m1!
  const patch = h.requests.find((r) => r.method === 'PATCH');
  assert.ok(patch, 'Expected a PATCH request on save');
  assert.equal(patch.path, '/transactions/m2');
  assert.deepEqual(patch.body, { category_id: OCIO.id });

  await h.unmount();
});

it('masks shop names in the shop bar and block in privacy mode, including title-cased Dkk fallback (P1 #2)', async () => {
  const mEur = makeTxn({ id: 'm-eur', description: 'Kiosk Zurbax 123.45 €', creditor_name: 'Kiosk Zurbax 123.45 €' });
  const mDkk = makeTxn({ id: 'm-dkk', description: 'Kiosk Zurbax 123.45 Dkk', creditor_name: 'Kiosk Zurbax 123.45 Dkk', currency: 'DKK' });
  const shops: UnconfirmedMerchant[] = [
    { transaction_id: 'm-eur', name: 'Kiosk Zurbax 123.45 €', movements: 1, correction_scope: 'merchant_default', suggested_category: null },
    { transaction_id: 'm-dkk', name: 'Kiosk Zurbax 123.45 Dkk', movements: 1, correction_scope: 'merchant_default', suggested_category: null },
  ];

  const h = await mountTransactionsPage({
    hidden: true,
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, shops);
      if (req.path.startsWith('/transactions/?')) {
        const txn = req.path.includes('merchant_of=m-dkk') ? mDkk : mEur;
        return void req.resolve(200, { transactions: [txn], total: 1, page: 1, page_size: 20, total_pages: 1 });
      }
    },
  });

  // Neither text, title nor aria-label may contain 123.45 in the block.
  assert.ok(!h.document.body.innerHTML.includes('123.45'), '123.45 leaked in UnconfirmedMerchants');

  // Open the EUR shop -> bar shows masked "Kiosk Zurbax •••• €", never "123.45".
  await act(async () => {
    (h.document.querySelector('[data-unconfirmed-shop="m-eur"]') as HTMLButtonElement).click();
  });
  await h.flush();
  const barTitleEur = h.document.querySelector('#opened-shop-title')?.textContent ?? '';
  assert.ok(!barTitleEur.includes('123.45'), `123.45 leaked in shop bar: ${barTitleEur}`);
  assert.ok(barTitleEur.includes('Kiosk Zurbax •••• €'), `Unexpected EUR bar title: ${barTitleEur}`);

  // Return and open the Dkk shop -> bar falls back to generic "este comercio", never "123.45".
  await act(async () => {
    findButton(h.document as unknown as ParentNode, 'Volver a todos').click();
  });
  await h.flush();
  await act(async () => {
    (h.document.querySelector('[data-unconfirmed-shop="m-dkk"]') as HTMLButtonElement).click();
  });
  await h.flush();
  const barTitleDkk = h.document.querySelector('#opened-shop-title')?.textContent ?? '';
  assert.ok(!barTitleDkk.includes('123.45'), `123.45 leaked in Dkk shop bar: ${barTitleDkk}`);
  assert.ok(barTitleDkk.includes('este comercio'), `Expected generic fallback in bar: ${barTitleDkk}`);

  await h.unmount();
});

it('disables category triggers and guards handleEditTransaction while placeholder data is shown, and "Volver a todos" drops account_id (P1 #3, #4, #7)', async () => {
  const m1 = makeTxn({ id: 'm1', account_id: 'acc-eur', description: 'Kiosk Zurbax' });
  const shops: UnconfirmedMerchant[] = [
    { transaction_id: 'm1', name: 'Kiosk Zurbax', movements: 1, correction_scope: 'merchant_default', suggested_category: OCIO },
  ];
  let pendingAccountReq: RecordedRequest | null = null;

  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, shops);
      if (req.path.startsWith('/transactions/?') && req.path.includes('account_id=acc-dkk')) {
        // Hold this answer so isPlaceholderData stays true!
        pendingAccountReq = req;
        return;
      }
      if (req.path.startsWith('/transactions/?')) {
        return void req.resolve(200, { transactions: [m1], total: 1, page: 1, page_size: 20, total_pages: 1 });
      }
    },
  });

  // Open Kiosk Zurbax, then switch to "Banco Danés" (response stays pending -> isPlaceholderData = true).
  await act(async () => {
    (h.document.querySelector('[data-unconfirmed-shop="m1"]') as HTMLButtonElement).click();
  });
  await h.flush();

  await act(async () => {
    findButton(h.document as unknown as ParentNode, 'Banco Danés').click();
  });
  await h.flush();
  assert.ok(pendingAccountReq, 'Expected pending request for acc-dkk');
  assert.ok(h.window.location.search.includes('account_id=acc-dkk'));

  // P1 #4: Buttons in the row and expanded detail must be disabled while placeholder data is shown.
  const detailCell = h.document.querySelector('tbody tr td[colspan]')!;
  const chooseBtn = findButton(detailCell as unknown as ParentNode, 'Elegir categoría');
  const editBtn = findButton(h.document.querySelector('tbody tr') as unknown as ParentNode, 'Editar');
  assert.equal(chooseBtn.disabled, true, 'Detail Elegir categoría must be disabled during placeholder data');
  assert.equal(editBtn.disabled, true, 'Row Editar button must be disabled during placeholder data');

  // P1 #3: Invoking the click handler directly while placeholder data is shown must still be blocked by handleEditTransaction.
  const reactPropsKey = Object.keys(chooseBtn).find((key) => key.startsWith('__reactProps$'));
  assert.ok(reactPropsKey, 'Expected React props on Elegir categoría button');
  const chooseProps = (
    chooseBtn as unknown as Record<string, { onClick?: () => void }>
  )[reactPropsKey];
  assert.equal(typeof chooseProps.onClick, 'function');
  await act(async () => {
    chooseProps.onClick!();
  });
  await h.flush();
  assert.equal(
    Boolean(h.document.querySelector('dialog[open]')),
    false,
    'handleEditTransaction must guard against placeholder data',
  );

  // Resolve the pending request so the view settles, then click "Volver a todos".
  await act(async () => {
    pendingAccountReq!.resolve(200, emptyList());
  });
  await h.flush();

  // P1 #7: "Volver a todos" must clear account_id and make "Por confirmar" visible again.
  await act(async () => {
    findButton(h.document as unknown as ParentNode, 'Volver a todos').click();
  });
  await h.flush();
  assert.equal(h.window.location.pathname + h.window.location.search, '/transactions');
  assert.ok(h.document.querySelector('#unconfirmed-title'), '"Por confirmar" must be visible after Volver a todos');
  assert.equal(h.document.activeElement?.getAttribute('data-unconfirmed-shop'), 'm1');

  await h.unmount();
});

it('forgets Ana’s search and shop name after logout/login so Bea pressing Back never sees or sends them (N1 mounted)', async () => {
  const mTiendex = makeTxn({ id: 'm-tiendex', description: 'Tiendex', creditor_name: 'Tiendex' });
  const shops: UnconfirmedMerchant[] = [
    { transaction_id: 'm-tiendex', name: 'Tiendex', movements: 1, correction_scope: 'merchant_default', suggested_category: null },
  ];

  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, shops);
      if (req.path.startsWith('/transactions/')) {
        return void req.resolve(200, { transactions: [mTiendex], total: 1, page: 1, page_size: 20, total_pages: 1 });
      }
    },
  });

  // Ana opens Tiendex and runs a private search.
  await act(async () => {
    (h.document.querySelector('[data-unconfirmed-shop="m-tiendex"]') as HTMLButtonElement).click();
  });
  await h.flush();
  assert.ok(h.document.querySelector('#opened-shop-title')?.textContent?.includes('Tiendex'));

  const input = h.document.querySelector('input[placeholder*="Comercio"]') as HTMLInputElement;
  await act(async () => {
    input.focus();
    const proto = Object.getPrototypeOf(input);
    Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(input, 'clinica privada');
    input.dispatchEvent(
      new h.window.InputEvent('input', { bubbles: true, data: 'clinica privada' }) as unknown as Event,
    );
  });
  await h.flush();
  await act(async () => {
    (h.document.querySelector('form') as HTMLFormElement).requestSubmit();
  });
  await h.flush();
  assert.ok(
    h.requests.some((r) => r.method === 'POST' && (r.body as { search?: string })?.search === 'clinica privada'),
    `Expected POST with search, input.value=${JSON.stringify(input.value)}, reqs=${JSON.stringify(h.requests.map((r) => ({ m: r.method, p: r.path, b: r.body })))}`,
  );

  // Ana navigates away and signs out; Bea signs in on the same tab.
  await act(async () => {
    findButton(h.document as unknown as ParentNode, 'Volver a todos').click();
  });
  await h.flush();
  endSession(h.client);
  startSession(h.client, 'token-bea');
  h.requests.length = 0;

  // Bea presses Back onto Ana's Tiendex history entry.
  await h.back();
  const beaInput = h.document.querySelector('input[placeholder*="Comercio"]') as HTMLInputElement;
  assert.equal(beaInput.value, '', 'Bea must never see Ana’s search query');
  assert.ok(
    !h.requests.some((r) => r.method === 'POST' && JSON.stringify(r.body).includes('clinica privada')),
    'Bea’s session must never send Ana’s private search',
  );
  const beaBar = h.document.querySelector('#opened-shop-title')?.textContent ?? '';
  assert.ok(!beaBar.includes('Tiendex'), `Bea must not see Ana’s shop name: ${beaBar}`);
  assert.ok(beaBar.includes('este comercio'));

  await h.unmount();
});

it('omits Elegir categoría inside the expanded detail of an active transfer', async () => {
  const transferTxn = makeTxn({
    id: 'm-tr',
    description: 'Traspaso interno',
    transfer: {
      id: 't1',
      status: 'active',
      reason: 'manual',
      product: null,
      outflow: null,
      inflow: null,
    },
  });

  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, []);
      if (req.path.startsWith('/transactions/?')) {
        return void req.resolve(200, { transactions: [transferTxn], total: 1, page: 1, page_size: 20, total_pages: 1 });
      }
    },
  });

  await act(async () => {
    (h.document.querySelector('tbody tr') as HTMLElement).click();
  });
  await h.flush();
  const detail = h.document.querySelector('tbody tr td[colspan]')?.textContent ?? '';
  assert.ok(detail.includes('Traspaso'), 'Transfer detail should expand');
  assert.ok(!detail.includes('Elegir categoría'));
  assert.ok(!detail.includes('Cambiar categoría'));

  await h.unmount();
});

it('keeps cancelled and returned movements read-only and stops refund edits while updating', async () => {
  const refund = {
    kind: 'refund' as const,
    refund_id: 'm3',
    can_reject: true,
    category: OCIO,
    is_unassigned: false,
    other: null,
  };
  const transactions = [
    makeTxn({ id: 'm1', status: 'CNCL', is_cancelled: true }),
    makeTxn({ id: 'm2', refund: { ...refund, kind: 'returned', refund_id: 'm4', category: null } }),
    makeTxn({ id: 'm3', amount: '12.40', amount_eur: '12.40', credit_debit_indicator: 'CRDT', refund }),
  ];
  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, []);
      if (req.path.startsWith('/transactions/?') && !req.path.includes('account_id=acc-dkk')) {
        req.resolve(200, { ...emptyList(), transactions, total: transactions.length });
      }
    },
  });

  try {
    const rows = h.document.querySelectorAll('tbody tr');
    for (const [index, label] of ['Cancelado', 'Devuelto'].entries()) {
      const row = rows[index];
      assert.ok(!row.textContent?.includes('Editar'));
      const mark = [...row.querySelectorAll('span')].find((span) => span.textContent === label);
      assert.ok(mark);
      await act(async () => mark.click());
      await h.flush();
      const detail = h.document.querySelector('tbody tr td[colspan]');
      const text = detail?.textContent ?? '';
      assert.ok(text.includes(label));
      assert.doesNotMatch(text, /Elegir categoría|Cambiar categoría/);
      if (label === 'Cancelado') {
        const mobileAmount = detail?.querySelector('.md\\:hidden.tabular-nums');
        assert.ok(mobileAmount?.className.includes('text-[#5d605f]'));
        assert.ok(mobileAmount?.className.includes('line-through'));
        assert.ok(!mobileAmount?.className.includes('text-red-500'));
      }
    }

    assert.ok(findButton(rows[2], 'Devolución'));
    await act(async () => (rows[2] as HTMLElement).click());
    await h.flush();
    const refundDetail = h.document.querySelector('tbody tr td[colspan]')!;
    const changeBtn = findButton(refundDetail as unknown as ParentNode, 'Cambiar categoría');
    assert.ok(changeBtn.className.includes('bg-[#f3f4f3]'));
    assert.ok(!changeBtn.className.includes('bg-[#0060ad]'));
    assert.ok(!refundDetail.textContent?.includes('Elegir categoría'));

    await act(async () => findButton(h.document, 'Banco Danés').click());
    await h.flush();
    assert.ok(rows[2].textContent?.includes('Devolución'));
    assert.equal(rows[2].querySelector('button[title^="Devolución"]'), null);
  } finally {
    await h.unmount();
  }
});

it('labels a matched bonus as Bonificación in the mark, detail and reject button', async () => {
  const bonus = {
    kind: 'refund' as const,
    refund_id: 'm-bonus',
    can_reject: true,
    category: OCIO,
    is_unassigned: false,
    is_bonus: true,
    other: { transaction_id: 'm-renting', amount: '-250.00', currency: 'EUR', date: '2026-11-20' },
  };
  const transactions = [
    makeTxn({ id: 'm-renting', description: 'Cuota renting', amount: '-250.00', amount_eur: '-250.00', category_id: OCIO.id, category: OCIO }),
    makeTxn({
      id: 'm-bonus',
      description: 'Bonificación renting',
      amount: '250.00',
      amount_eur: '250.00',
      credit_debit_indicator: 'CRDT',
      refund: bonus,
    }),
  ];
  const h = await mountTransactionsPage({
    responder(req) {
      if (req.path === '/categories/') return void req.resolve(200, [OCIO]);
      if (req.path === '/banking/accounts') return void req.resolve(200, ACCOUNTS);
      if (req.path === '/categories/unconfirmed') return void req.resolve(200, []);
      if (req.path.startsWith('/transactions/?')) {
        req.resolve(200, { ...emptyList(), transactions, total: transactions.length });
      }
    },
  });

  try {
    const rows = h.document.querySelectorAll('tbody tr');
    assert.ok(!rows[0].textContent?.includes('Devuelto'));
    assert.ok(findButton(rows[1], 'Bonificación: Ocio y deporte'));
    assert.ok(!rows[1].textContent?.includes('Devolución'));

    await act(async () => (rows[1] as HTMLElement).click());
    await h.flush();
    const detail = h.document.querySelector('tbody tr td[colspan]')!;
    assert.ok(detail.querySelector('section[aria-label="Bonificación"]'));
    assert.ok(detail.textContent?.includes('cobro al que bonifica'));
    assert.ok(findButton(detail as unknown as ParentNode, 'No es una bonificación'));
    assert.ok(!detail.textContent?.includes('Devolución'));
    assert.ok(!detail.textContent?.includes('devolución'));
  } finally {
    await h.unmount();
  }
});
