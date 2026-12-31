'use client';

import { useEffect, useState } from 'react';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { joinPages, type JoinedPages } from '@/lib/movements';
import { queries } from '@/lib/queries';
import type { TransactionFilters } from '@/lib/transaction-filters';

/** Each one is the same query as in the table of a computer, with its same updates. */
const pagesOf = (filters: TransactionFilters, count: number) =>
  Array.from({ length: count }, (_, index) => queries.transactions({ ...filters, page: index + 1 }));

export interface MovementPages {
  list: JoinedPages;
  /** The list is still the one of before, until the one of these filters arrives. */
  isUpdating: boolean;
  /** All of it is there, but a part could not be asked for again. */
  isOutOfDate: boolean;
  retry: () => void;
}

/** The first pages of the movements, as one list. */
export function useMovementPages(filters: TransactionFilters, count: number): MovementPages {
  const queryClient = useQueryClient();
  const wanted = useQueries({ queries: pagesOf(filters, count), combine: joinPages });

  // What was shown is read from the cache again, and not kept here, so that nothing of a
  // bank that was disconnected is left on the screen.
  const key = JSON.stringify([filters, count]);
  const [settled, setSettled] = useState({ key, filters, count });
  if (!wanted.isPending && settled.key !== key) setSettled({ key, filters, count });
  const before = useQueries({ queries: pagesOf(settled.filters, settled.count), combine: joinPages });
  const isUpdating =
    settled.key !== key && wanted.isPending && !wanted.hasFailed && !before.isPending;

  const { outdated } = wanted;
  useEffect(() => {
    const queriesNow = pagesOf(filters, count);
    for (const page of outdated) {
      const { queryKey } = queriesNow[page - 1];
      void queryClient.refetchQueries({ queryKey, exact: true });
    }
    // Each answer makes another list of them, also with the same pages.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outdated]);

  return {
    list: isUpdating ? before : wanted,
    isUpdating,
    isOutOfDate: wanted.hasFailed && wanted.loaded === count,
    retry: () =>
      void queryClient.refetchQueries({
        queryKey: ['transactions'],
        type: 'active',
        predicate: ({ state }) => state.status === 'error',
      }),
  };
}
