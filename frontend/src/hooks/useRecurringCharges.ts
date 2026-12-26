'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { recurringApi } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';

export function useRecurringCharges() {
  return useQuery(queries.recurringCharges());
}

export function useRecurringChargeActions() {
  const queryClient = useQueryClient();

  const onSuccess = () => {
    void invalidateAfter(queryClient, 'recurringCharges');
  };

  const confirm = useMutation({
    mutationFn: (id: string) => recurringApi.confirm(id),
    onSuccess,
  });

  const dismiss = useMutation({
    mutationFn: (id: string) => recurringApi.dismiss(id),
    onSuccess,
  });

  const setInstallment = useMutation({
    mutationFn: ({ id, total }: { id: string; total: number }) =>
      recurringApi.setInstallment(id, total),
    onSuccess,
  });

  return { confirm, dismiss, setInstallment };
}
