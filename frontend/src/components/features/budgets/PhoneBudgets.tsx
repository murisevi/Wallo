'use client';

import type { ReactNode } from 'react';
import Link from 'next/link';
import { Pencil } from 'lucide-react';
import { Amount } from '@/components/features/amounts';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { PhoneCard, ROW_TARGET } from '@/components/features/mobile/PhoneList';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { budgetHref, budgetRoom, progressBarColor } from '@/lib/budgets';
import { barPercentage, isMoreGivenBack } from '@/lib/refunds';
import type { Budget, BudgetSummary } from '@/types/budget';

/** What is left of the month, which is what the user comes to see on a phone. */
export function PhoneBudgetSummary({ data }: { data: BudgetSummary }) {
  const { sentence } = useAmountText();
  const available = Number(data.total_available);
  const isOver = available < 0;
  return (
    <div className="rounded-2xl bg-white p-4 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-x-3">
        <p className="text-[13px] text-[#5d605f]">{isOver ? 'Superado por' : 'Disponible'}</p>
        {data.status === 'CERCA DEL LÍMITE' && (
          <p className="rounded-full bg-yellow-100 px-2.5 py-0.5 text-xs font-bold text-yellow-800">
            Cerca del límite
          </p>
        )}
      </div>
      <p
        className={`text-[clamp(1.75rem,9.5vw,2.25rem)] leading-tight font-extrabold tracking-tight tabular-nums ${
          isOver ? 'text-red-600' : 'text-[#216c36]'
        }`}
      >
        {available > 0 && '+'}
        <Amount value={Math.abs(available)} currency="EUR" />
      </p>
      <Bar
        percentage={data.percentage}
        className="mt-3 h-3"
        color={isOver ? 'bg-red-500' : 'bg-gradient-to-r from-[#0060ad] to-[#68abff]'}
      />
      <UnderBar limit={data.total_limit} percentage={data.percentage}>
        Gastado <Amount value={data.total_spent} currency="EUR" />
      </UnderBar>
      {data.comparison_message && (
        <p className="mt-2.5 border-t border-[#f0f1f0] pt-2.5 text-[12.5px] text-[#5d605f]">
          {sentence(data.comparison_message)}
        </p>
      )}
    </div>
  );
}

interface PhoneBudgetsProps {
  budgets: Budget[];
  /** They are those of the month before, while the new one arrives. */
  isDisabled: boolean;
  onEdit: () => void;
}

/** Each category with its limit, on one card. Touching it opens its movements. */
export function PhoneBudgets({ budgets, isDisabled, onEdit }: PhoneBudgetsProps) {
  return (
    <div className="space-y-3.5">
      <PhoneCard>
        {budgets.map((budget) => (
          <BudgetRow key={budget.id} budget={budget} />
        ))}
      </PhoneCard>
      <button
        type="button"
        onClick={onEdit}
        disabled={isDisabled}
        className="flex min-h-12 w-full items-center justify-center gap-2 rounded-2xl bg-white text-[15px] font-bold text-[#0060ad] shadow-card active:bg-[#f3f4f3] disabled:opacity-60"
      >
        <Pencil size={16} aria-hidden="true" />
        Editar presupuestos
      </button>
    </div>
  );
}

function BudgetRow({ budget }: { budget: Budget }) {
  const { sentence } = useAmountText();
  const { amount_limit: limit, amount_spent: spent, percentage } = budget;
  const room = budgetRoom(limit, spent);
  return (
    <li className="group/row">
      <Link href={budgetHref(budget)} className={ROW_TARGET}>
        <CategoryIcon
          category={{ icon: budget.category_icon, color: budget.category_color }}
          className="h-10 w-10"
          size={18}
        />
        <span className="min-w-0 flex-1 border-t border-[#f0f1f0] py-3 pr-3.5 group-first/row:border-transparent">
          <span className="flex items-start justify-between gap-3 text-[15px] leading-5 font-bold text-[#303333]">
            <span className="min-w-0 break-words">
              {sentence(budget.category_display_name ?? budget.category_name)}
            </span>
            <span className="shrink-0 tabular-nums">
              <span className="sr-only">Gastado </span>
              <Amount value={spent} currency="EUR" />
            </span>
          </span>
          <Bar percentage={percentage} className="mt-2 h-2" color={progressBarColor(percentage)} />
          <UnderBar limit={limit} percentage={percentage}>
            {room.isOver ? (
              <b className="font-bold text-red-600">
                Superado por <Amount value={room.amount} currency="EUR" />
              </b>
            ) : (
              <>
                Quedan <Amount value={room.amount} currency="EUR" />
              </>
            )}
          </UnderBar>
          {isMoreGivenBack(spent) && (
            <span className="mt-1 block text-[12.5px] text-[#5d605f]">
              Devoluciones y bonificaciones superan lo gastado
            </span>
          )}
        </span>
      </Link>
    </li>
  );
}

interface BarProps {
  percentage: number;
  color: string;
  className: string;
}

function Bar({ percentage, color, className }: BarProps) {
  return (
    <span className={`block overflow-hidden rounded-full bg-[#f0f1f0] ${className}`}>
      <span
        className={`block h-full rounded-full ${color}`}
        style={{ width: `${barPercentage(percentage)}%` }}
      />
    </span>
  );
}

interface UnderBarProps {
  limit: string;
  percentage: number;
  children: ReactNode;
}

/** What the bar says, in words: what is left, and of how much. */
function UnderBar({ limit, percentage, children }: UnderBarProps) {
  return (
    <span className="mt-1.5 flex flex-wrap justify-between gap-x-3 text-[12.5px] text-[#5d605f] tabular-nums">
      <span>{children}</span>
      <span>
        {Math.max(percentage, 0).toFixed(0)} % de <Amount value={limit} currency="EUR" />
      </span>
    </span>
  );
}
