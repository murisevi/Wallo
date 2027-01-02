'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { budgetApi, OfflineError } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type { BudgetCreate, BudgetUpdate } from '@/types/budget';

export function useBudgetCategories() {
  return useQuery(queries.budgetCategories());
}

export function useBudgetSummary(month: number, year: number) {
  return useQuery(queries.budgets(month, year));
}

export function useCreateBudget() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: BudgetCreate) => budgetApi.createBudget(data),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'budgets');
    },
  });
}

/** Save several budgets and refresh once. Fails if any could not be saved. */
export function useUpdateBudgets() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (updates: { id: string; data: BudgetUpdate }[]) => {
      const results = await Promise.allSettled(
        updates.map(({ id, data }) => budgetApi.updateBudget(id, data)),
      );
      const failed = results.filter((result) => result.status === 'rejected');
      if (failed.length === 0) return;
      const [{ reason }] = failed;
      if (updates.length === 1 || reason instanceof OfflineError) throw reason;
      throw new Error(
        `No se pudieron guardar ${failed.length} de ${updates.length} cambios. Inténtalo de nuevo.`,
      );
    },
    onSettled: () => {
      void invalidateAfter(queryClient, 'budgets');
    },
  });
}

export function useDeleteBudget() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => budgetApi.deleteBudget(id),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'budgets');
    },
  });
}

/** The latest month whose budgets can be copied. Only useful for a month without any. */
export function useCopySource(month: number, year: number, enabled: boolean) {
  return useQuery({ ...queries.budgetCopySource(month, year), enabled });
}

export function useCopyPreviousBudgets() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ month, year }: { month: number; year: number }) =>
      budgetApi.copyPrevious(month, year),
    onSuccess: (summary, { month, year }) => {
      queryClient.setQueryData(queries.budgets(month, year).queryKey, summary);
      // Later months can now copy from this one.
      void queryClient.invalidateQueries({ queryKey: ['budget-copy-source'] });
    },
  });
}
