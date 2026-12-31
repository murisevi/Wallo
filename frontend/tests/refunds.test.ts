import assert from 'node:assert/strict';
import { it } from 'node:test';
import { barPercentage, drawable, isMoreGivenBack, refundsNotDrawn } from '@/lib/refunds';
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
