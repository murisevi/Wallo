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

/**
 * How recent the bank data is, and a way to ask for the latest now. `isInHero`: in one
 * line, for the green header that Inicio has on a phone.
 */
export function SyncBanksButton({ isInHero = false }: { isInHero?: boolean }) {
  const { data: connections = [] } = useConnections();
  const syncBanks = useSyncBanks();
  const isSyncing = useIsSyncingBanks();
  const isAsking = useIsAskingBanks();
  const lastUpdate = lastBankUpdate(connections);
  const hasFailed = syncBanks.isError && !(syncBanks.error instanceof SessionChangedError);

  useMinuteTick();

  const failure = 'No se pudieron actualizar tus bancos. Inténtalo de nuevo.';

  if (isInHero) {
    return (
      <>
        <button
          onClick={() => syncBanks.mutate()}
          disabled={syncBanks.isPending || isAsking}
          className="mx-auto flex min-h-11 max-w-full items-center justify-center gap-2 text-[12.5px] text-[#3c5a49]"
        >
          <RefreshCw size={14} className={`shrink-0 ${isSyncing ? 'animate-spin' : ''}`} />
          {isSyncing ? (
            <b className="font-bold">Actualizando…</b>
          ) : (
            <>
              {lastUpdate && <span className="min-w-0 font-medium">{lastUpdate}</span>}
              <b className="shrink-0 font-bold underline underline-offset-2">Actualizar</b>
            </>
          )}
        </button>
        {hasFailed && (
          <p role="alert" className="mx-auto max-w-60 text-xs font-medium text-red-700">
            {failure}
          </p>
        )}
      </>
    );
  }

  return (
    <div className="flex flex-col items-end">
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
          {failure}
        </p>
      )}
    </div>
  );
}
