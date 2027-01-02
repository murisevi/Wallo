import assert from 'node:assert/strict';
import { it } from 'node:test';
import { acceptedMessage, categorySavedLabel, isDecidedOneByOne, seenSuggestions } from '@/lib/suggestions';
import type { Category, UnconfirmedMerchant } from '@/types/categories';

const food: Category = {
  id: 'food',
  name: 'Alimentación',
  icon: 'cart',
  color: '#123456',
  type: 'expense',
  is_custom: false,
};

function shop(id: string, suggested: Category | null): UnconfirmedMerchant {
  return { transaction_id: id, name: id, movements: 1, suggested_category: suggested };
}

it('confirms the category that the list shows, and not only its movement', () => {
  assert.deepEqual(seenSuggestions([shop('a', food), shop('b', null)]), [
    { transaction_id: 'a', category_id: 'food' },
  ]);
});

it('knows which shops cannot be confirmed all at once', () => {
  const mixed = { ...shop('a', food), correction_scope: 'single_default' } as const;
  assert.equal(isDecidedOneByOne(mixed), true);
  assert.equal(isDecidedOneByOne({ ...mixed, correction_scope: 'merchant_default' }), false);
  assert.equal(isDecidedOneByOne(shop('a', food)), false);
});

it('says how many were left because they had changed', () => {
  assert.equal(
    acceptedMessage({ accepted: 1, skipped: 0, also_updated: 0 }),
    '1 movimiento con categoría',
  );
  assert.equal(
    acceptedMessage({ accepted: 2, skipped: 1, also_updated: 3 }),
    '5 movimientos con categoría. Sin confirmar porque han cambiado: 1',
  );
});

it('tells how many movements followed a category', () => {
  assert.equal(categorySavedLabel(1), 'Categoría actualizada');
  assert.equal(categorySavedLabel(4), 'Categoría actualizada en 4 movimientos');
});
