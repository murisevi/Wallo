'use client';

import { memo, useMemo, type ReactNode } from 'react';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { useMinuteTick } from '@/hooks/useMinuteTick';
import { useMovementPages } from '@/hooks/useMovementPages';
import { useOpenedMovement } from '@/hooks/useOpenedMovement';
import { dayLabel, groupByDay, type MovementDay } from '@/lib/movements';
import type { TransactionFilters } from '@/lib/transaction-filters';
import { movementsLabel } from '@/lib/suggestions';
import type { Transaction } from '@/types';
import { EmptyMovements } from './EmptyMovements';
import { LoadError } from './LoadError';
import { MovementRow } from './MovementRow';

/** So many are still quick to scroll and to update. For what is older, there are the dates. */
const MAX_PAGES = 50;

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

  const opened = useOpenedMovement({
    movements: list.movements,
    openedId,
    isSettled: !list.isFetching && !list.isPending && !list.hasFailed,
    onGone: onOpenedGone,
  });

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
