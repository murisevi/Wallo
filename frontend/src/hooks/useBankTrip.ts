'use client';

import { useCallback, useEffect, useRef } from 'react';
import { leaveForBank, type BankReturnPath } from '@/lib/banking-state';
import type { ConnectBankResponse } from '@/types';

/**
 * Take the user to the page of a bank, and back to `returnTo` afterwards. Only from where
 * they asked for it: if they have left it when the address arrives, they stay where they are.
 */
export function useBankTrip(returnTo: BankReturnPath) {
  // One for each time that it is shown: coming back to it does not take up the old trip.
  const visit = useRef<object | null>(null);
  useEffect(() => {
    visit.current = {};
    return () => {
      visit.current = null;
    };
  }, []);

  return useCallback(
    async (ask: () => Promise<ConnectBankResponse>): Promise<void> => {
      const askedIn = visit.current;
      const { pathname } = window.location;
      const answer = await ask();
      // Going back changes the address first, and the page when the other one is ready.
      const isStillHere = askedIn === visit.current && pathname === window.location.pathname;
      if (askedIn && isStillHere) leaveForBank(answer, returnTo);
    },
    [returnTo],
  );
}
