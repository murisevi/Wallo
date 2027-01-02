'use client';

import { useEffect } from 'react';
import { takeInitialSyncMode, type SyncChannel } from '@/lib/login-sync';

/** Signed in, reloaded the page, opened the app with the session open, or came back to it. */
export type Visit = 'login' | 'reload' | 'automatic' | 'return';

/** Coming back to the tab sooner than this changes nothing. */
const RECHECK_MS = 5 * 60_000;

/** Tells when the user arrives, which is when the data has to be recent. */
export function useVisits(channel: SyncChannel, onVisit: (visit: Visit) => void): void {
  useEffect(() => {
    const mountedAt = Date.now();
    let lastVisit: number | null = null;
    function check() {
      if (document.hidden) return;
      if (lastVisit === null) {
        const mode = takeInitialSyncMode(channel);
        if (mode !== 'skip') {
          lastVisit = Date.now();
          onVisit(mode);
          return;
        }
        // A tab that was hidden all this time may have to look again already.
        lastVisit = mountedAt;
      }
      if (Date.now() - lastVisit < RECHECK_MS) return;
      lastVisit = Date.now();
      onVisit('return');
    }
    check();
    // A page that the browser kept to go back to it does not start again.
    const checkIfKept = (event: PageTransitionEvent) => {
      if (event.persisted) check();
    };
    document.addEventListener('visibilitychange', check);
    window.addEventListener('pageshow', checkIfKept);
    return () => {
      document.removeEventListener('visibilitychange', check);
      window.removeEventListener('pageshow', checkIfKept);
    };
  }, [channel, onVisit]);
}
