// frontend/src/hooks/useInvestments.ts
'use client';

import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { investmentsApi } from '@/lib/api';
import { invalidateInvestments } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import type {
  InvestmentConnectionCreate,
  InvestmentConnectionUpdate,
  InvestmentPeriod,
} from '@/types/investments';

const SYNC_POLL_MS = 3_000;
/** The user has nothing else to look at until the first report arrives. */
const FIRST_SYNC_POLL_MS = 1_500;

const connectionKey = queries.investmentConnection().queryKey;

export function useInvestmentConnection() {
  const queryClient = useQueryClient();

  const query = useQuery({
    ...queries.investmentConnection(),
    refetchInterval: ({ state: { data } }) => {
      if (data?.sync_status !== 'running') return false;
      return data.last_report_date ? SYNC_POLL_MS : FIRST_SYNC_POLL_MS;
    },
  });

  const prevSyncStatus = useRef<string | undefined>(undefined);

  useEffect(() => {
    const current = query.data?.sync_status;
    if (prevSyncStatus.current === 'running' && current === 'idle') {
      void invalidateInvestments(queryClient);
    }
    prevSyncStatus.current = current;
  }, [query.data?.sync_status, queryClient]);

  return query;
}

export function useConnectBroker() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: InvestmentConnectionCreate) => investmentsApi.connect(data),
    onSuccess: (connection) => {
      queryClient.setQueryData(connectionKey, connection);
      void invalidateInvestments(queryClient);
    },
  });
}

export function useUpdateConnection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: InvestmentConnectionUpdate) =>
      investmentsApi.updateConnection(data),
    onSuccess: (connection) => {
      queryClient.setQueryData(connectionKey, connection);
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
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ['investments'] });
      queryClient.setQueryData(connectionKey, null);
      void queryClient.invalidateQueries({ queryKey: queries.dashboard().queryKey });
    },
  });
}

export function useSyncInvestments() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => investmentsApi.sync(),
    onSuccess: (connection) => {
      queryClient.setQueryData(connectionKey, connection);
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
