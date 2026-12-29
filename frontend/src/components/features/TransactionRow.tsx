'use client';

import { CreditCard, TrendingUp } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { Transaction } from '@/types';
import { CategoryBadge } from './CategoryBadge';
import { MovementAmount } from './MovementAmount';
import { TransferBadge } from './transfers/TransferBadge';
import { formatDate } from '@/lib/format';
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

  // Use category color for the icon circle when available
  const catColor = transfer ? null : (transaction.category?.color ?? null);
  const Icon = isCredit ? TrendingUp : CreditCard;

  return (
    <div className="flex items-center gap-3 py-3 rounded-xl px-2 hover:bg-[#faf9f8] transition-colors">
      {/* Category icon circle — tinted with actual category color */}
      <div
        className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full"
        style={
          catColor
            ? { backgroundColor: `${catColor}25` }
            : { backgroundColor: isCredit ? '#d1fae5' : '#f3f4f3' }
        }
      >
        <Icon
          size={17}
          style={catColor ? { color: catColor } : undefined}
          className={catColor ? undefined : isCredit ? 'text-[#216c36]' : 'text-[#5d605f]'}
        />
      </div>

      {/* Label + category badge + date */}
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold text-[#303333]">{label}</p>
        <div
          className={`mt-0.5 flex items-center gap-x-1.5 gap-y-0.5 ${transfer ? 'flex-wrap' : ''}`}
        >
          {transfer ? (
            <TransferBadge transfer={transfer} isShort />
          ) : transaction.category ? (
            <CategoryBadge
              name={transaction.category.name}
              color={transaction.category.color}
              confidence={transaction.confidence_score}
              method={transaction.categorization_method}
            />
          ) : transaction.category_name ? (
            <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-xs font-medium text-[#5d605f]">
              {transaction.category_name}
            </span>
          ) : transaction.suggested_category ? (
            <CategoryBadge
              name={`Sugerida: ${transaction.suggested_category.name}`}
              color={transaction.suggested_category.color}
              confidence={transaction.suggested_confidence_score}
              method={transaction.suggested_categorization_method}
            />
          ) : transaction.suggested_category_name ? (
            <span className="rounded-full border border-dashed border-[#0060ad]/40 bg-[#e8f0f8] px-2 py-0.5 text-xs font-medium text-[#0060ad]">
              Sugerida: {transaction.suggested_category_name}
            </span>
          ) : null}
          <span className="shrink-0 text-xs text-[#5d605f]">{formattedDate}</span>
        </div>
      </div>

      {/* Amount */}
      <span
        className={`shrink-0 text-right text-sm font-bold tabular-nums ${
          isCredit ? 'text-[#216c36]' : 'text-red-500'
        }`}
      >
        <MovementAmount transaction={transaction} />
      </span>
    </div>
  );
}
