import { Download, Loader2 } from 'lucide-react';
import type { BankConnection } from '@/types/settings';

interface DisconnectedBanksProps {
  connections: BankConnection[];
  exportingId: string | null;
  onDownload: (connection: BankConnection) => void;
}

/** Banks that are no longer connected and whose movements can still be downloaded. */
export function DisconnectedBanks({
  connections,
  exportingId,
  onDownload,
}: DisconnectedBanksProps) {
  if (connections.length === 0) return null;
  return (
    <div className="border-t border-gray-100 pt-4">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-gray-500">
        Historial de bancos desvinculados
      </h3>
      <p className="mt-1 text-xs text-gray-500">
        No se actualiza ni cuenta en tus totales. Solo puedes descargarlo.
      </p>
      <ul className="mt-3 space-y-2">
        {connections.map((bank) => (
          <li
            key={bank.id}
            className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-xl bg-[#FAFAFA] px-4 py-3"
          >
            <p className="min-w-0 truncate text-sm font-medium text-gray-600">
              {bank.bank_name}
              <span className="ml-2 text-[10px] font-semibold uppercase text-gray-400">
                {bank.bank_country}
              </span>
            </p>
            <button
              type="button"
              onClick={() => onDownload(bank)}
              disabled={exportingId === bank.id}
              className="inline-flex shrink-0 items-center gap-1.5 text-xs font-semibold text-[#0060ad] hover:underline disabled:opacity-50"
            >
              {exportingId === bank.id ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <Download size={12} />
              )}
              Descargar CSV
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
