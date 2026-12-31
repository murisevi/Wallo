'use client';

import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useConnections, useIsSyncingBanks, useSyncBanks } from '@/hooks/useConnections';
import { SessionChangedError } from '@/lib/api';
import { lastBankUpdate } from '@/lib/bank-status';
import { relativeTime } from '@/lib/format';

/** How recent the bank data is, and a way to ask for the latest now. */
export function SyncBanksButton() {
  const { data: connections = [] } = useConnections();
  const syncBanks = useSyncBanks();
  const isSyncing = useIsSyncingBanks();
  const lastUpdate = lastBankUpdate(connections);
  const hasFailed = syncBanks.isError && !(syncBanks.error instanceof SessionChangedError);

  // "Hace 5 min" stops being true by itself.
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick((tick) => tick + 1), 60_000);
    return () => clearInterval(timer);
  }, []);

  return (
    <div className="mt-1 ml-auto flex max-w-full flex-col items-end">
      <button
        onClick={() => syncBanks.mutate()}
        disabled={syncBanks.isPending || isSyncing}
        title="Pedir ahora los últimos datos al banco"
        className="flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs font-medium text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] transition-colors"
      >
        <RefreshCw size={13} className={isSyncing ? 'animate-spin' : ''} />
        {isSyncing ? 'Actualizando…' : 'Actualizar'}
      </button>
      {lastUpdate && (
        <p className="px-3 text-[11px] text-[#5d605f]">
          Actualizado {relativeTime(lastUpdate).toLowerCase()}
        </p>
      )}
      {hasFailed && (
        <p role="alert" className="max-w-40 px-3 text-right text-[11px] text-red-600">
          No se pudieron actualizar tus bancos. Inténtalo de nuevo.
        </p>
      )}
    </div>
  );
}
