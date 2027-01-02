'use client';

import { memo } from 'react';
import { Repeat, TrendingUp } from 'lucide-react';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { MovementAmount } from '@/components/features/MovementAmount';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { categoryLabel, NO_CATEGORY_LABEL } from '@/lib/categories';
import { movementTitle } from '@/lib/movements';
import { recurringLinkLabel } from '@/lib/recurring';
import { activeRefund, refundLabel } from '@/lib/refunds';
import { activeTransfer, transferRoute } from '@/lib/transfers';
import type { Transaction } from '@/types';

/** Expenses are black: on a phone, red is for what is wrong. */
export function amountTone({ is_cancelled, credit_debit_indicator }: Transaction): string {
  if (is_cancelled) return 'text-[#5d605f] line-through';
  return credit_debit_indicator === 'CRDT' ? 'text-[#1a6b3c]' : 'text-[#303333]';
}

export function MovementIcon({
  transaction: txn,
  className = 'h-10 w-10',
  size = 18,
}: {
  transaction: Transaction;
  className?: string;
  size?: number;
}) {
  const refund = activeRefund(txn);
  const isMarked = txn.is_cancelled || refund !== null;
  const category = isMarked
    ? (refund?.category ?? null)
    : activeTransfer(txn)
      ? null
      : txn.category;
  if (!category && !isMarked && txn.credit_debit_indicator === 'CRDT') {
    return (
      <span
        aria-hidden="true"
        className={`flex shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-600 ${className}`}
      >
        <TrendingUp size={size} />
      </span>
    );
  }
  return <CategoryIcon category={category} className={className} size={size} />;
}

/** What it counts as: its category, or what takes its place. */
function countsAs(txn: Transaction): string | null {
  if (txn.is_cancelled) return 'Cancelado';
  const refund = activeRefund(txn);
  if (refund) return refundLabel(refund);
  const transfer = activeTransfer(txn);
  if (transfer) return `Traspaso: ${transferRoute(transfer)}`;
  return txn.category
    ? categoryLabel(txn.category)
    : (txn.category_display_name ?? txn.category_name);
}

interface MovementRowProps {
  transaction: Transaction;
  onOpen: (txnId: string) => void;
  /** Its day, where there is not a heading that says it. */
  day?: string;
}

/** A movement in a list of a phone. Touching it opens its sheet. */
export const MovementRow = memo(function MovementRow({
  transaction: txn,
  onOpen,
  day,
}: MovementRowProps) {
  const { sentence, name } = useAmountText();
  const kind = countsAs(txn);
  const suggestion = txn.suggested_category
    ? categoryLabel(txn.suggested_category)
    : (txn.suggested_category_display_name ?? txn.suggested_category_name);
  const isRecurring = !activeTransfer(txn) && txn.recurring_charge_id;
  const isPending = txn.status === 'PDNG' && !txn.is_cancelled;

  return (
    <li className="group/row">
      <button
        type="button"
        aria-haspopup="dialog"
        data-movement={txn.id}
        onClick={() => onOpen(txn.id)}
        className="flex w-full items-center gap-3 pl-3.5 text-left outline-none active:bg-[#f3f4f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 focus-visible:ring-inset"
      >
        <MovementIcon transaction={txn} />
        <span className="flex min-h-[3.875rem] min-w-0 flex-1 items-center gap-3 border-t border-[#f0f1f0] py-2 pr-3.5 group-first/row:border-transparent">
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-1.5">
              <span className="truncate text-[15px] font-bold text-[#303333]">
                {sentence(movementTitle(txn))}
              </span>
              {isRecurring && (
                <span
                  className={`shrink-0 ${
                    txn.recurring_status === 'suggested' ? 'text-amber-800' : 'text-[#1a6b3c]'
                  }`}
                >
                  <Repeat size={13} aria-hidden="true" />
                  <span className="sr-only">{name(recurringLinkLabel(txn), 'Recurrente')}</span>
                </span>
              )}
            </span>
            <span className="mt-0.5 flex items-center text-[12.5px] text-[#5d605f]">
              {day && <span className="shrink-0 whitespace-pre">{day} · </span>}
              {kind === null && suggestion ? (
                <span className="truncate rounded-full border border-dashed border-[#0060ad] px-2 leading-[1.125rem] font-semibold text-[#0060ad]">
                  <span className="sr-only">Sugerida: </span>¿{sentence(suggestion)}?
                </span>
              ) : (
                <span className="truncate">{kind === null ? NO_CATEGORY_LABEL : sentence(kind)}</span>
              )}
              {isPending && <span className="shrink-0 whitespace-pre"> · Pendiente</span>}
            </span>
          </span>
          <span
            className={`shrink-0 text-right text-[15px] font-bold tabular-nums ${amountTone(txn)}`}
          >
            <MovementAmount transaction={txn} />
          </span>
        </span>
      </button>
    </li>
  );
});
