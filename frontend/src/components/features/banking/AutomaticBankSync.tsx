'use client';

import { useCallback } from 'react';
import { RefreshCw } from 'lucide-react';
import { useAutomaticBankSync, useIsSyncingBanks } from '@/hooks/useConnections';
import { useSyncInvestmentsWhenDue } from '@/hooks/useInvestments';
import { usePullToReload } from '@/hooks/usePullToReload';

/**
 * It is a component so that it runs only with the session open. `isAnnounced`: say that new
 * data is on its way, on the pages without the button that already does.
 */
export function AutomaticBankSync({ isAnnounced }: { isAnnounced: boolean }) {
  const reloadBanks = useAutomaticBankSync();
  const syncInvestments = useSyncInvestmentsWhenDue();
  usePullToReload(
    useCallback(() => {
      if (reloadBanks()) syncInvestments('reload');
    }, [reloadBanks, syncInvestments]),
  );
  const isSyncing = useIsSyncingBanks();
  return (
    <div
      role="status"
      className="pointer-events-none fixed inset-x-0 translate-y-(--lift-bottom) bottom-[calc(1rem+var(--safe-bottom))] z-30 flex justify-center px-4 movil:top-[calc(var(--safe-top)+3.5rem)] movil:z-10 movil:bottom-auto"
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
