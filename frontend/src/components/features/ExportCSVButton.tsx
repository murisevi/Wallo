'use client';

import { useEffect } from 'react';
import { AlertCircle, Download } from 'lucide-react';
import { useExportCSV } from '@/hooks/useReports';
import type { PeriodEnum } from '@/types/reports';

interface ExportCSVButtonProps {
  period: PeriodEnum;
  date?: string;
}

export default function ExportCSVButton({ period, date }: ExportCSVButtonProps) {
  const { mutate, reset, isPending, isError } = useExportCSV();

  useEffect(() => {
    reset();
  }, [period, date, reset]);

  return (
    <div className="flex flex-col items-end gap-2 movil:w-full movil:items-stretch">
      {isError && (
        <p
          role="alert"
          className="flex items-center gap-2 rounded-xl bg-red-50 px-3.5 py-2 text-xs font-medium text-red-700"
        >
          <AlertCircle size={14} className="shrink-0" aria-hidden="true" />
          No se pudo descargar el CSV. Inténtalo de nuevo.
        </p>
      )}
      <button
        type="button"
        onClick={() => mutate({ period, date })}
        disabled={isPending}
        className="flex items-center justify-center gap-2 rounded-full bg-[#1B4F72] px-6 py-2.5 text-sm font-semibold text-white shadow-sm transition-opacity hover:opacity-90 disabled:opacity-60 movil:min-h-11"
      >
        <Download size={16} aria-hidden="true" />
        {isPending ? 'Exportando…' : 'Exportar CSV'}
      </button>
    </div>
  );
}
