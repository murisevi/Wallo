'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MOVEMENT_CHANGE } from '@/hooks/useMovementChange';
import { api, categoryApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type { TransactionFilters } from '@/lib/transaction-filters';
import type { Transaction } from '@/types';

export function useTransactions(filters: TransactionFilters = {}) {
  return useQuery(queries.transactions(filters));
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
    mutationKey: MOVEMENT_CHANGE,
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
    mutationKey: MOVEMENT_CHANGE,
    mutationFn: categoryApi.acceptSuggestions,
    onSuccess: () => {
      void invalidateAfter(queryClient, 'categorization');
    },
  });
}
