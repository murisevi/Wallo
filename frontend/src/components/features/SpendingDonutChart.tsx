'use client';

import { Cell, Pie, PieChart, Tooltip } from 'recharts';
import { Amount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { drawable } from '@/lib/refunds';
import type { CategorySpending } from '@/types/reports';

interface SpendingDonutChartProps {
  totalSpending: string;
  categories: CategorySpending[];
  /** What was given back without knowing of which category. */
  unassignedRefunds: string;
  periodLabel: string;
  /** Null for the movements without a category. */
  onCategoryClick?: (categoryId: string | null) => void;
  /** Click on "Devoluciones sin asignar". */
  onUnassignedClick?: () => void;
}

export default function SpendingDonutChart({
  totalSpending,
  categories,
  unassignedRefunds,
  periodLabel,
  onCategoryClick,
  onUnassignedClick,
}: SpendingDonutChartProps) {
  const { amount, sentence } = useAmountText();
  const total = parseFloat(totalSpending);
  const unassigned = parseFloat(unassignedRefunds);

  const data = drawable(categories).map((c) => ({
    id: c.category_id,
    name: sentence(c.display_name),
    value: parseFloat(c.amount),
    color: c.color,
  }));

  if (categories.length === 0 && unassigned === 0) {
    return (
      <div className="flex h-64 flex-col items-center justify-center gap-2 text-gray-400">
        <svg
          xmlns="http://www.w3.org/2000/svg"
          className="h-10 w-10"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
          strokeWidth={1.5}
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M9 17v-2m3 2v-4m3 4v-6m2 10H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
          />
        </svg>
        <p className="text-sm">No hay datos para el período seleccionado</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-6">
      {/* Donut + center label */}
      <div className="relative">
        <PieChart width={240} height={240}>
          {data.length === 0 && (
            <Pie
              data={[{ value: 1 }]}
              cx={115}
              cy={115}
              innerRadius={72}
              outerRadius={108}
              dataKey="value"
              stroke="none"
              fill="#f3f4f6"
              isAnimationActive={false}
              tooltipType="none"
            />
          )}
          <Pie
            data={data}
            cx={115}
            cy={115}
            innerRadius={72}
            outerRadius={108}
            dataKey="value"
            nameKey="name"
            strokeWidth={2}
            stroke="#fff"
            style={{ cursor: onCategoryClick ? 'pointer' : 'default' }}
            onClick={
              onCategoryClick
                ? (_entry: unknown, index: number) => onCategoryClick(data[index].id)
                : undefined
            }
          >
            {data.map((entry) => (
              <Cell key={entry.id ?? 'none'} fill={entry.color} />
            ))}
          </Pie>
          <Tooltip
            formatter={(value, name) => [amount(Number(value), 'EUR'), String(name)]}
            contentStyle={{ borderRadius: 8, fontSize: 13 }}
          />
        </PieChart>
        {/* Center label — absolutely positioned over the donut hole */}
        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-xl font-bold text-gray-900">
            <Amount value={total} currency="EUR" />
          </span>
          <span className="mt-0.5 text-[10px] font-semibold uppercase tracking-wider text-gray-400">
            Total gasto
          </span>
        </div>
      </div>

      {/* Legend grid */}
      <div className="grid w-full grid-cols-1 gap-x-4 gap-y-2 sm:grid-cols-2">
        {categories.map((c) => (
          <button
            key={c.category_id ?? 'none'}
            type="button"
            title={sentence(c.display_name)}
            disabled={!onCategoryClick}
            className="flex min-w-0 items-center gap-2 rounded-md px-1 py-0.5 text-left transition-colors enabled:cursor-pointer enabled:hover:bg-gray-50"
            onClick={() => onCategoryClick?.(c.category_id)}
          >
            <span
              className="h-2.5 w-2.5 flex-shrink-0 rounded-full"
              style={{ backgroundColor: c.color }}
            />
            <span className="truncate text-sm text-gray-600">{sentence(c.display_name)}</span>
            <span className="ml-auto shrink-0 text-sm font-semibold text-gray-900">
              {parseFloat(c.amount) < 0 ? (
                <Amount value={c.amount} currency="EUR" />
              ) : (
                `${c.percentage}%`
              )}
            </span>
          </button>
        ))}
        {unassigned > 0 && (
          <button
            type="button"
            title="Dinero devuelto sin saber de qué gasto"
            disabled={!onUnassignedClick}
            onClick={() => onUnassignedClick?.()}
            className="mt-1 flex w-full items-center gap-2 rounded-md border-t border-gray-100 px-1 pt-3 pb-0.5 text-left transition-colors enabled:cursor-pointer enabled:hover:bg-gray-50 sm:col-span-2"
          >
            <span className="h-2.5 w-2.5 flex-shrink-0 rounded-full border-2 border-gray-300" />
            <span className="truncate text-sm text-gray-600">Devoluciones sin asignar</span>
            <span className="ml-auto shrink-0 text-sm font-semibold text-gray-900">
              <Amount value={-unassigned} currency="EUR" />
            </span>
          </button>
        )}
      </div>

      <p className="text-xs text-gray-400">{periodLabel}</p>
    </div>
  );
}
