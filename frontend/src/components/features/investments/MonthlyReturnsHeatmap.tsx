'use client';

import type { MonthlyReturn } from '@/types/investments';
import { formatPercent } from './format';

const MONTH_LABELS = [
  'Ene',
  'Feb',
  'Mar',
  'Abr',
  'May',
  'Jun',
  'Jul',
  'Ago',
  'Sep',
  'Oct',
  'Nov',
  'Dic',
];

interface MonthlyReturnsHeatmapProps {
  monthly: MonthlyReturn[];
}

function cellClasses(value: number | undefined): string {
  if (value === undefined) return 'bg-[#faf9f8] text-[#9ca3af]';
  if (value >= 0.05) return 'bg-[#1f6b36]/20 text-[#185229] font-semibold';
  if (value >= 0.02) return 'bg-[#216c36]/12 text-[#216c36] font-medium';
  if (value > 0) return 'bg-[#e9f7ec] text-[#216c36]';
  if (value <= -0.05) return 'bg-red-200/80 text-red-900 font-semibold';
  if (value <= -0.02) return 'bg-red-100 text-red-800 font-medium';
  if (value < 0) return 'bg-red-50 text-red-700';
  return 'bg-[#f3f4f3] text-[#5d605f]';
}

export function MonthlyReturnsHeatmap({ monthly }: MonthlyReturnsHeatmapProps) {
  if (monthly.length === 0) {
    return (
      <p className="py-8 text-center text-sm text-[#5d605f]">
        Faltan datos para mostrar el mapa de calor mensual.
      </p>
    );
  }

  const byYear = new Map<number, Map<number, number>>();
  for (const entry of monthly) {
    let months = byYear.get(entry.year);
    if (!months) {
      months = new Map<number, number>();
      byYear.set(entry.year, months);
    }
    months.set(entry.month, entry.value);
  }

  const years = Array.from(byYear.keys()).sort((a, b) => b - a);

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[680px] border-separate border-spacing-1 text-center text-xs">
        <thead>
          <tr>
            <th className="py-1.5 text-left font-semibold text-[#5d605f]">Año</th>
            {MONTH_LABELS.map((label) => (
              <th key={label} className="py-1.5 font-semibold text-[#5d605f]">
                {label}
              </th>
            ))}
            <th className="py-1.5 font-semibold text-[#303333]">Total</th>
          </tr>
        </thead>
        <tbody>
          {years.map((year) => {
            const months = byYear.get(year)!;
            const values = Array.from(months.values());
            const yearReturn =
              values.reduce((acc, v) => acc * (1 + v), 1) - 1;
            return (
              <tr key={year}>
                <td className="py-2 pr-2 text-left font-bold text-[#303333]">
                  {year}
                </td>
                {Array.from({ length: 12 }, (_, idx) => {
                  const val = months.get(idx + 1);
                  return (
                    <td
                      key={idx + 1}
                      className={`rounded-lg px-1.5 py-2 tabular-nums ${cellClasses(val)}`}
                    >
                      {val === undefined
                        ? '—'
                        : formatPercent(val, { signed: true, decimals: 1 })}
                    </td>
                  );
                })}
                <td
                  className={`rounded-lg px-2 py-2 tabular-nums font-bold ${cellClasses(yearReturn)}`}
                >
                  {formatPercent(yearReturn, { signed: true, decimals: 1 })}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
