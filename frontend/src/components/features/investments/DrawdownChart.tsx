'use client';

import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { PerformancePoint } from '@/types/investments';
import {
  formatFullDate,
  formatPercent,
  formatShortDateLabel,
} from './format';

interface DrawdownChartProps {
  series: PerformancePoint[];
}

interface DrawdownDatum {
  day: string;
  drawdownPct: number;
  rawDrawdown: number;
}

interface TooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: DrawdownDatum }>;
}

function DrawdownTooltip({ active, payload }: TooltipProps) {
  const datum = payload?.[0]?.payload;
  if (!active || !datum) return null;

  return (
    <div className="rounded-2xl bg-white px-4 py-3 text-xs shadow-card-md ring-1 ring-[#b0b2b1]/15">
      <p className="font-semibold text-[#303333]">{formatFullDate(datum.day)}</p>
      <p className="mt-1 tabular-nums text-[#5d605f]">
        Caída desde máximo:{' '}
        <span className="font-bold text-red-600">
          {formatPercent(datum.rawDrawdown, { decimals: 2 })}
        </span>
      </p>
    </div>
  );
}

export default function DrawdownChart({ series }: DrawdownChartProps) {
  const data: DrawdownDatum[] = series.map((pt) => ({
    day: pt.day,
    drawdownPct: pt.drawdown * 100,
    rawDrawdown: pt.drawdown,
  }));

  if (data.length < 2) {
    return (
      <div className="flex h-52 items-center justify-center text-sm text-[#5d605f]">
        Faltan datos para mostrar las caídas en este periodo.
      </div>
    );
  }

  return (
    <ResponsiveContainer width="100%" height={210}>
      <AreaChart
        data={data}
        margin={{ top: 8, right: 8, bottom: 0, left: 4 }}
      >
        <defs>
          <linearGradient id="drawdownFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor="#c0392b" stopOpacity={0.04} />
            <stop offset="95%" stopColor="#c0392b" stopOpacity={0.28} />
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
          width={52}
          domain={['auto', 0]}
          tickFormatter={(v: number) =>
            formatPercent(v / 100, { decimals: 0 })
          }
        />
        <ReferenceLine y={0} stroke="#b0b2b1" />
        <Tooltip content={<DrawdownTooltip />} />
        <Area
          type="monotone"
          dataKey="drawdownPct"
          stroke="#c0392b"
          strokeWidth={1.75}
          fill="url(#drawdownFill)"
          baseValue={0}
          dot={false}
          activeDot={{ r: 4, fill: '#c0392b', strokeWidth: 0 }}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
}
