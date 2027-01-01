'use client';

import { memo, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Repeat, TrendingUp } from 'lucide-react';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { MovementAmount } from '@/components/features/MovementAmount';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useMinuteTick } from '@/hooks/useMinuteTick';
import { useMovementPages } from '@/hooks/useMovementPages';
import { categoryLabel, NO_CATEGORY_LABEL } from '@/lib/categories';
import { dayLabel, groupByDay, movementTitle, type MovementDay } from '@/lib/movements';
import { recurringLinkLabel } from '@/lib/recurring';
import { activeRefund, refundLabel } from '@/lib/refunds';
import type { TransactionFilters } from '@/lib/transaction-filters';
import { movementsLabel } from '@/lib/suggestions';
import { activeTransfer, transferRoute } from '@/lib/transfers';
import type { Transaction } from '@/types';
import { EmptyMovements } from './EmptyMovements';
import { LoadError } from './LoadError';

/** So many are still quick to scroll and to update. For what is older, there are the dates. */
const MAX_PAGES = 50;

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
}

const MovementRow = memo(function MovementRow({ transaction: txn, onOpen }: MovementRowProps) {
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

interface DaySectionProps {
  day: MovementDay;
  label: string;
  onOpen: (txnId: string) => void;
}

const DaySection = memo(function DaySection({ day, label, onOpen }: DaySectionProps) {
  return (
    <section aria-labelledby={`day-${day.date}`}>
      <h2 id={`day-${day.date}`} className="mb-1.5 pl-1 text-[13px] font-semibold text-[#5d605f]">
        {label}
      </h2>
      <ul className="overflow-hidden rounded-2xl bg-white shadow-card">
        {day.movements.map((txn) => (
          <MovementRow key={txn.id} transaction={txn} onOpen={onOpen} />
        ))}
      </ul>
    </section>
  );
});

function SkeletonList() {
  return (
    <div className="overflow-hidden rounded-2xl bg-white shadow-card">
      {Array.from({ length: 8 }, (_, index) => (
        <div key={index} className="flex h-[3.875rem] items-center gap-3 px-3.5">
          <div className="h-10 w-10 shrink-0 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="h-4 w-36 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="ml-auto h-4 w-16 animate-pulse rounded-full bg-[#f3f4f3]" />
        </div>
      ))}
    </div>
  );
}

interface MovementListProps {
  /** Its page is how many of them to show. */
  filters: TransactionFilters & { page: number };
  isAccountGone: boolean;
  /** Always the same function: with another one, every row would be drawn again. */
  onOpen: (txnId: string) => void;
  onMore: (page: number) => void;
  /** Back to an account that exists. */
  onReset: () => void;
  /** The movement whose sheet is open, how to show it, and what to do if it is no longer here. */
  openedId?: string;
  renderOpened: (transaction: Transaction) => ReactNode;
  onOpenedGone: () => void;
}

/** The movements on a phone, by days. A computer has TransactionTable. */
export function MovementList({
  filters,
  isAccountGone,
  onOpen,
  onMore,
  onReset,
  openedId,
  renderOpened,
  onOpenedGone,
}: MovementListProps) {
  useMinuteTick(); // What was "Hoy" may be "Ayer" when the phone is unlocked.
  const { list, isUpdating, isOutOfDate, isIncomplete, retry, reload } = useMovementPages(
    filters,
    Math.min(filters.page, MAX_PAGES),
  );
  const days = useMemo(() => groupByDay(list.movements), [list.movements]);

  // While the pages are read again, a movement that changes of page may be in none. And if it
  // is no longer in the list, its sheet stays until it closes: something may be written in it.
  const found = openedId ? list.movements.find(({ id }) => id === openedId) : undefined;
  const [lastFound, setLastFound] = useState<Transaction | null>(null);
  if (found && found !== lastFound) setLastFound(found);
  const isSettled = !list.isFetching && !list.isPending && !list.hasFailed;
  const opened = found ?? (lastFound?.id === openedId ? lastFound : null);
  // For example, it now has a category and the list is of those without one.
  const isGone = Boolean(openedId) && !found && isSettled;
  useEffect(() => {
    if (isGone) onOpenedGone();
  }, [isGone, onOpenedGone]);

  if (list.isPending) return list.hasFailed ? <LoadError onRetry={retry} /> : <SkeletonList />;

  if (days.length === 0) {
    return (
      <UpdatingArea updating={isUpdating} className="rounded-2xl bg-white shadow-card">
        {opened && renderOpened(opened)}
        <EmptyMovements filters={filters} isAccountGone={isAccountGone} onReset={onReset} />
      </UpdatingArea>
    );
  }

  const shown = days.reduce((count, { movements }) => count + movements.length, 0);
  const hasMore = list.loaded < list.totalPages;
  return (
    <UpdatingArea updating={isUpdating}>
      {opened && renderOpened(opened)}
      <div className="space-y-4">
        {isOutOfDate && <LoadError onRetry={retry} />}
        {days.map((day) => (
          <DaySection key={day.date} day={day} label={dayLabel(day.date)} onOpen={onOpen} />
        ))}
        {list.hasFailed && !isOutOfDate ? (
          <LoadError onRetry={retry} />
        ) : (
          <div className="space-y-2 text-center text-[13px] text-[#5d605f]">
            {hasMore && list.loaded < MAX_PAGES && (
              <button
                type="button"
                onClick={() => onMore(list.loaded + 1)}
                disabled={list.isLoadingMore}
                className="min-h-12 w-full rounded-2xl bg-white text-[15px] font-bold text-[#0060ad] shadow-card active:bg-[#f3f4f3] disabled:opacity-60"
              >
                {list.isLoadingMore ? 'Cargando…' : 'Ver más'}
              </button>
            )}
            {hasMore && list.loaded >= MAX_PAGES && (
              <p>Para ver los anteriores, elige unas fechas en los filtros.</p>
            )}
            {isIncomplete ? (
              <div role="status" className="space-y-2">
                <p>La lista ha cambiado mientras se cargaba y puede faltar algún movimiento.</p>
                <button
                  type="button"
                  onClick={reload}
                  disabled={list.isFetching}
                  className="min-h-11 rounded-xl px-4 text-[15px] font-bold text-[#0060ad] active:bg-white disabled:opacity-60"
                >
                  {list.isFetching ? 'Actualizando…' : 'Actualizar'}
                </button>
              </div>
            ) : list.isUneven ? (
              <p>Actualizando la lista…</p>
            ) : (
              <p>{hasMore ? `${shown} de ${list.total} movimientos` : movementsLabel(list.total)}</p>
            )}
          </div>
        )}
      </div>
    </UpdatingArea>
  );
}
