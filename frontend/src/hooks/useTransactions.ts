'use client';

import { useEffect } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, categoryApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { joinPages, type JoinedPages } from '@/lib/movements';
import { queries } from '@/lib/queries';
import type { TransactionFilters } from '@/lib/transaction-filters';
import type { Transaction } from '@/types';

export function useTransactions(filters: TransactionFilters = {}) {
  return useQuery(queries.transactions(filters));
}

/**
 * The first pages of the movements, as one list. Each one is the same query as in the table
 * of a computer, so whatever makes them out of date does it here too.
 */
export function useMovementPages(filters: TransactionFilters, pages: number): JoinedPages {
  const queryClient = useQueryClient();
  const options = Array.from({ length: pages }, (_, index) =>
    queries.transactions({ ...filters, page: index + 1 }),
  );
  const list = useQueries({ queries: options, combine: joinPages });

  useEffect(() => {
    for (const page of list.outdated) {
      void queryClient.refetchQueries({ queryKey: options[page - 1]?.queryKey, exact: true });
    }
    // Each new answer makes another list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list.outdated]);
  return list;
}

export function useUnconfirmedMerchants(enabled: boolean) {
  return useQuery({ ...queries.unconfirmedMerchants(), enabled });
}

/**
 * Set the category of a movement and of the others of its merchant, or only its own.
 * With `null` it is cleared, which is always only its own. Returns how many changed.
 */
export function useSetTransactionCategory() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      transactionId,
      categoryId,
      onlyThis = false,
    }: {
      transactionId: string;
      categoryId: string | null;
      onlyThis?: boolean;
    }): Promise<number> => {
      if (categoryId === null || onlyThis) {
        await api.patch<Transaction>(`/transactions/${transactionId}`, {
          category_id: categoryId,
        });
        return 1;
      }
      const result = await categoryApi.correctMerchantCategory(transactionId, categoryId);
      return 1 + result.also_updated;
    },
    onSuccess: () => {
      void invalidateAfter(queryClient, 'categorization');
    },
  });
}

export function useAcceptSuggestions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: categoryApi.acceptSuggestions,
    onSuccess: () => {
      void invalidateAfter(queryClient, 'categorization');
    },
  });
}
