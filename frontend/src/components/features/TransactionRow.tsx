'use client';

import { TrendingUp } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { Transaction } from '@/types';
import { categoryLabel } from '@/lib/categories';
import { CategoryBadge } from './CategoryBadge';
import { CategoryIcon } from './categories/CategoryIcon';
import { MovementAmount } from './MovementAmount';
import { MovementMark } from './refunds/MovementMark';
import { TransferBadge } from './transfers/TransferBadge';
import { formatDate } from '@/lib/format';
import { activeRefund } from '@/lib/refunds';
import { activeTransfer } from '@/lib/transfers';

interface TransactionRowProps {
  transaction: Transaction;
}

export function TransactionRow({ transaction }: TransactionRowProps) {
  const { sentence } = useAmountText();
  const isCredit = transaction.credit_debit_indicator === 'CRDT';

  const label = sentence(
    transaction.description ??
      transaction.creditor_name ??
      transaction.debtor_name ??
      'Transacción',
  );

  const formattedDate = formatDate(new Date(transaction.date + 'T00:00:00'), {
    day: 'numeric',
    month: 'short',
  });

  const transfer = activeTransfer(transaction);

  const refund = activeRefund(transaction);
  const isMarked = transaction.is_cancelled || refund !== null;

  const category = isMarked
    ? (refund?.category ?? null)
    : transfer
      ? null
      : transaction.category;
  const categoryName = transaction.category_display_name ?? transaction.category_name;
  const suggestedName =
    transaction.suggested_category_display_name ?? transaction.suggested_category_name;

  return (
    <div className="flex items-center gap-3 py-3 rounded-xl px-2 hover:bg-[#faf9f8] transition-colors">
      {isCredit && !category && !isMarked ? (
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#d1fae5]">
          <TrendingUp size={17} className="text-[#216c36]" />
        </div>
      ) : (
        <CategoryIcon category={category} className="h-10 w-10" size={17} />
      )}

      {/* Label + category badge + date */}
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold text-[#303333]">{label}</p>
        <div
          className={`mt-0.5 flex items-center gap-x-1.5 gap-y-0.5 ${transfer || isMarked ? 'flex-wrap' : ''}`}
        >
          {isMarked ? (
            <MovementMark transaction={transaction} />
          ) : transfer ? (
            <TransferBadge transfer={transfer} isShort />
          ) : transaction.category ? (
            <CategoryBadge
              name={categoryLabel(transaction.category)}
              color={transaction.category.color}
              method={transaction.categorization_method}
            />
          ) : categoryName ? (
            <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-xs font-medium text-[#5d605f]">
              {sentence(categoryName)}
            </span>
          ) : transaction.suggested_category ? (
            <CategoryBadge
              name={`Sugerida: ${categoryLabel(transaction.suggested_category)}`}
              color={transaction.suggested_category.color}
              method={transaction.suggested_categorization_method}
            />
          ) : suggestedName ? (
            <span className="rounded-full border border-dashed border-[#0060ad]/40 bg-[#e8f0f8] px-2 py-0.5 text-xs font-medium text-[#0060ad]">
              Sugerida: {sentence(suggestedName)}
            </span>
          ) : null}
          <span className="shrink-0 text-xs text-[#5d605f]">{formattedDate}</span>
        </div>
      </div>

      {/* Amount */}
      <span
        className={`shrink-0 text-right text-sm font-bold tabular-nums ${
          transaction.is_cancelled
            ? 'text-[#5d605f] line-through'
            : isCredit
              ? 'text-[#216c36]'
              : 'text-red-500'
        }`}
      >
        <MovementAmount transaction={transaction} />
      </span>
    </div>
  );
}
