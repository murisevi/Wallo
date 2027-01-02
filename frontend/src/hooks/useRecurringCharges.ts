'use client';

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { MOVEMENT_CHANGE } from '@/hooks/useMovementChange';
import { recurringApi, type RecurringListParams } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type {
  RecurringCreatePayload,
  RecurringMergePayload,
  RecurringUpdatePayload,
} from '@/types/recurring';

export function useRecurringList(
  params: RecurringListParams = { include_ended: true },
  enabled = true,
) {
  return useQuery({
    ...queries.recurringList(params),
    enabled,
  });
}

export function useRecurringDetail(id: string | null) {
  return useQuery({
    ...queries.recurringDetail(id ?? ''),
    enabled: Boolean(id),
  });
}

/** Movements of the series in a month (1 to 12). */
export function useRecurringPayments(year: number, month: number) {
  return useQuery(queries.recurringPayments(year, month));
}

export function useRecurringColdStartHints(enabled = true) {
  return useQuery({
    ...queries.recurringColdStartHints(),
    enabled,
  });
}

export function useRecurringChargeActions() {
  const queryClient = useQueryClient();

  const onSuccess = () => {
    void invalidateAfter(queryClient, 'recurringCharges');
  };

  const create = useMutation({
    mutationKey: MOVEMENT_CHANGE,
    mutationFn: (data: RecurringCreatePayload) => recurringApi.create(data),
    onSuccess,
  });

  const update = useMutation({
    mutationFn: ({ id, data }: { id: string; data: RecurringUpdatePayload }) =>
      recurringApi.update(id, data),
    onSuccess,
  });

  const confirm = useMutation({
    mutationFn: (id: string) => recurringApi.confirm(id),
    onSuccess,
  });

  const reject = useMutation({
    mutationFn: (id: string) => recurringApi.reject(id),
    onSuccess,
  });

  const end = useMutation({
    mutationFn: (id: string) => recurringApi.end(id),
    onSuccess,
  });

  const pause = useMutation({
    mutationFn: (id: string) => recurringApi.pause(id),
    onSuccess,
  });

  const resume = useMutation({
    mutationFn: (id: string) => recurringApi.resume(id),
    onSuccess,
  });

  const setInstallment = useMutation({
    mutationFn: ({
      id,
      total,
      startDate,
    }: {
      id: string;
      total: number;
      startDate?: string | null;
    }) => recurringApi.setInstallment(id, total, startDate),
    onSuccess,
  });

  const linkOccurrence = useMutation({
    mutationKey: MOVEMENT_CHANGE,
    mutationFn: ({ chargeId, transactionId }: { chargeId: string; transactionId: string }) =>
      recurringApi.linkOccurrence(chargeId, transactionId),
    onSuccess,
  });

  const unlinkOccurrence = useMutation({
    mutationKey: MOVEMENT_CHANGE,
    mutationFn: ({ chargeId, transactionId }: { chargeId: string; transactionId: string }) =>
      recurringApi.unlinkOccurrence(chargeId, transactionId),
    onSuccess,
  });

  const merge = useMutation({
    mutationFn: (data: RecurringMergePayload) => recurringApi.merge(data),
    onSuccess,
  });

  const remove = useMutation({
    mutationFn: (id: string) => recurringApi.delete(id),
    onSuccess,
  });

  const dismissColdStartHint = useMutation({
    mutationFn: (txnId: string) => recurringApi.dismissColdStartHint(txnId),
    onSuccess,
  });

  return {
    create,
    update,
    confirm,
    reject,
    end,
    pause,
    resume,
    setInstallment,
    linkOccurrence,
    unlinkOccurrence,
    merge,
    remove,
    dismissColdStartHint,
  };
}
