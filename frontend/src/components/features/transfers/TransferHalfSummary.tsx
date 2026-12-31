'use client';

import type { TransferHalf } from '@/types';
import { Amount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { formatDate } from '@/lib/format';

/** One line with what tells a movement apart: its bank, day, text and amount. */
export function TransferHalfSummary({ half }: { half: TransferHalf }) {
  const { sentence } = useAmountText();
  const day = formatDate(new Date(half.date + 'T00:00:00'), {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
  const amount = Number(half.amount);
  return (
    <span className="mt-1 flex items-start justify-between gap-3 text-left">
      <span className="min-w-0">
        <span className="block text-sm font-semibold text-[#303333]">
          {half.bank_name} {half.currency} · {day}
        </span>
        {half.description && (
          <span className="block truncate text-xs text-[#5d605f]">{sentence(half.description)}</span>
        )}
      </span>
      <span
        className={`shrink-0 text-sm font-bold tabular-nums ${
          amount > 0 ? 'text-[#1a6b3c]' : 'text-red-500 movil:text-[#303333]'
        }`}
      >
        {amount > 0 ? '+ ' : '- '}
        <Amount value={Math.abs(amount)} currency={half.currency} />
      </span>
    </span>
  );
}
