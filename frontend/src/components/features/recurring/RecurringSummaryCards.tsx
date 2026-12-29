'use client';

import { ArrowDownLeft, ArrowUpRight, CalendarClock, Scale } from 'lucide-react';
import { UnconvertedNotice } from '@/components/features/UnconvertedNotice';
import { Amount } from '@/components/features/amounts';
import { projectedMonthEndBalance } from '@/lib/recurring';
import type { RecurringSummary } from '@/types/recurring';

interface RecurringSummaryCardsProps {
  summary: RecurringSummary;
  availableBalance?: string | null;
}

export function RecurringSummaryCards({
  summary,
  availableBalance,
}: RecurringSummaryCardsProps) {
  const cur = summary.currency;
  const net = parseFloat(summary.monthly_net);
  const projected = projectedMonthEndBalance(
    availableBalance,
    summary.remaining_this_month_expenses,
    summary.remaining_this_month_income,
  );

  return (
    <div className="space-y-4">
      <UnconvertedNotice currencies={summary.unconverted_currencies} />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {/* Monthly / annual expenses */}
        <div className="rounded-2xl bg-white p-5 shadow-card-md">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-bold uppercase tracking-wider text-[#5d605f]">
              Pagos fijos / mes
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-red-50 text-red-600">
              <ArrowUpRight size={16} />
            </div>
          </div>
          <p className="mt-3 text-2xl font-extrabold tabular-nums text-[#303333]">
            <Amount value={summary.monthly_expenses} currency={cur} />
          </p>
          <p className="mt-1 text-xs tabular-nums text-[#5d605f]">
            <Amount value={summary.annual_expenses} currency={cur} /> / año
          </p>
        </div>

        {/* Monthly / annual income */}
        <div className="rounded-2xl bg-white p-5 shadow-card-md">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-bold uppercase tracking-wider text-[#5d605f]">
              Cobros fijos / mes
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#e8f5ee] text-[#1a6b3c]">
              <ArrowDownLeft size={16} />
            </div>
          </div>
          <p className="mt-3 text-2xl font-extrabold tabular-nums text-[#1a6b3c]">
            +<Amount value={summary.monthly_income} currency={cur} />
          </p>
          <p className="mt-1 text-xs tabular-nums text-[#5d605f]">
            +<Amount value={summary.annual_income} currency={cur} /> / año
          </p>
        </div>

        {/* Monthly net */}
        <div className="rounded-2xl bg-white p-5 shadow-card-md">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-bold uppercase tracking-wider text-[#5d605f]">
              Balance neto / mes
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#e8f0f8] text-[#0060ad]">
              <Scale size={16} />
            </div>
          </div>
          <p
            className={`mt-3 text-2xl font-extrabold tabular-nums ${
              net >= 0 ? 'text-[#1a6b3c]' : 'text-red-600'
            }`}
          >
            {net > 0 ? '+' : ''}
            <Amount value={summary.monthly_net} currency={cur} />
          </p>
          <p className="mt-1 text-xs text-[#5d605f]">
            {summary.active_count}{' '}
            {summary.active_count === 1 ? 'serie activa' : 'series activas'}
            {summary.overdue_count > 0 && (
              <span className="ml-1.5 font-semibold text-amber-700">
                · {summary.overdue_count}{' '}
                {summary.overdue_count === 1 ? 'atrasado' : 'atrasados'}
              </span>
            )}
          </p>
        </div>

        {/* Remaining this month + complementary projection */}
        <div className="rounded-2xl bg-white p-5 shadow-card-md">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-bold uppercase tracking-wider text-[#5d605f]">
              Restante este mes
            </span>
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-amber-50 text-amber-700">
              <CalendarClock size={16} />
            </div>
          </div>
          <div className="mt-3 flex flex-wrap items-baseline gap-x-3 gap-y-0.5 tabular-nums">
            <span className="text-lg font-extrabold text-[#303333]">
              -<Amount value={summary.remaining_this_month_expenses} currency={cur} />
            </span>
            {parseFloat(summary.remaining_this_month_income) > 0 && (
              <span className="text-sm font-bold text-[#1a6b3c]">
                +<Amount value={summary.remaining_this_month_income} currency={cur} />
              </span>
            )}
          </div>
          {projected !== null ? (
            <p className="mt-1.5 text-xs tabular-nums text-[#5d605f]">
              Tras pagos/cobros previstos este mes:{' '}
              <strong className="font-semibold text-[#303333]">
                <Amount value={projected} currency={cur} />
              </strong>
            </p>
          ) : (
            <p className="mt-1.5 text-xs text-[#5d605f]">
              Previsión pendiente del mes actual
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
