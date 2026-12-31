import assert from 'node:assert/strict';
import { it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { QueryClientProvider } from '@tanstack/react-query';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { unconfirmedOf } from '@/lib/transaction-filters';
import type { Transaction, TransactionList } from '@/types';
import type { Category, UnconfirmedMerchant } from '@/types/categories';
import { installBrowser } from './browser';

(globalThis as { __WALLO_COMPONENT_STUBS__?: boolean }).__WALLO_COMPONENT_STUBS__ = true;

function setSearch(search: string) {
  (globalThis as { __TEST_SEARCH__?: string }).__TEST_SEARCH__ = search;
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
    suggested_category_id: OCIO.id,
    suggested_category: OCIO,
    suggested_category_name: OCIO.name,
    suggested_category_display_name: OCIO.display_name ?? OCIO.name,
    suggested_category_icon: OCIO.icon,
    suggested_categorization_method: 'merchant_suggested',
    suggested_confidence_score: 0.6,
    transfer: null,
    recurring_charge_id: null,
    recurring_display_name: null,
    recurring_status: null,
    ...overrides,
  };
}

it('renders UnconfirmedMerchants with safe privacy labels, accessible open button and focusable heading', async () => {
  installBrowser();
  setAmountsHidden(true);
  const { UnconfirmedMerchants } = await import('@/components/features/UnconfirmedMerchants');
  const client = createQueryClient();
  const shops: UnconfirmedMerchant[] = [
    {
      transaction_id: 'm-eur',
      name: 'Kiosk Zurbax 123.45 €',
      movements: 2,
      correction_scope: 'merchant_default',
      suggested_category: OCIO,
    },
    {
      transaction_id: 'm-dkk',
      name: 'Kiosk Zurbax 123.45 Dkk',
      movements: 1,
      correction_scope: 'single_default',
      date: '2026-11-22',
      amount: '-123.45',
      currency: 'DKK',
      suggested_category: null,
    },
  ];
  client.setQueryData(queries.unconfirmedMerchants().queryKey, shops);

  const html = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(UnconfirmedMerchants, {
        visible: true,
        onOpen: () => undefined,
        onChoose: () => undefined,
        onDone: () => undefined,
        onFailed: () => undefined,
      }),
    ),
  );

  assert.ok(!html.includes('123.45'), 'hidden mode must never leak amounts in shop names or attributes');
  assert.ok(html.includes('Kiosk Zurbax •••• €'));
  assert.ok(html.includes('Comercio sin confirmar'));
  assert.ok(html.includes('id="unconfirmed-title" tabindex="-1"'));
  assert.ok(html.includes('data-unconfirmed-shop="m-eur"'));
  assert.ok(html.includes('aria-label="Ver movimientos sin categoría de Kiosk Zurbax •••• € (2)"'));
  assert.ok(html.includes('aria-label="Ver movimientos sin categoría de Comercio sin confirmar (1)"'));
  client.clear();
});

it('renders CategoryDialog with movement date/amount and masks shop title in privacy mode', async () => {
  installBrowser();
  setAmountsHidden(true);
  const { CategoryDialog } = await import('@/components/features/categories/CategoryDialog');
  const client = createQueryClient();

  const htmlMovement = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(CategoryDialog, {
        target: {
          transactionId: 'm2',
          title: 'Glovo',
          isIncome: false,
          scope: 'single_default',
          categoryId: null,
          suggestedId: OCIO.id,
          movement: { date: '2026-11-19', amount: '-61.34', currency: 'EUR' },
        },
        categories: [OCIO],
        onClose: () => undefined,
        onSaved: () => undefined,
      }),
    ),
  );
  assert.ok(htmlMovement.includes('19 de noviembre de 2026'));
  assert.ok(!htmlMovement.includes('61,34'), 'movement amount must be masked in privacy mode');
  assert.ok(htmlMovement.includes('Solo este movimiento'));

  const htmlShop = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(CategoryDialog, {
        target: {
          transactionId: 'm-dkk',
          title: 'Kiosk Zurbax 123.45 Dkk',
          isIncome: false,
          scope: 'merchant_default',
          categoryId: null,
          suggestedId: null,
          isShop: true,
        },
        categories: [OCIO],
        onClose: () => undefined,
        onSaved: () => undefined,
      }),
    ),
  );
  assert.ok(!htmlShop.includes('123.45'));
  assert.ok(htmlShop.includes('Comercio sin confirmar'));
  client.clear();
});

it('renders TransactionsPage with category choice inside expanded detail (not shop bar), hidden on transfers, and focusable shop heading', async () => {
  installBrowser();
  setAmountsHidden(true);
  const { default: TransactionsPage } = await import('@/app/(dashboard)/transactions/page');
  const client = createQueryClient();
  client.setQueryData(queries.categories().queryKey, [OCIO]);
  client.setQueryData(queries.accounts().queryKey, []);

  const m1 = makeTxn({ id: 'm1', date: '2026-11-22', amount: '-12.40', currency: 'DKK' });
  const m2 = makeTxn({ id: 'm2', date: '2026-11-19', amount: '-61.34', currency: 'EUR' });
  const transferTxn = makeTxn({
    id: 'm3',
    date: '2026-11-18',
    amount: '-50.00',
    currency: 'EUR',
    transfer: {
      id: 't1',
      status: 'active',
      reason: 'manual',
      product: null,
      outflow: null,
      inflow: null,
    },
  });

  const shopFilters = { ...unconfirmedOf('m1'), page: 1, pageSize: 20 };
  const list: TransactionList = {
    transactions: [m1, m2],
    total: 2,
    page: 1,
    page_size: 20,
    total_pages: 1,
  };
  client.setQueryData(queries.transactions(shopFilters).queryKey, list);
  setSearch('category_id=uncategorized&merchant_of=m1');

  const html = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(TransactionsPage),
    ),
  );

  // Shop bar has focusable heading and "Volver a todos", but NO "Elegir categoría" button.
  const barStart = html.indexOf('aria-labelledby="opened-shop-title"');
  const tableStart = html.indexOf('<table');
  assert.ok(barStart > 0 && tableStart > barStart);
  const shopBarHtml = html.slice(barStart, tableStart);
  assert.ok(shopBarHtml.includes('id="opened-shop-title" tabindex="-1"'));
  assert.ok(shopBarHtml.includes('Volver a todos'));
  assert.ok(!shopBarHtml.includes('Elegir categoría'), 'Elegir categoría must not live in the shop bar');

  // Expanded movement detail inside the table DOES have "Elegir categoría".
  const tableHtml = html.slice(tableStart);
  assert.ok(tableHtml.includes('>Elegir categoría</button>'));

  // Expanded transfer detail must NOT render "Elegir categoría" or "Cambiar categoría".
  const transferFilters = { ...unconfirmedOf('m3'), page: 1, pageSize: 20 };
  client.setQueryData(queries.transactions(transferFilters).queryKey, {
    transactions: [transferTxn],
    total: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
  });
  setSearch('category_id=uncategorized&merchant_of=m3');
  const transferHtml = renderToStaticMarkup(
    React.createElement(
      QueryClientProvider,
      { client },
      React.createElement(TransactionsPage),
    ),
  );
  const transferTable = transferHtml.slice(transferHtml.indexOf('<table'));
  assert.ok(!transferTable.includes('Elegir categoría'));
  assert.ok(!transferTable.includes('Cambiar categoría'));
  client.clear();
});
