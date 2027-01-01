'use client';

import { useCallback, useEffect, useReducer } from 'react';
import { whenUnguarded } from '@/lib/back-guard';
import { transactionsViewHistory as viewHistory, type Sheet } from '@/lib/transactions-view';

// One function: two reasons to close the same sheet go back once.
const leaveSheet = () => viewHistory.closeSheet(window);

/**
 * What this step of the history remembers, and its sheet: on a phone, opening one is one more
 * step, so that going back closes it. `query` is what the address has, without "?".
 */
export function useSheetSteps(pathname: string, query = '', merchantOf?: string) {
  const historyState = typeof window !== 'undefined' ? window.history.state : null;
  const entry = viewHistory.resolve(historyState, merchantOf);

  // Neither opening a sheet nor closing it changes the address, so Next says nothing then.
  const [, readHistory] = useReducer((count: number) => count + 1, 0);
  useEffect(() => {
    whenUnguarded(() => viewHistory.leaveForgottenSheet(window));
  }, []);
  useEffect(() => {
    function handlePopState() {
      const { location } = window;
      const isHere = location.pathname === pathname;
      if (isHere && new URLSearchParams(location.search).toString() === query) readHistory();
    }
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [pathname, query]);

  const openSheet = useCallback((sheet: Sheet) => {
    whenUnguarded(() => {
      viewHistory.openSheet(window, sheet);
      readHistory();
    });
  }, []);
  const closeSheet = useCallback(
    (options?: { force: true }) => whenUnguarded(leaveSheet, options),
    [],
  );
  return { entry, openSheet, closeSheet };
}
