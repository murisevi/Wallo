'use client';

import { useMutation, useQuery } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { queries } from '@/lib/queries';
import type { PeriodEnum } from '@/types/reports';

/** Every report of the period but the cash flow, which is at the bottom of the page. */
export function useReportsOverview(period: PeriodEnum, date: string) {
  return useQuery(queries.reportsOverview(period, date));
}

export function useCashflow(period: PeriodEnum, date: string, enabled: boolean) {
  return useQuery({ ...queries.cashflow(period, date), enabled });
}

// ---------------------------------------------------------------------------
// Export CSV — mutation that triggers a file download
// ---------------------------------------------------------------------------

export function useExportCSV() {
  return useMutation({
    meta: { isQuiet: true }, // It changes nothing.
    mutationFn: async ({ period, date }: { period: PeriodEnum; date?: string }) => {
      const params = new URLSearchParams({ period });
      if (date) params.set('date', date);

      const blob = await api.getBlob(`/reports/export-csv?${params.toString()}`);

      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      // YYYY-MM-DD, in the time zone of the user.
      const today = new Date().toLocaleDateString('sv-SE');
      a.download = `wallo_transactions_${period}_${today}.csv`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    },
  });
}
