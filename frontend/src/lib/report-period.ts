import type { PeriodEnum, ViewPeriod } from '@/types/reports';

export const DEFAULT_VIEW_PERIOD: ViewPeriod = 'quarter';

export interface ReportParams {
  period: PeriodEnum;
  /** ISO date inside the period. */
  date: string;
}

/** The API parameters of the period on screen. `weekFilter` is 1-indexed. */
export function reportParams(
  viewPeriod: ViewPeriod,
  refDate: Date,
  weekFilter: number | null,
): ReportParams {
  const year = refDate.getFullYear();
  const month = String(refDate.getMonth() + 1).padStart(2, '0');
  if (weekFilter !== null) {
    const day = String((weekFilter - 1) * 7 + 1).padStart(2, '0');
    return { period: 'week', date: `${year}-${month}-${day}` };
  }
  return { period: viewPeriod, date: `${year}-${month}-01` };
}

/**
 * Move the reference date one period backward or forward, anchored on day 1 so
 * shorter months or leap days never overflow and skip or repeat a period.
 */
export function movePeriod(
  period: ViewPeriod,
  refDate: Date,
  direction: -1 | 1,
): Date {
  const year = refDate.getFullYear();
  const month = refDate.getMonth();
  if (period === 'month') return new Date(year, month + direction, 1);
  if (period === 'quarter') return new Date(year, month + direction * 3, 1);
  return new Date(year + direction, month, 1);
}

export function currentReportParams(): ReportParams {
  return reportParams(DEFAULT_VIEW_PERIOD, new Date(), null);
}

/**
 * Filename for the exported CSV, carrying the actual exported period instead of today's date.
 * Mirrors backend `app.reports.service.csv_filename`.
 */
export function csvFilename(period: PeriodEnum, refDateStr?: string): string {
  const iso = refDateStr || new Date().toLocaleDateString('sv-SE');
  const [yearStr, monthStr, dayStr] = iso.split('-');
  const year = Number(yearStr);
  const month = Number(monthStr);
  const day = Number(dayStr);

  if (period === 'year') return `wallo_movimientos_${year}.csv`;
  if (period === 'quarter') {
    const quarter = Math.floor((month - 1) / 3) + 1;
    return `wallo_movimientos_${year}-T${quarter}.csv`;
  }
  if (period === 'month') {
    return `wallo_movimientos_${year}-${String(month).padStart(2, '0')}.csv`;
  }
  // week: 7-day block (1-7, 8-14, 15-21, 22-end)
  const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const startDay = Math.floor((day - 1) / 7) * 7 + 1;
  const endDay = Math.min(startDay + 6, lastDay);
  const pad = (n: number) => String(n).padStart(2, '0');
  const prefix = `${year}-${pad(month)}`;
  return `wallo_movimientos_${prefix}-${pad(startDay)}_${prefix}-${pad(endDay)}.csv`;
}
