'use client';

import type { Budget } from '@/types/budget';
import { Amount } from '@/components/features/amounts';

const DEFAULT_COLOR = '#94a3b8';

interface BudgetDonutChartProps {
  budgets: Budget[];
  totalSpent: string;
}

export function BudgetDonutChart({ budgets, totalSpent }: BudgetDonutChartProps) {
  const chartData = budgets
    .filter((b) => parseFloat(b.amount_spent) > 0)
    .map((b) => ({
      id: b.id,
      value: parseFloat(b.amount_spent),
      color: b.category_color ?? DEFAULT_COLOR,
    }));

  if (chartData.length < 2) return null;

  const total = chartData.reduce((acc, d) => acc + d.value, 0);

  const SIZE = 180;
  const STROKE = 28;
  const r = (SIZE - STROKE) / 2;
  const cx = SIZE / 2;
  const cy = SIZE / 2;
  const circumference = 2 * Math.PI * r;

  // Build dash segments: each circle overlays the full track with its own
  // dasharray+dashoffset so only its arc is visible.
  let cumulativeArc = 0;
  const segments = [];
  for (const d of chartData) {
    const arc = (d.value / total) * circumference;
    // Negative: a positive offset moves the arc backwards.
    const dashOffset = -cumulativeArc;
    segments.push({ ...d, arc, dashOffset });
    cumulativeArc += arc;
  }

  return (
    <div className="relative flex items-center justify-center" style={{ width: SIZE, height: SIZE }}>
      <svg
        width={SIZE}
        height={SIZE}
        viewBox={`0 0 ${SIZE} ${SIZE}`}
        style={{ transform: 'rotate(-90deg)' }}
        aria-hidden="true"
      >
        {/* Background track */}
        <circle
          cx={cx}
          cy={cy}
          r={r}
          fill="none"
          stroke="#f1f5f9"
          strokeWidth={STROKE}
        />
        {/* Coloured segments */}
        {segments.map((seg) => (
          <circle
            key={seg.id}
            cx={cx}
            cy={cy}
            r={r}
            fill="none"
            stroke={seg.color}
            strokeWidth={STROKE}
            strokeDasharray={`${seg.arc} ${circumference}`}
            strokeDashoffset={seg.dashOffset}
          />
        ))}
      </svg>

      {/* Center label — rotated back to normal */}
      <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center">
        <span className="text-[9px] font-bold uppercase tracking-widest text-[#5d605f]">
          Total
        </span>
        <span className="text-sm font-extrabold text-[#303333]">
          <Amount value={totalSpent} currency="EUR" />
        </span>
      </div>
    </div>
  );
}
