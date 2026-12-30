import assert from 'node:assert/strict';
import { it } from 'node:test';
import { followsByDefault, onlyThisReason, scopeOf } from '@/lib/category-scope';

const expense = { isIncome: false, scope: 'merchant_default' } as const;
const income = { isIncome: true, scope: 'single_default' } as const;

it('a category of the same kind can be for the others too', () => {
  assert.equal(onlyThisReason(expense, { type: 'expense' }), null);
  assert.equal(onlyThisReason(income, { type: 'income' }), null);
});

it('it says why the others cannot follow', () => {
  assert.match(onlyThisReason(expense, null) ?? '', /^Solo cambia este movimiento\.$/);
  assert.match(onlyThisReason(income, { type: 'expense' }) ?? '', /es un ingreso/);
  assert.match(onlyThisReason(expense, { type: 'income' }) ?? '', /es un gasto/);
  assert.match(
    onlyThisReason({ isIncome: false, scope: 'single_only' }, { type: 'expense' }) ?? '',
    /no basta/,
  );
});

it('only the others of a shop follow without asking', () => {
  assert.equal(followsByDefault(expense, {}), true);
  assert.equal(followsByDefault(expense, null), true);
  assert.equal(followsByDefault(expense, { is_one_off: true }), false);
  assert.equal(followsByDefault(income, {}), false);
});

it('with a former server, nothing follows by surprise', () => {
  assert.equal(scopeOf({ correction_scope: 'merchant_default' }), 'merchant_default');
  assert.equal(scopeOf({ has_merchant: true }), 'single_default');
  assert.equal(scopeOf({ has_merchant: false }), 'single_only');
  assert.equal(scopeOf({}), 'single_only');
});
