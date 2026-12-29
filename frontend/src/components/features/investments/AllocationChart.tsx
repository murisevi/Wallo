'use client';

import { Cell, Pie, PieChart, ResponsiveContainer, Tooltip } from 'recharts';
import { Money } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { AllocationSlice } from '@/types/investments';
import { formatPercent } from './format';

const PALETTE = [
  '#0060ad',
  '#0f766e',
  '#216c36',
  '#68abff',
  '#d97706',
  '#6366f1',
  '#0284c7',
  '#b45309',
  '#64748b',
  '#94a3b8',
];

interface AllocationChartProps {
  slices: AllocationSlice[];
  baseCurrency: string;
}

interface ChartSlice {
  key: string;
  label: string;
  value: number;
  weight: number;
  color: string;
}

interface TooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: ChartSlice }>;
  baseCurrency: string;
}

function AllocationTooltip({ active, payload, baseCurrency }: TooltipProps) {
  const { money } = useAmountText();
  const slice = payload?.[0]?.payload;
  if (!active || !slice) return null;

  return (
    <div className="rounded-2xl bg-white px-4 py-3 text-xs shadow-card-md ring-1 ring-[#b0b2b1]/15">
      <p className="font-semibold text-[#303333]">{slice.label}</p>
      <p className="mt-1 tabular-nums text-[#5d605f]">
        <strong className="text-[#303333]">
          {money(slice.value, baseCurrency)}
        </strong>{' '}
        ({formatPercent(slice.weight, { decimals: 1 })})
      </p>
    </div>
  );
}

export default function AllocationChart({
  slices,
  baseCurrency,
}: AllocationChartProps) {
  const data: ChartSlice[] = slices
    .filter((s) => Number.parseFloat(s.value) > 0)
    .map((s, idx) => ({
      key: s.key,
      label: s.label,
      value: Number.parseFloat(s.value),
      weight: s.weight,
      color: PALETTE[idx % PALETTE.length],
    }));

  if (data.length === 0) {
    return (
      <div className="flex h-56 items-center justify-center text-sm text-[#5d605f]">
        Faltan datos para mostrar el reparto.
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 items-center gap-6 md:grid-cols-2">
      <div className="h-60 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie
              data={data}
              dataKey="value"
              nameKey="label"
              cx="50%"
              cy="50%"
              innerRadius={64}
              outerRadius={100}
              paddingAngle={1.5}
              stroke="#ffffff"
              strokeWidth={2}
            >
              {data.map((entry) => (
                <Cell key={entry.key} fill={entry.color} />
              ))}
            </Pie>
            <Tooltip content={<AllocationTooltip baseCurrency={baseCurrency} />} />
          </PieChart>
        </ResponsiveContainer>
      </div>

      <ul className="space-y-2.5">
        {data.map((entry) => (
          <li
            key={entry.key}
            className="flex items-center justify-between gap-3 rounded-xl bg-[#faf9f8] px-3.5 py-2.5 text-sm"
          >
            <div className="flex min-w-0 items-center gap-2.5">
              <span
                className="h-2.5 w-2.5 shrink-0 rounded-full"
                style={{ backgroundColor: entry.color }}
              />
              <span className="truncate font-medium text-[#303333]">
                {entry.label}
              </span>
            </div>
            <div className="shrink-0 text-right tabular-nums">
              <span className="font-bold text-[#303333]">
                {formatPercent(entry.weight, { decimals: 1 })}
              </span>
              <span className="ml-2 text-xs text-[#5d605f]">
                <Money value={entry.value} currency={baseCurrency} />
              </span>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}
