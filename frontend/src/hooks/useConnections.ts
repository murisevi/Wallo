'use client';

import { useCallback, useEffect, useState } from 'react';
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useBankTrip } from '@/hooks/useBankTrip';
import { useVisits, type Visit } from '@/hooks/useVisits';
import { bankingApi, mayHaveHappened, SessionChangedError } from '@/lib/api';
import { getSessionMark } from '@/lib/auth';
import { isServerSyncing } from '@/lib/bank-status';
import { BANK_SYNC, syncBanksNow, syncBanksOnVisit, type BankVisit } from '@/lib/bank-sync';
import type { BankReturnPath } from '@/lib/banking-state';
import { finishBankSync, forgetBankData, invalidateAfter } from '@/lib/invalidation';
import { startedAt } from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import { tellOtherTabs } from '@/lib/tabs';
import type { BankConnection } from '@/types/settings';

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
    meta: { isQuiet: true }, // Each connection says how it went.
    mutationFn: () => syncBanksNow(queryClient),
    onSuccess: (result) => {
      if (result === 'updated') finishBankSync(queryClient);
    },
    onError: (error) => {
      // Some accounts may have been updated.
      if (!(error instanceof SessionChangedError)) void invalidateAfter(queryClient, 'bankData');
    },
  });
}

/**
 * Keep the bank data recent without the user pressing anything: when they sign in, reload
 * the page or open the app, and when they come back to a tab they had left open. What was
 * stored stays on screen meanwhile. A failure is not announced here: each connection keeps
 * its own. Returns how to do the same as a reload without leaving the page, which does
 * nothing and says so if new data is already on its way.
 */
export function useAutomaticBankSync(): () => boolean {
  const queryClient = useQueryClient();
  const { mutate } = useMutation({
    mutationKey: BANK_SYNC,
    mutationFn: (visit: BankVisit) => syncBanksOnVisit(queryClient, visit),
    // Nobody is waiting for it, and it changes nothing of the user: it can leave later.
    networkMode: 'online',
    meta: { isQuiet: true },
    onSuccess: (result) => {
      if (result === 'updated') finishBankSync(queryClient);
    },
    onError: (error) => {
      if (mayHaveHappened(error)) void invalidateAfter(queryClient, 'bankData');
    },
  });

  const sync = useCallback(
    (visit: Visit) => {
      // The server also syncs on its own, so there may be newer data already.
      if (visit === 'return') void invalidateAfter(queryClient, 'bankData');
      mutate({ visit, at: startedAt(visit), mark: getSessionMark() });
    },
    [mutate, queryClient],
  );
  useVisits('banking', sync);

  const isAsking = useIsMutating({ mutationKey: BANK_SYNC }) > 0;
  const running = queries.runningBankSync();
  // While this tab waits for its own answer, there is nothing else to follow.
  useQuery({ ...running, refetchInterval: isAsking ? false : running.refetchInterval });

  return useCallback(() => {
    const connections = queryClient.getQueryData(queries.connections().queryKey);
    const isBusy = queryClient.isMutating({ mutationKey: BANK_SYNC }) > 0;
    if (isBusy || isServerSyncing(connections)) return false;
    void invalidateAfter(queryClient, 'bankData');
    mutate({ visit: 'reload', at: Date.now(), mark: getSessionMark() });
    return true;
  }, [mutate, queryClient]);
}

/** True only for what takes long enough to be worth saying. */
function useSlow(isActive: boolean): boolean {
  const [isSlow, setIsSlow] = useState(false);
  useEffect(() => {
    if (!isActive) return;
    const timer = setTimeout(() => setIsSlow(true), SHOW_SYNC_AFTER_MS);
    return () => {
      clearTimeout(timer);
      setIsSlow(false);
    };
  }, [isActive]);
  return isActive && isSlow;
}

/** Whether this tab is waiting for the banks. */
export function useIsAskingBanks(): boolean {
  return useSlow(useIsMutating({ mutationKey: BANK_SYNC }) > 0);
}

/** Whether new data is on its way from the banks, for any reason. It asks nothing. */
export function useIsSyncingBanks(): boolean {
  const isAsking = useIsMutating({ mutationKey: BANK_SYNC }) > 0;
  const { data } = useQuery({ ...queries.connections(), enabled: false });
  return useSlow(isAsking || isServerSyncing(data));
}

/** Take the user to the bank to renew its consent, and back to `returnTo` afterwards. */
export function useRenewConsent(returnTo: BankReturnPath) {
  const goToBank = useBankTrip(returnTo);
  return useMutation({
    // Leaving the page gives it up, so its result is nobody's.
    meta: { isQuiet: true },
    mutationFn: (connection: BankConnection) => goToBank(() => bankingApi.renew(connection)),
  });
}
