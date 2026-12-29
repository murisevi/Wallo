import assert from 'node:assert/strict';
import { it } from 'node:test';
import { onlyThisReason } from '@/lib/category-scope';

const expense = { isIncome: false, hasMerchant: true };
const income = { isIncome: true, hasMerchant: true };

it('a category of the same kind can be for the whole shop', () => {
  assert.equal(onlyThisReason(expense, { type: 'expense' }), null);
  assert.equal(onlyThisReason(income, { type: 'income' }), null);
});

it('it says why the others cannot follow', () => {
  assert.match(onlyThisReason(expense, null) ?? '', /^Solo cambia este movimiento\.$/);
  assert.match(onlyThisReason(income, { type: 'expense' }) ?? '', /es un ingreso/);
  assert.match(onlyThisReason(expense, { type: 'income' }) ?? '', /es un gasto/);
  assert.match(
    onlyThisReason({ isIncome: false, hasMerchant: false }, { type: 'expense' }) ?? '',
    /no basta/,
  );
});
