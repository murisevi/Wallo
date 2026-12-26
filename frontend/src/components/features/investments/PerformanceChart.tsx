'use client';

import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { PerformancePoint } from '@/types/investments';
import {
  formatFullDate,
  formatNumber,
  formatPercent,
  formatShortDateLabel,
} from './format';

interface PerformanceChartProps {
  series: PerformancePoint[];
  benchmarkName: string | null;
}

interface TooltipProps {
  active?: boolean;
  payload?: ReadonlyArray<{ payload?: PerformancePoint }>;
  benchmarkName: string | null;
}

function PerformanceTooltip({ active, payload, benchmarkName }: TooltipProps) {
  const pt = payload?.[0]?.payload;
  if (!active || !pt) return null;

  const portfolioRet = (pt.portfolio - 100) / 100;
  const benchmarkRet =
    pt.benchmark !== null ? (pt.benchmark - 100) / 100 : null;

  return (
    <div className="rounded-2xl bg-white px-4 py-3 text-xs shadow-card-md ring-1 ring-[#b0b2b1]/15">
      <p className="font-semibold text-[#303333]">{formatFullDate(pt.day)}</p>
      <div className="mt-2 space-y-1 tabular-nums">
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-[#5d605f]">
            <span className="h-2 w-2 rounded-full bg-[#0060ad]" />
            Tu cartera
          </span>
          <span className="font-bold text-[#303333]">
            {formatNumber(pt.portfolio, 1)} (
            {formatPercent(portfolioRet, { signed: true, decimals: 1 })})
          </span>
        </div>
        {benchmarkName && pt.benchmark !== null && benchmarkRet !== null && (
          <div className="flex items-center justify-between gap-4">
            <span className="flex items-center gap-1.5 text-[#5d605f]">
              <span className="h-2 w-2 rounded-full bg-[#0f766e]" />
              {benchmarkName}
            </span>
            <span className="font-semibold text-[#303333]">
              {formatNumber(pt.benchmark, 1)} (
              {formatPercent(benchmarkRet, { signed: true, decimals: 1 })})
            </span>
          </div>
        )}
      </div>
    </div>
  );
}

export default function PerformanceChart({
  series,
  benchmarkName,
}: PerformanceChartProps) {
  const showBenchmark =
    benchmarkName !== null && series.some((pt) => pt.benchmark !== null);

  if (series.length < 2) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-[#5d605f]">
        Faltan datos para comparar la evolución en este periodo.
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-end gap-4 text-xs text-[#5d605f]">
        <span className="flex items-center gap-1.5">
          <span className="h-0.5 w-4 rounded-full bg-[#0060ad]" />
          Tu cartera
        </span>
        {showBenchmark && benchmarkName && (
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2 border-dashed border-[#0f766e]" />
            {benchmarkName}
          </span>
        )}
      </div>

      <ResponsiveContainer width="100%" height={280}>
        <LineChart
          data={series}
          margin={{ top: 8, right: 8, bottom: 0, left: 4 }}
        >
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
            width={48}
            domain={['auto', 'auto']}
            tickFormatter={(v: number) => formatNumber(v, 0)}
          />
          <ReferenceLine y={100} stroke="#b0b2b1" strokeDasharray="3 3" />
          <Tooltip
            content={<PerformanceTooltip benchmarkName={showBenchmark ? benchmarkName : null} />}
          />
          <Line
            type="monotone"
            dataKey="portfolio"
            stroke="#0060ad"
            strokeWidth={2.25}
            dot={false}
            activeDot={{ r: 4, fill: '#0060ad', strokeWidth: 0 }}
          />
          {showBenchmark && (
            <Line
              type="monotone"
              dataKey="benchmark"
              stroke="#0f766e"
              strokeWidth={1.75}
              strokeDasharray="5 3"
              dot={false}
              connectNulls
              activeDot={{ r: 4, fill: '#0f766e', strokeWidth: 0 }}
            />
          )}
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
