'use client';

import { AlertTriangle } from 'lucide-react';
import { useConnections, useRenewConsent } from '@/hooks/useConnections';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useMinuteTick } from '@/hooks/useMinuteTick';
import { bankNotice } from '@/lib/bank-status';

/** What needs the user's attention: consents that end and banks that do not answer. */
export function BankNotices() {
  const { data: connections = [] } = useConnections();
  const renew = useRenewConsent('/dashboard');
  const { sentence, problem } = useAmountText();
  useMinuteTick();
  const notices = connections.flatMap((connection) => bankNotice(connection) ?? []);
  if (notices.length === 0) return null;

  return (
    <div className="space-y-3">
      {notices.map(({ connection, severity, message, canRenew }) => (
        <div
          key={connection.id}
          role="status"
          className={`flex flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl px-5 py-4 text-sm ${
            severity === 'error' ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-800'
          }`}
        >
          <AlertTriangle size={16} className="shrink-0" />
          <p className="min-w-0 flex-1 basis-48">{sentence(message)}</p>
          {canRenew && (
            <button
              onClick={() => renew.mutate(connection)}
              disabled={renew.isPending}
              className="shrink-0 rounded-full bg-white px-4 py-1.5 text-xs font-bold shadow-sm hover:opacity-80 disabled:opacity-50 transition-opacity"
            >
              Renovar permiso
            </button>
          )}
        </div>
      ))}
      {renew.isError && (
        <p className="px-5 text-xs text-red-600">
          No se pudo abrir la página del banco. {problem(renew.error.message)}
        </p>
      )}
    </div>
  );
}
