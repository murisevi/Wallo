'use client';

import Link from 'next/link';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { Budget } from '@/types/budget';
import { Amount } from '@/components/features/amounts';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { budgetHref, progressBarColor } from '@/lib/budgets';
import { barPercentage, isMoreGivenBack } from '@/lib/refunds';

interface BudgetCategoryCardProps {
  budget: Budget;
}

export function BudgetCategoryCard({ budget }: BudgetCategoryCardProps) {
  const { sentence } = useAmountText();
  const pct = barPercentage(budget.percentage);

  return (
    <Link
      href={budgetHref(budget)}
      className="block cursor-pointer rounded-2xl bg-white p-4 shadow-sm hover:shadow-md transition-shadow"
    >
      {/* Top row: icon + name + amounts */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <CategoryIcon
          category={{ icon: budget.category_icon, color: budget.category_color }}
          className="h-10 w-10"
          size={18}
        />

        <p className="flex-1 text-sm font-bold text-[#303333]">
          {sentence(budget.category_display_name ?? budget.category_name)}
        </p>

        <p className="ml-auto shrink-0 text-xs text-[#5d605f]">
          Gastado{' '}
          <span className="font-semibold text-[#303333]">
            <Amount value={budget.amount_spent} currency="EUR" />
          </span>
          {' / '}
          <Amount value={budget.amount_limit} currency="EUR" />
        </p>
      </div>

      {/* Progress bar */}
      <div className="mt-3 flex items-center gap-3">
        <div className="h-2 flex-1 overflow-hidden rounded-full bg-gray-100">
          <div
            className={`h-full rounded-full transition-all ${progressBarColor(budget.percentage)}`}
            style={{ width: `${pct}%` }}
          />
        </div>
        <span className="w-10 shrink-0 text-right text-xs font-semibold text-[#5d605f]">
          {Math.max(budget.percentage, 0).toFixed(0)}%
        </span>
      </div>

      {isMoreGivenBack(budget.amount_spent) && (
        <p className="mt-2 text-xs text-[#5d605f]">
          Devoluciones y bonificaciones superan lo gastado
        </p>
      )}
    </Link>
  );
}
