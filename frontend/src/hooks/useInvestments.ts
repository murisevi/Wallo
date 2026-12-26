// frontend/src/hooks/useInvestments.ts
'use client';

import { useEffect, useRef } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { investmentsApi } from '@/lib/api';
import type {
  InvestmentConnectionCreate,
  InvestmentConnectionUpdate,
  InvestmentPeriod,
} from '@/types/investments';

const STALE_TIME_MS = 60_000;
const SYNC_POLL_MS = 3_000;

export function useInvestmentConnection() {
  const queryClient = useQueryClient();

  const query = useQuery({
    queryKey: ['investments', 'connection'],
    queryFn: () => investmentsApi.getConnection(),
    refetchInterval: (q) =>
      q.state.data?.sync_status === 'running' ? SYNC_POLL_MS : false,
  });

  const prevSyncStatus = useRef<string | undefined>(undefined);

  useEffect(() => {
    const current = query.data?.sync_status;
    if (prevSyncStatus.current === 'running' && current === 'idle') {
      queryClient.invalidateQueries({ queryKey: ['investments'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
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
      queryClient.setQueryData(['investments', 'connection'], connection);
      queryClient.invalidateQueries({ queryKey: ['investments'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
    },
  });
}

export function useUpdateConnection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: InvestmentConnectionUpdate) =>
      investmentsApi.updateConnection(data),
    onSuccess: (connection) => {
      queryClient.setQueryData(['investments', 'connection'], connection);
      queryClient.invalidateQueries({ queryKey: ['investments', 'insights'] });
    },
  });
}

export function useDisconnectBroker() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => investmentsApi.disconnect(),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ['investments'] });
      queryClient.setQueryData(['investments', 'connection'], null);
      queryClient.invalidateQueries({ queryKey: ['dashboard'] });
    },
  });
}

export function useSyncInvestments() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => investmentsApi.sync(),
    onSuccess: (connection) => {
      queryClient.setQueryData(['investments', 'connection'], connection);
    },
  });
}

export function useInvestmentOverview(period: InvestmentPeriod, enabled = true) {
  return useQuery({
    queryKey: ['investments', 'overview', period],
    queryFn: () => investmentsApi.getOverview(period),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentPerformance(period: InvestmentPeriod, enabled = true) {
  return useQuery({
    queryKey: ['investments', 'performance', period],
    queryFn: () => investmentsApi.getPerformance(period),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentPositions(enabled = true) {
  return useQuery({
    queryKey: ['investments', 'positions'],
    queryFn: () => investmentsApi.getPositions(),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentAllocation(enabled = true) {
  return useQuery({
    queryKey: ['investments', 'allocation'],
    queryFn: () => investmentsApi.getAllocation(),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentIncome(enabled = true) {
  return useQuery({
    queryKey: ['investments', 'income'],
    queryFn: () => investmentsApi.getIncome(),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentCosts(enabled = true) {
  return useQuery({
    queryKey: ['investments', 'costs'],
    queryFn: () => investmentsApi.getCosts(),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentActivity(page: number, enabled = true, pageSize = 20) {
  return useQuery({
    queryKey: ['investments', 'activity', page, pageSize],
    queryFn: () => investmentsApi.getActivity(page, pageSize),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}

export function useInvestmentInsights(enabled = true) {
  return useQuery({
    queryKey: ['investments', 'insights'],
    queryFn: () => investmentsApi.getInsights(),
    enabled,
    staleTime: STALE_TIME_MS,
  });
}
