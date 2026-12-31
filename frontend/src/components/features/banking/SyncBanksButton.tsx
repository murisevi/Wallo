'use client';

import { RefreshCw } from 'lucide-react';
import {
  useConnections,
  useIsAskingBanks,
  useIsSyncingBanks,
  useSyncBanks,
} from '@/hooks/useConnections';
import { useMinuteTick } from '@/hooks/useMinuteTick';
import { SessionChangedError } from '@/lib/api';
import { lastBankUpdate } from '@/lib/bank-status';

/** How recent the bank data is, and a way to ask for the latest now. */
export function SyncBanksButton() {
  const { data: connections = [] } = useConnections();
  const syncBanks = useSyncBanks();
  const isSyncing = useIsSyncingBanks();
  const isAsking = useIsAskingBanks();
  const lastUpdate = lastBankUpdate(connections);
  const hasFailed = syncBanks.isError && !(syncBanks.error instanceof SessionChangedError);

  useMinuteTick();

  return (
    <div className="mt-1 ml-auto flex max-w-full flex-col items-end">
      <button
        onClick={() => syncBanks.mutate()}
        disabled={syncBanks.isPending || isAsking}
        title="Pedir ahora los últimos datos al banco"
        className="flex items-center gap-1.5 rounded-xl px-3 py-2 text-xs font-medium text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] transition-colors"
      >
        <RefreshCw size={13} className={isSyncing ? 'animate-spin' : ''} />
        {isSyncing ? 'Actualizando…' : 'Actualizar'}
      </button>
      {lastUpdate && (
        <p className="max-w-60 px-3 text-right text-[11px] text-[#5d605f]">{lastUpdate}</p>
      )}
      {hasFailed && (
        <p role="alert" className="max-w-40 px-3 text-right text-[11px] text-red-600">
          No se pudieron actualizar tus bancos. Inténtalo de nuevo.
        </p>
      )}
    </div>
  );
}
