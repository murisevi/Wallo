'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';
import { MOVEMENT_CHANGE } from '@/hooks/useMovementChange';
import { refundsApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';

/** Say that a movement is not a refund, or take it back. */
export function useSetRefundRejected() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: MOVEMENT_CHANGE,
    mutationFn: ({ transactionId, rejected }: { transactionId: string; rejected: boolean }) =>
      refundsApi.setRejected(transactionId, rejected),
    onSuccess: () => {
      void invalidateAfter(queryClient, 'refunds');
    },
  });
}
