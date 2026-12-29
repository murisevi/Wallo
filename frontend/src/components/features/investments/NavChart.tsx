'use client';

import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { NavSeriesPoint } from '@/types/investments';
import { formatFullDate, formatShortDateLabel } from './format';

interface NavChartProps {
  series: NavSeriesPoint[];
  baseCurrency: string;
}

interface ChartDatum {
  day: string;
  value: number;
  contributed: number;
}

interface TooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: ChartDatum }>;
  baseCurrency: string;
}

function NavTooltip({ active, payload, baseCurrency }: TooltipProps) {
  const { money } = useAmountText();
  const datum = payload?.[0]?.payload;
  if (!active || !datum) return null;
  const diff = datum.value - datum.contributed;
  const diffClass =
    diff > 0 ? 'text-[#216c36]' : diff < 0 ? 'text-red-600' : 'text-[#5d605f]';

  return (
    <div className="rounded-2xl bg-white px-4 py-3 text-xs shadow-card-md ring-1 ring-[#b0b2b1]/15">
      <p className="font-semibold text-[#303333]">{formatFullDate(datum.day)}</p>
      <div className="mt-2 space-y-1 tabular-nums">
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-[#5d605f]">
            <span className="h-2 w-2 rounded-full bg-[#0060ad]" />
            Valor
          </span>
          <span className="font-bold text-[#303333]">
            {money(datum.value, baseCurrency)}
          </span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-[#5d605f]">
            <span className="h-0.5 w-2.5 bg-[#5d605f]" />
            Aportado
          </span>
          <span className="font-medium text-[#5d605f]">
            {money(datum.contributed, baseCurrency)}
          </span>
        </div>
        <div className="flex items-center justify-between gap-4 border-t border-[#f3f4f3] pt-1">
          <span className="text-[#5d605f]">Diferencia</span>
          <span className={`font-semibold ${diffClass}`}>
            {money(diff, baseCurrency, { signed: true })}
          </span>
        </div>
      </div>
    </div>
  );
}

export default function NavChart({ series, baseCurrency }: NavChartProps) {
  const { money } = useAmountText();
  const data: ChartDatum[] = series.map((pt) => ({
    day: pt.day,
    value: Number.parseFloat(pt.value),
    contributed: Number.parseFloat(pt.contributed),
  }));

  if (data.length < 2) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-[#5d605f]">
        Faltan datos para mostrar la evolución en este periodo.
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-end gap-4 text-xs text-[#5d605f]">
        <span className="flex items-center gap-1.5">
          <span className="h-0.5 w-4 rounded-full bg-[#0060ad]" />
          Valor
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-4 border-t-2 border-dashed border-[#5d605f]" />
          Dinero aportado
        </span>
      </div>

      <ResponsiveContainer width="100%" height={280}>
        <ComposedChart
          data={data}
          margin={{ top: 8, right: 8, bottom: 0, left: 4 }}
        >
          <defs>
            <linearGradient id="navAreaFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="5%" stopColor="#0060ad" stopOpacity={0.22} />
              <stop offset="95%" stopColor="#68abff" stopOpacity={0.02} />
            </linearGradient>
          </defs>
          <CartesianGrid
            strokeDasharray="3 3"
            stroke="#edeeed"
            vertical={false}
          />
          <XAxis
            dataKey="day"
            tickFormatter={formatShortDateLabel}
            minTickGap={36}
            tick={{ fontSize: 11, fill: '#5d605f' }}
            axisLine={false}
            tickLine={false}
          />
          <YAxis
            tick={{ fontSize: 11, fill: '#5d605f' }}
            axisLine={false}
            tickLine={false}
            width={76}
            domain={['auto', 'auto']}
            tickFormatter={(v: number) =>
              money(v, baseCurrency, { decimals: 0 })
            }
          />
          <Tooltip content={<NavTooltip baseCurrency={baseCurrency} />} />
          <Area
            type="monotone"
            dataKey="value"
            stroke="#0060ad"
            strokeWidth={2.25}
            fill="url(#navAreaFill)"
            dot={false}
            activeDot={{ r: 4, fill: '#0060ad', strokeWidth: 0 }}
          />
          <Line
            type="stepAfter"
            dataKey="contributed"
            stroke="#5d605f"
            strokeWidth={1.75}
            strokeDasharray="4 4"
            dot={false}
            activeDot={{ r: 3, fill: '#5d605f', strokeWidth: 0 }}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
