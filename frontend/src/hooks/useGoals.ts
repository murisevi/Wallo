// frontend/src/hooks/useGoals.ts
'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { goalsApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type { ContributionCreate, GoalCreate, GoalStatus, GoalUpdate } from '@/types/goals';

export function useGoals(status?: GoalStatus | 'all') {
  return useQuery(queries.goals(status));
}

export function useCreateGoal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: GoalCreate) => goalsApi.create(data),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'goals');
    },
  });
}

export function useUpdateGoal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: GoalUpdate }) =>
      goalsApi.update(id, data),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'goals');
    },
  });
}

export function useDeleteGoal() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => goalsApi.delete(id),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'goals');
    },
  });
}

export function useAddContribution() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: string; data: ContributionCreate }) =>
      goalsApi.addContribution(id, data),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'goals');
    },
  });
}

export function useGoal(id: string) {
  return useQuery({ ...queries.goal(id), enabled: Boolean(id) });
}

export function useGoalContributions(id: string) {
  return useQuery({ ...queries.goalContributions(id), enabled: Boolean(id) });
}
