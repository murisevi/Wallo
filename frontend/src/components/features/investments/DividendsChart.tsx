'use client';

import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { MonthlyIncome } from '@/types/investments';
import { formatMonthYear } from './format';

interface DividendsChartProps {
  monthly: MonthlyIncome[];
  baseCurrency: string;
}

interface BarDatum {
  month: string;
  label: string;
  net: number;
  withheld: number;
  gross: number;
}

interface TooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: BarDatum }>;
  baseCurrency: string;
}

function DividendsTooltip({ active, payload, baseCurrency }: TooltipProps) {
  const { money } = useAmountText();
  const datum = payload?.[0]?.payload;
  if (!active || !datum) return null;

  return (
    <div className="rounded-2xl bg-white px-4 py-3 text-xs shadow-card-md ring-1 ring-[#b0b2b1]/15">
      <p className="font-semibold capitalize text-[#303333]">{datum.label}</p>
      <div className="mt-2 space-y-1 tabular-nums">
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-[#5d605f]">
            <span className="h-2 w-2 rounded-full bg-[#216c36]" />
            Neto
          </span>
          <span className="font-bold text-[#303333]">
            {money(datum.net, baseCurrency)}
          </span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-[#5d605f]">
            <span className="h-2 w-2 rounded-full bg-[#d97706]" />
            Retención
          </span>
          <span className="font-medium text-[#5d605f]">
            {money(datum.withheld, baseCurrency)}
          </span>
        </div>
        <div className="flex items-center justify-between gap-4 border-t border-[#f3f4f3] pt-1">
          <span className="text-[#5d605f]">Bruto</span>
          <span className="font-semibold text-[#303333]">
            {money(datum.gross, baseCurrency)}
          </span>
        </div>
      </div>
    </div>
  );
}

export default function DividendsChart({
  monthly,
  baseCurrency,
}: DividendsChartProps) {
  const { money } = useAmountText();
  const data: BarDatum[] = monthly.map((m) => ({
    month: m.month,
    label: formatMonthYear(m.month),
    net: Math.max(0, Number.parseFloat(m.net)),
    withheld: Math.max(0, Number.parseFloat(m.withheld)),
    gross: Number.parseFloat(m.gross),
  }));

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-end gap-4 text-xs text-[#5d605f]">
        <span className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-[#216c36]" />
          Neto
        </span>
        <span className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm bg-[#d97706]" />
          Retención
        </span>
      </div>

      <ResponsiveContainer width="100%" height={240}>
        <BarChart
          data={data}
          margin={{ top: 8, right: 8, bottom: 0, left: 4 }}
        >
          <CartesianGrid
            strokeDasharray="3 3"
            stroke="#edeeed"
            vertical={false}
          />
          <XAxis
            dataKey="label"
            minTickGap={20}
            tick={{ fontSize: 11, fill: '#5d605f' }}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            tick={{ fontSize: 11, fill: '#5d605f' }}
            axisLine={false}
            tickLine={false}
            width={62}
            tickFormatter={(v: number) =>
              money(v, baseCurrency, { decimals: 0 })
            }
          />
          <Tooltip content={<DividendsTooltip baseCurrency={baseCurrency} />} />
          <Bar
            dataKey="net"
            stackId="dividends"
            fill="#216c36"
            radius={[0, 0, 4, 4]}
          />
          <Bar
            dataKey="withheld"
            stackId="dividends"
            fill="#d97706"
            radius={[4, 4, 0, 0]}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
