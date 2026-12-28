'use client';

import { useSessionClosures } from '@/hooks/useConnections';
import { closureNotices, type ClosureNotice } from '@/lib/bank-closures';
import { formatDate } from '@/lib/format';
import type { BankConnection } from '@/types/settings';

const STATUS: Record<ClosureNotice['status'], { label: string; className: string }> = {
  pending: { label: 'Cierre externo pendiente', className: 'bg-amber-100 text-amber-800' },
  failed: { label: 'Cierre externo fallido', className: 'bg-red-50 text-red-700' },
  expired: { label: 'Cierre externo caducado', className: 'bg-gray-100 text-gray-600' },
};

function detail({ status, attempts, maxAttempts, expiresAt }: ClosureNotice): string {
  if (status !== 'pending') return 'Comprueba el permiso en la web o la app de tu banco.';
  const day = formatDate(expiresAt, { day: 'numeric', month: 'long' });
  return `Intento ${attempts} de ${maxAttempts}. Seguiremos probando hasta el ${day}.`;
}

/** The sessions that Wallo has asked the provider to close and are not confirmed yet. */
export function BankClosures({ connections }: { connections: BankConnection[] }) {
  const { data: closures = [] } = useSessionClosures();
  const notices = closureNotices(closures, connections);
  if (notices.length === 0) return null;

  return (
    <div className="rounded-xl border border-amber-100 bg-amber-50/60 px-4 py-3 text-xs text-amber-900">
      <p className="font-semibold">Cierres de sesión en el proveedor bancario</p>
      <ul className="mt-2 max-h-60 space-y-2 overflow-y-auto">
        {notices.map((notice) => (
          <li key={notice.id} className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-0 truncate font-semibold">{notice.bank}</span>
            <span
              className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ${STATUS[notice.status].className}`}
            >
              {STATUS[notice.status].label}
            </span>
            <span className="basis-full">{detail(notice)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
