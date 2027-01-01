'use client';

import { AlertTriangle, Clock, RefreshCw, Settings, Settings2 } from 'lucide-react';
import { HeaderAction } from '@/components/features/mobile/MobileHeader';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { InvestmentConnectionResponse } from '@/types/investments';
import { formatDayMonth } from './format';

interface ConnectionStatusProps {
  connection: InvestmentConnectionResponse;
  onSync: () => void;
  onManage: () => void;
  isSyncing: boolean;
  syncError: string | null;
}

export function ConnectionStatus({
  connection,
  onSync,
  onManage,
  isSyncing: running,
  syncError,
}: ConnectionStatusProps) {
  const { problem } = useAmountText();
  const hasBlockingError = connection.status === 'error';

  return (
    <div className="space-y-4">
      {/* Title + actions row */}
      <HeaderAction label="Gestionar conexión" icon={Settings} onClick={onManage} />
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between movil:flex-row movil:items-center movil:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-2xl font-bold tracking-tight text-[#303333] sm:text-3xl movil:sr-only">
              Inversiones
            </h1>
            {connection.is_demo && (
              <span className="rounded-full bg-[#e8f0f8] px-3 py-0.5 text-xs font-semibold text-[#0060ad]">
                Modo demostración
              </span>
            )}
          </div>
          <p className="mt-1 text-sm text-[#5d605f]">
            {connection.last_report_date
              ? `Datos a cierre de ${formatDayMonth(connection.last_report_date)}`
              : 'Sin datos importados todavía'}
            {running && ' · Actualizando…'}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onSync}
            disabled={running}
            className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-4 py-2 text-sm font-semibold text-white hover:opacity-95 disabled:opacity-60 transition-opacity"
          >
            <RefreshCw size={15} className={running ? 'animate-spin' : ''} />
            {running ? 'Actualizando…' : 'Actualizar'}
          </button>
          <button
            type="button"
            onClick={onManage}
            className="inline-flex items-center gap-1.5 rounded-full bg-[#f3f4f3] px-4 py-2 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors movil:hidden"
            title="Gestionar conexión"
          >
            <Settings2 size={15} />
            <span className="hidden sm:inline">Conexión</span>
          </button>
        </div>
      </div>

      {/* Blocking error banner (when data already exists) */}
      {hasBlockingError && (
        <div
          role="alert"
          className="flex flex-col gap-3 rounded-2xl bg-amber-50 px-5 py-4 text-sm text-amber-900 sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex items-start gap-3">
            <AlertTriangle size={18} className="mt-0.5 shrink-0 text-amber-600" />
            <div>
              <p className="font-semibold">No se ha podido actualizar la conexión</p>
              <p className="mt-0.5 text-amber-800">
                {problem(
                  connection.last_error_message ??
                    'Revisa el token y el ID de consulta en Interactive Brokers.',
                )}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onManage}
            className="shrink-0 self-start rounded-full bg-amber-900 px-4 py-2 text-xs font-semibold text-white hover:bg-amber-950 transition-colors sm:self-center"
          >
            Actualizar token
          </button>
        </div>
      )}

      {/* Non-blocking temporary error or manual sync error */}
      {!hasBlockingError && (syncError || connection.last_error_message) && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-2xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#5d605f]"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0 text-amber-600" />
          <span>{problem(syncError ?? connection.last_error_message ?? '')}</span>
        </div>
      )}

      {/* Backfill in progress note */}
      {connection.last_report_date && !connection.history_complete && (
        <div className="flex items-center gap-2 rounded-2xl bg-[#e8f0f8]/70 px-4 py-2.5 text-xs font-medium text-[#0060ad]">
          <Clock size={14} className="shrink-0" />
          <span>Seguimos cargando años anteriores.</span>
        </div>
      )}
    </div>
  );
}
