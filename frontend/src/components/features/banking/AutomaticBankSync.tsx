'use client';

import { RefreshCw } from 'lucide-react';
import { useAutomaticBankSync, useIsSyncingBanks } from '@/hooks/useConnections';

/**
 * It is a component so that it runs only with the session open. `isAnnounced`: say that new
 * data is on its way, on the pages without the button that already does.
 */
export function AutomaticBankSync({ isAnnounced }: { isAnnounced: boolean }) {
  useAutomaticBankSync();
  const isSyncing = useIsSyncingBanks();
  return (
    <div
      role="status"
      className="pointer-events-none fixed inset-x-0 bottom-[calc(1rem+env(safe-area-inset-bottom))] z-30 flex justify-center px-4"
    >
      {isAnnounced && isSyncing && (
        <p className="flex items-center gap-2 rounded-full bg-white px-4 py-2 text-xs font-medium text-[#5d605f] shadow-card-lg">
          <RefreshCw size={13} className="animate-spin" />
          Actualizando con tus bancos…
        </p>
      )}
    </div>
  );
}
