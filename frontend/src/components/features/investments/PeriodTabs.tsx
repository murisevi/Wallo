'use client';

import type { InvestmentPeriod } from '@/types/investments';

const PERIODS: { value: InvestmentPeriod; label: string }[] = [
  { value: '1m', label: '1M' },
  { value: '3m', label: '3M' },
  { value: 'ytd', label: 'YTD' },
  { value: '1y', label: '1A' },
  { value: 'all', label: 'Todo' },
];

interface PeriodTabsProps {
  value: InvestmentPeriod;
  onChange: (period: InvestmentPeriod) => void;
}

export function PeriodTabs({ value, onChange }: PeriodTabsProps) {
  return (
    <div
      role="group"
      aria-label="Periodo de análisis"
      className="inline-flex items-center gap-0.5 rounded-full bg-[#f3f4f3] p-1"
    >
      {PERIODS.map((period) => {
        const active = value === period.value;
        return (
          <button
            key={period.value}
            type="button"
            onClick={() => onChange(period.value)}
            aria-pressed={active}
            className={`rounded-full px-3 py-1 text-xs font-semibold transition-colors ${
              active
                ? 'bg-[#0060ad] text-white'
                : 'text-[#5d605f] hover:text-[#303333]'
            }`}
          >
            {period.label}
          </button>
        );
      })}
    </div>
  );
}
