'use client';

import { useEffect } from 'react';
import { takeInitialSyncMode, type SyncChannel } from '@/lib/login-sync';

/** Signed in, opened the app with the session already open, or came back to its tab. */
export type Visit = 'login' | 'automatic' | 'return';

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
    document.addEventListener('visibilitychange', check);
    return () => document.removeEventListener('visibilitychange', check);
  }, [channel, onVisit]);
}
