import type { QueryClient } from '@tanstack/react-query';
import { authApi, UNAUTHORIZED_EVENT } from '@/lib/api';
import { changesToken, clearToken, getSessionMark, getToken, setToken } from '@/lib/auth';
import { clearPendingBankStates } from '@/lib/banking-state';
import {
  forgetBankData,
  forgetBrokerData,
  invalidateAfter,
  invalidateInvestments,
} from '@/lib/invalidation';
import { clearLoginSyncState } from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import { newsFromTab } from '@/lib/tabs';
import { clearTransactionViewHistory } from '@/lib/transactions-view';

/** Only the most recent authentication attempt may update this provider. */
export function createAuthAttempts() {
  let generation = 0;
  return {
    invalidate() {
      generation++;
    },
    async run<T>(request: () => Promise<T>, accept: (result: T) => void): Promise<void> {
      const attempt = ++generation;
      const token = getToken();
      const current = () => generation === attempt && getToken() === token;
      let result: T;
      try {
        result = await request();
      } catch (error) {
        if (current()) throw error;
        return;
      }
      if (current()) accept(result);
    },
  };
}

/**
 * Everything in the query cache and every trip to a bank belongs to one session. These
 * are the only ways of changing it. Clearing the cache also aborts the requests in
 * flight, and lib/api.ts rejects the answers to a token that is no longer in use.
 */

/** Someone signs in. */
export function startSession(queryClient: QueryClient, token: string): void {
  clearPendingBankStates();
  clearTransactionViewHistory();
  queryClient.clear();
  setToken(token);
}

/** The same user goes on with another token, after changing the password. */
export function rotateSession(queryClient: QueryClient, token: string): void {
  // The server ties the trips to the bank to the session that has just been revoked.
  clearPendingBankStates();
  // The data is still theirs, but what was on its way would be rejected.
  void queryClient.cancelQueries();
  setToken(token);
  void queryClient.invalidateQueries();
}

/** The session is over, whoever ended it. */
export function endSession(queryClient: QueryClient): void {
  clearPendingBankStates();
  clearLoginSyncState();
  clearTransactionViewHistory();
  clearToken();
  queryClient.clear();
}

/**
 * The user signs out. In this browser it is immediate, whatever happens with the server.
 * Says whether the server confirmed that it has revoked the session.
 */
export function signOut(queryClient: QueryClient): Promise<boolean> {
  const token = getToken();
  endSession(queryClient);
  return token ? authApi.revoke(token) : Promise.resolve(true);
}

interface SessionListener {
  /** The server no longer accepts the session. */
  onExpired: () => void;
  /** Another tab changed it: there may be another user, a new token or nobody. */
  onChanged: () => void;
}

/** Follow what the server and the other tabs do. Returns how to stop. */
export function watchSession(
  queryClient: QueryClient,
  { onExpired, onChanged }: SessionListener,
): () => void {
  let markWhenHidden: string | null = null;

  function handleChange() {
    clearPendingBankStates();
    clearTransactionViewHistory();
    queryClient.clear();
    onChanged();
  }
  function handleUnauthorized() {
    endSession(queryClient);
    onExpired();
  }
  function handleStorage(event: StorageEvent) {
    if (changesToken(event)) return handleChange();
    const news = newsFromTab(event);
    if (news === 'bank-disconnected') void forgetBankData(queryClient);
    if (news === 'broker-disconnected') void forgetBrokerData(queryClient);
    if (news === 'bank-synced') void invalidateAfter(queryClient, 'bankData');
    if (news === 'investments-synced') {
      void invalidateInvestments(queryClient);
      // It says until which day there is data, and only the other tab was following it.
      void queryClient.invalidateQueries({ queryKey: queries.investmentConnection().queryKey });
    }
  }
  // A page kept by the browser to go back to it (from the bank, for example) hears
  // nothing of what the other tabs do meanwhile.
  function handleHide() {
    markWhenHidden = getSessionMark();
  }
  function handleShow(event: PageTransitionEvent) {
    if (event.persisted && getSessionMark() !== markWhenHidden) handleChange();
  }

  window.addEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
  window.addEventListener('storage', handleStorage);
  window.addEventListener('pagehide', handleHide);
  window.addEventListener('pageshow', handleShow);
  return () => {
    window.removeEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
    window.removeEventListener('storage', handleStorage);
    window.removeEventListener('pagehide', handleHide);
    window.removeEventListener('pageshow', handleShow);
  };
}
