'use client';

import { useEffect, useRef, useState } from 'react';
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
  /** Read twice, and it still does not add up: something may be missing. */
  isIncomplete: boolean;
  retry: () => void;
  /** Reads again all that is loaded. */
  reload: () => void;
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

  const reload = () =>
    Promise.all(
      pagesOf(filters, count).map(({ queryKey }) =>
        queryClient.refetchQueries({ queryKey, exact: true }),
      ),
    );

  // If it does not add up, all of it is read again, and only once.
  const isSettled = !wanted.isFetching && !wanted.hasFailed && outdated.length === 0;
  const readAgain = useRef<string | null>(null);
  const [checked, setChecked] = useState<string | null>(null);
  if (isSettled && !wanted.isUneven && checked !== null) setChecked(null);
  useEffect(() => {
    if (!isSettled) return;
    if (!wanted.isUneven) readAgain.current = null;
    else if (readAgain.current !== key) {
      readAgain.current = key;
      void reload().then(() => setChecked(key));
    }
    // Only when it settles: `reload` is another one each time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isSettled, wanted.isUneven, key]);

  return {
    list: isUpdating ? before : wanted,
    isUpdating,
    isOutOfDate: wanted.hasFailed && wanted.loaded === count,
    isIncomplete: wanted.isUneven && checked === key,
    reload: () => void reload(),
    retry: () =>
      void queryClient.refetchQueries({
        queryKey: ['transactions'],
        type: 'active',
        predicate: ({ state }) => state.status === 'error',
      }),
  };
}
