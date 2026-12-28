'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, categoryApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type { TransactionFilters } from '@/lib/transaction-filters';
import type { Transaction } from '@/types';

export function useTransactions(filters: TransactionFilters = {}) {
  return useQuery(queries.transactions(filters));
}

/** Set the category of a movement, or clear it with `null`. */
export function useSetTransactionCategory() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      transactionId,
      categoryId,
    }: {
      transactionId: string;
      categoryId: string | null;
    }): Promise<void> => {
      if (categoryId === null) {
        // Clearing is not a correction for the model to learn from.
        await api.patch<Transaction>(`/transactions/${transactionId}`, { category_id: null });
      } else {
        // Records the correction and learns the merchant, so it may change other movements.
        await categoryApi.correctTransactionCategory(transactionId, categoryId);
      }
    },
    onSuccess: () => {
      void invalidateAfter(queryClient, 'categorization');
    },
  });
}

export function useAcceptSuggestions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (transactionIds: string[]) => categoryApi.acceptSuggestions(transactionIds),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'categorization');
    },
  });
}
