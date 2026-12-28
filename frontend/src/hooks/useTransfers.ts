'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { transfersApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';

/** Movements that may be the other half of one, with those of the same amount first. */
export function useTransferCandidates(transactionId: string) {
  return useQuery(queries.transferCandidates(transactionId));
}

export function useLinkTransfer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ transactionId, otherId }: { transactionId: string; otherId: string | null }) =>
      transfersApi.link(transactionId, otherId),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'transfers');
    },
  });
}

/** Say that something is not a transfer: both movements count again. */
export function useRejectTransfer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (transferId: string) => transfersApi.reject(transferId),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'transfers');
    },
  });
}
