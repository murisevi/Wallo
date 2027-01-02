import type { CategoryTarget } from '@/components/features/categories/CategoryDialog';
import { scopeOf } from '@/lib/category-scope';
import { movementTitle } from '@/lib/movements';
import type { Transaction } from '@/types';
import type { UnconfirmedMerchant } from '@/types/categories';

export function targetOf(txn: Transaction): CategoryTarget {
  return {
    transactionId: txn.id,
    title: movementTitle(txn),
    isIncome: txn.credit_debit_indicator === 'CRDT',
    scope: scopeOf(txn),
    categoryId: txn.category_id,
    suggestedId: txn.category_id ? null : txn.suggested_category_id,
    movement: { date: txn.date, amount: txn.amount, currency: txn.currency },
  };
}

export function targetOfShop(merchant: UnconfirmedMerchant): CategoryTarget {
  const { date, amount, currency } = merchant;
  return {
    transactionId: merchant.transaction_id,
    title: merchant.name,
    isIncome: false,
    scope: merchant.correction_scope ?? 'merchant_default',
    categoryId: null,
    suggestedId: merchant.suggested_category?.id ?? null,
    movement: date && amount && currency ? { date, amount, currency } : undefined,
    isShop: true,
  };
}
