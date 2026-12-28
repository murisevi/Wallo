'use client';

import { useEffect, useState } from 'react';
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { bankingApi, mayHaveHappened, SessionChangedError } from '@/lib/api';
import { leaveForBank, type BankReturnPath } from '@/lib/banking-state';
import { forgetBankData, invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { tellOtherTabs } from '@/lib/tabs';
import type { BankConnection } from '@/types/settings';

const BANK_SYNC = ['bank-sync'];
/** Coming back to the tab sooner than this changes nothing. */
const RECHECK_MS = 5 * 60_000;
/** Most checks find recent data and end sooner than this: do not flash a message. */
const SHOW_SYNC_AFTER_MS = 400;

export function useConnections() {
  return useQuery(queries.connections());
}

/** Also the disconnected ones whose history can still be downloaded. */
export function useAllConnections() {
  return useQuery(queries.allConnections());
}

export function useInstitutions(country = 'ES') {
  return useQuery(queries.institutions(country));
}

export function useSessionClosures() {
  return useQuery(queries.closures());
}

export function useDisconnectBank() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (connectionId: string) => bankingApi.disconnect(connectionId, false),
    onSuccess: ({ history_preserved }, connectionId) => {
      void forgetBankData(queryClient, { id: connectionId, historyPreserved: history_preserved });
      tellOtherTabs('bank-disconnected');
    },
    onError: (error) => {
      if (mayHaveHappened(error)) {
        void forgetBankData(queryClient);
        tellOtherTabs('bank-disconnected');
      } else if (!(error instanceof SessionChangedError)) {
        // Another tab may have been faster.
        void invalidateAfter(queryClient, 'bankData');
      }
    },
  });
}

export function useSyncBanks() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: BANK_SYNC,
    mutationFn: () => bankingApi.sync(),
    // Also after an error: some accounts may have been updated.
    onSettled: (_answer, error) => {
      if (error instanceof SessionChangedError) return;
      void invalidateAfter(queryClient, 'bankData');
    },
  });
}

/**
 * Keep the bank data recent without the user doing anything: when the app is opened, and
 * when they come back to a tab they had left open. What was stored stays on screen
 * meanwhile. A failure is not announced here: each connection keeps its own.
 */
export function useAutomaticBankSync() {
  const queryClient = useQueryClient();
  const { mutate } = useMutation({
    mutationKey: BANK_SYNC,
    mutationFn: () => bankingApi.syncAutomatically(),
    onSuccess: ({ updated }) => {
      if (updated) void invalidateAfter(queryClient, 'bankData');
    },
  });

  useEffect(() => {
    let lastCheck: number | null = null;
    function check() {
      if (document.hidden) return;
      if (lastCheck !== null) {
        if (Date.now() - lastCheck < RECHECK_MS) return;
        // The server also syncs on its own, so there may be newer data already.
        void invalidateAfter(queryClient, 'bankData');
      }
      lastCheck = Date.now();
      mutate();
    }
    check();
    document.addEventListener('visibilitychange', check);
    return () => document.removeEventListener('visibilitychange', check);
  }, [mutate, queryClient]);
}

/** Whether new data is on its way from the banks, for any reason. */
export function useIsSyncingBanks(): boolean {
  const isSyncing = useIsMutating({ mutationKey: BANK_SYNC }) > 0;
  const [isSlow, setIsSlow] = useState(false);
  useEffect(() => {
    if (!isSyncing) return;
    const timer = setTimeout(() => setIsSlow(true), SHOW_SYNC_AFTER_MS);
    return () => {
      clearTimeout(timer);
      setIsSlow(false);
    };
  }, [isSyncing]);
  return isSyncing && isSlow;
}

/** Take the user to the bank to renew its consent, and back to `returnTo` afterwards. */
export function useRenewConsent(returnTo: BankReturnPath) {
  return useMutation({
    mutationFn: async (connection: BankConnection) =>
      leaveForBank(await bankingApi.renew(connection), returnTo),
  });
}
