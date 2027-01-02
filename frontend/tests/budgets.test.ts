import assert from 'node:assert/strict';
import { it } from 'node:test';
import { budgetHref, budgetRoom } from '@/lib/budgets';
import type { Budget } from '@/types/budget';

it('links to the movements of the whole month, also in February', () => {
  const href = (year: number, month: number) =>
    budgetHref({ category_id: 'c1', year, month } as Budget);
  assert.equal(
    href(2026, 12),
    '/transactions?category_id=c1&date_from=2026-12-01&date_to=2026-12-31&counts_as=expense',
  );
  assert.match(href(2028, 2), /date_from=2028-02-01&date_to=2028-02-29&counts_as=expense$/);
  assert.match(href(2027, 2), /date_to=2027-02-28&counts_as=expense$/);
});

it('says what is left of a limit, or how much it was passed by', () => {
  assert.deepEqual(budgetRoom('350.00', '318.42'), { amount: 31.58, isOver: false });
  assert.deepEqual(budgetRoom('160.00', '186.30'), { amount: 26.3, isOver: true });
  assert.deepEqual(budgetRoom('100.00', '100.00'), { amount: 0, isOver: false });
  // More given back than spent: there is more than the limit.
  assert.deepEqual(budgetRoom('100.00', '-19.90'), { amount: 119.9, isOver: false });
  // As numbers, 0.3 - 0.1 is not 0.2.
  assert.deepEqual(budgetRoom('0.30', '0.10'), { amount: 0.2, isOver: false });
});
