'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';

export function useConnections() {
  return useQuery(queries.connections());
}

export function useInstitutions(country = 'es') {
  return useQuery(queries.institutions(country));
}

export function useDisconnectBank() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (connectionId: string) =>
      api.delete<void>(`/banking/connections/${connectionId}`),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'bankData');
    },
  });
}

export function useSyncBanks() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<void>('/banking/sync'),
    // Also after an error: some accounts may have been updated.
    onSettled: () => {
      void invalidateAfter(queryClient, 'bankData');
    },
  });
}
