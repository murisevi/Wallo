// frontend/src/hooks/useInvestments.ts
'use client';

import { useCallback, useEffect } from 'react';
import { useIsMutating, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useVisits, type Visit } from '@/hooks/useVisits';
import { ApiError, investmentsApi, mayHaveHappened, NetworkError } from '@/lib/api';
import { getSessionMark } from '@/lib/auth';
import { forgetBrokerData, invalidateInvestments, startBrokerChange } from '@/lib/invalidation';
import { isInvestmentSyncRunning } from '@/lib/investment-sync';
import { retryInitialSync } from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import { tellOtherTabs } from '@/lib/tabs';
import type {
  InvestmentConnectionCreate,
  InvestmentConnectionUpdate,
  InvestmentPeriod,
} from '@/types/investments';

/** The layout follows its updates, whatever started them: see useAutomaticInvestmentSync. */
export function useInvestmentConnection() {
  return useQuery(queries.investmentConnection());
}

const AUTOMATIC_SYNC = ['investments', 'automatic'] as const;

/** Whether the investments are being updated, as far as this tab knows. It asks nothing. */
export function useIsSyncingInvestments(): boolean {
  const { data } = useQuery({ ...queries.investmentConnection(), enabled: false });
  const recovering = useIsMutating({ mutationKey: AUTOMATIC_SYNC }) > 0;
  return isInvestmentSyncRunning(data, recovering);
}

const pendingVisits = new WeakMap<QueryClient, { mark: string; request: Promise<void> }>();

/** The page, layout and recovery can all notice the same interrupted sync. */
export function syncInvestmentsWhenDue(client: QueryClient, mark = getSessionMark()): Promise<void> {
  // An offline mutation can resume after the session that requested it ended.
  if (!mark || mark !== getSessionMark()) return Promise.resolve();
  const pending = pendingVisits.get(client);
  if (pending?.mark === mark) return pending.request;

  const publish = startBrokerChange(client, 'automatic');
  const request = investmentsApi
    .syncAutomatically()
    .then((connection) => {
      publish(connection);
    })
    .finally(() => {
      if (pendingVisits.get(client)?.request === request) pendingVisits.delete(client);
    });
  pendingVisits.set(client, { mark, request });
  return request;
}

export function useSyncInvestmentsWhenDue() {
  const queryClient = useQueryClient();
  const { mutate } = useMutation({
    mutationKey: AUTOMATIC_SYNC,
    mutationFn: ({ mark }: { mark: string | null; visit: Visit }) =>
      syncInvestmentsWhenDue(queryClient, mark),
    // Like the one of the banks, it can wait for the connection.
    networkMode: 'online',
    meta: { isQuiet: true },
    onError: (error, { mark, visit }) => {
      if (visit !== 'return' && mark === getSessionMark() && error instanceof NetworkError) {
        retryInitialSync('investments');
      }
    },
  });
  return useCallback((visit: Visit) => mutate({ visit, mark: getSessionMark() }), [mutate]);
}

/**
 * Keep the investments recent from any section, like the bank data. It is also the only
 * one that waits for an update to end, to show what it brought.
 */
export function useAutomaticInvestmentSync() {
  const queryClient = useQueryClient();
  const syncWhenDue = useSyncInvestmentsWhenDue();
  useVisits('investments', syncWhenDue);

  const { data } = useQuery(queries.runningInvestmentSync());
  // Interrupted, by a restart of the server for example. It is asked for once each time.
  const isInterrupted = data?.sync_status === 'running' && data.needs_sync;
  useEffect(() => {
    if (!isInterrupted) return;
    const latest = queryClient.getQueryData(queries.investmentConnection().queryKey);
    if (latest?.sync_status === 'running' && latest.needs_sync) syncWhenDue('return');
  }, [isInterrupted, syncWhenDue, queryClient]);
}

export function useConnectBroker() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: InvestmentConnectionCreate) => investmentsApi.connect(data),
    onMutate: () => startBrokerChange(queryClient),
    onSuccess: (connection, _data, publish) => {
      if (publish(connection)) void invalidateInvestments(queryClient);
    },
  });
}

interface ConnectionChange {
  data: InvestmentConnectionUpdate;
  /** What is stored comes from another query, or the last sync failed: download it again. */
  resync: boolean;
}

export function useUpdateConnection() {
  const queryClient = useQueryClient();
  const { mutate: sync } = useSyncInvestments();
  return useMutation({
    mutationFn: ({ data }: ConnectionChange) => investmentsApi.updateConnection(data),
    onMutate: () => startBrokerChange(queryClient),
    onSuccess: (connection, { resync }, publish) => {
      if (!publish(connection)) return;
      // Here, and not in who asks for it: its window or its page may be gone by now.
      if (resync) sync();
      void queryClient.invalidateQueries({
        queryKey: queries.investmentInsights().queryKey,
      });
    },
  });
}

export function useDisconnectBroker() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => investmentsApi.disconnect(),
    onMutate: () => startBrokerChange(queryClient),
    onSuccess: (_answer, _data, publish) => {
      publish(null);
      tellOtherTabs('broker-disconnected');
    },
    onError: (error) => {
      if (!mayHaveHappened(error)) return;
      void forgetBrokerData(queryClient);
      tellOtherTabs('broker-disconnected');
    },
  });
}

export function useSyncInvestments() {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { isQuiet: true }, // The connection says how it went.
    mutationFn: () => investmentsApi.sync(),
    onMutate: () => startBrokerChange(queryClient),
    onSuccess: (connection, _data, publish) => {
      publish(connection);
    },
    onError: (error) => {
      // The page may already be gone when we learn that a sync was started elsewhere.
      if ((error instanceof ApiError && error.status === 409) || mayHaveHappened(error)) {
        void queryClient.invalidateQueries({ queryKey: queries.investmentConnection().queryKey });
      }
    },
  });
}

export function useInvestmentOverview(period: InvestmentPeriod) {
  return useQuery(queries.investmentOverview(period));
}

export function useInvestmentPerformance(period: InvestmentPeriod) {
  return useQuery(queries.investmentPerformance(period));
}

export function useInvestmentPortfolio() {
  return useQuery(queries.investmentPortfolio());
}

export function useInvestmentCashflows() {
  return useQuery(queries.investmentCashflows());
}

export function useInvestmentActivity(page: number, pageSize = 20) {
  return useQuery(queries.investmentActivity(page, pageSize));
}

export function useInvestmentInsights() {
  return useQuery(queries.investmentInsights());
}
