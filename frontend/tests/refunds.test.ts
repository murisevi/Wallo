import assert from 'node:assert/strict';
import { it } from 'node:test';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import {
  activeRefund,
  barPercentage,
  drawable,
  isMoreGivenBack,
  refundLabel,
  refundReason,
  refundsNotDrawn,
  usesCategory,
} from '@/lib/refunds';
import type { Category, Refund, Transaction } from '@/types';
import type { CategorySpending } from '@/types/reports';

function category(name: string, amount: string): CategorySpending {
  return { category_id: name, name, display_name: name, amount, percentage: 0, color: '#000' };
}

const categories = [
  category('Comida', '80.00'),
  category('Casa', '0.00'),
  category('Ropa', '-50.10'),
  category('Ocio', '-4.90'),
];

it('only draws the categories where something was spent', () => {
  assert.deepEqual(drawable(categories).map(({ name }) => name), ['Comida']);
});

it('tells how much was given back and is not in the charts', () => {
  const spending = { total_spending: '13.00', categories, unassigned_refunds: '12.00' };
  assert.equal(refundsNotDrawn(spending), 67);
  assert.equal(
    refundsNotDrawn({ ...spending, categories: categories.slice(0, 2), unassigned_refunds: '0' }),
    0,
  );
});

it('keeps the bars of the budgets between nothing and full', () => {
  assert.deepEqual([-50, -0.4, 0, 42.5, 100, 180].map(barPercentage), [0, 0, 0, 42.5, 100, 100]);
});

it('does not tell about the cents of an exchange rate', () => {
  assert.deepEqual(['30.00', '0', '-0.99', '-1.00', '-50.00'].map(isMoreGivenBack), [
    false,
    false,
    false,
    true,
    true,
  ]);
});

const clothes = { id: 'c', name: 'Ropa', display_name: 'Ropa y calzado' } as Category;

function refund(values: Partial<Refund> = {}): Refund {
  return {
    kind: 'refund',
    refund_id: 'r',
    can_reject: true,
    category: clothes,
    is_unassigned: false,
    other: null,
    ...values,
  };
}

const movement = (values: Partial<Transaction>) =>
  ({ id: 'r', amount: '80.00', is_cancelled: false, refund: null, ...values }) as Transaction;

it('shows as any other movement what the user said that is not a refund', () => {
  assert.equal(activeRefund(movement({ refund: refund() }))?.kind, 'refund');
  assert.equal(activeRefund(movement({ refund: refund({ kind: 'rejected' }) })), null);
  assert.equal(activeRefund(movement({})), null);
  assert.equal(activeRefund(movement({ refund: refund(), is_cancelled: true })), null);
});

it('does not ask for the category of what counts nowhere', () => {
  assert.equal(usesCategory(movement({ refund: refund({ kind: 'returned' }) })), false);
  assert.equal(usesCategory(movement({ is_cancelled: true })), false);
  assert.equal(usesCategory(movement({ refund: refund() })), true);
  assert.equal(usesCategory(movement({ refund: refund({ kind: 'rejected' }) })), true);
  assert.equal(usesCategory(movement({})), true);
});

it('says of which category it is', () => {
  assert.equal(refundLabel(refund()), 'Devolución: Ropa y calzado');
  assert.equal(refundLabel(refund({ is_bonus: true })), 'Bonificación: Ropa y calzado');
  assert.equal(
    refundLabel(refund({ is_bonus: true, category: null })),
    'Bonificación: Sin categoría',
  );
  // A charge without a category is known; an unassigned one is not.
  assert.equal(refundLabel(refund({ category: null })), 'Devolución: Sin categoría');
  assert.equal(
    refundLabel(refund({ category: null, is_unassigned: true })),
    'Devolución sin asignar',
  );
  assert.equal(
    refundLabel(refund({ category: null, is_unassigned: true, is_bonus: true })),
    'Bonificación sin asignar',
  );
  assert.equal(refundLabel(refund({ kind: 'returned', category: null })), 'Devuelto');
});

it('explains what it counts as', () => {
  assert.match(refundReason(refund({ kind: 'returned' }), true), /ninguno de los dos cuenta/);
  assert.match(refundReason(refund({ kind: 'returned' }), false), /^Este cobro se devolvió/);
  assert.match(refundReason(refund(), true), /«Ropa y calzado», la categoría del cobro que devuelve/);
  assert.match(
    refundReason(refund({ is_bonus: true }), true),
    /«Ropa y calzado», la categoría del cobro al que bonifica/,
  );
  assert.match(
    refundReason(refund({ is_bonus: true, category: null }), true),
    /cobro al que bonifica/,
  );
  assert.match(refundReason(refund({ can_reject: false }), true), /tiene una categoría de gasto/);
  assert.match(refundReason(refund({ category: null }), true), /sin categoría/);
  assert.match(
    refundReason(refund({ category: null, is_unassigned: true }), true),
    /no se sabe de qué cobro/,
  );
});

it('makes the lists and the figures out of date', async () => {
  const client = createQueryClient();
  const keys = [
    queries.transactions({}).queryKey,
    queries.dashboard().queryKey,
    queries.budgets(1, 2027).queryKey,
    queries.reportsOverview('month', '2027-01-01').queryKey,
  ];
  for (const key of keys) client.setQueryData(key as readonly unknown[], {});

  await invalidateAfter(client, 'refunds');

  for (const key of keys) assert.equal(client.getQueryState(key)?.isInvalidated, true);
  client.clear();
});
