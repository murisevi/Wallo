'use client';

import Link from 'next/link';
import { Calendar, ChevronRight, TrendingUp } from 'lucide-react';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { PhoneCard, PhoneRow, ROW_TARGET } from '@/components/features/mobile/PhoneList';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { formatDate, parseLocalDate } from '@/lib/format';
import { overdueDays, periodicityLabel, recentPriceChangePct } from '@/lib/recurring';
import type { Dashboard, RecurringCharge } from '@/types';
import { MonthAhead } from './MonthAhead';

const SHOWN = 6;

/** What is going to be paid and received, in Inicio on a phone. */
export function UpcomingCharges({ data }: { data: Dashboard }) {
  const charges = data.upcoming_charges.slice(0, SHOWN);
  const suggested = data.recurring_suggested_count ?? 0;
  return (
    <div className="space-y-2.5">
      <MonthAhead
        data={data}
        className="rounded-2xl bg-white px-3.5 py-3 text-[13px] shadow-card"
      />
      {charges.length === 0 ? (
        <p className="flex items-center gap-3 rounded-2xl bg-white px-3.5 py-5 text-sm text-[#5d605f] shadow-card">
          <Calendar size={20} aria-hidden="true" className="shrink-0" />
          No hay pagos ni cobros próximos previstos.
        </p>
      ) : (
        <PhoneCard>
          {charges.map((charge) => (
            <ChargeRow key={charge.id} charge={charge} mainCurrency={data.currency} />
          ))}
        </PhoneCard>
      )}
      {suggested > 0 && (
        <Link
          href="/recurring?tab=suggested"
          className="flex min-h-11 items-center justify-between gap-2 rounded-2xl bg-amber-50 px-3.5 py-2 text-[13px] font-semibold text-amber-900 active:bg-amber-100"
        >
          Tienes {suggested}{' '}
          {suggested === 1 ? 'posible recurrente' : 'posibles recurrentes'} por revisar
          <ChevronRight size={16} aria-hidden="true" className="shrink-0" />
        </Link>
      )}
    </div>
  );
}

interface ChargeRowProps {
  charge: RecurringCharge;
  mainCurrency: string;
}

function ChargeRow({ charge, mainCurrency }: ChargeRowProps) {
  const { name } = useAmountText();
  const isIncome = charge.direction === 'CRDT';
  return (
    <li className="group/row">
      <Link href={`/recurring?id=${charge.id}`} className={ROW_TARGET}>
        <PhoneRow
          icon={
            isIncome && !charge.category_icon ? (
              <span
                aria-hidden="true"
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-600"
              >
                <TrendingUp size={18} />
              </span>
            ) : (
              <CategoryIcon
                category={charge.category_icon ? { icon: charge.category_icon } : null}
                className="h-10 w-10"
                size={18}
              />
            )
          }
          title={name(charge.display_name)}
          detail={<ChargeDetails charge={charge} />}
          value={
            <>
              {isIncome && '+ '}
              <Amount value={charge.amount} currency={charge.currency} />
            </>
          }
          valueClassName={isIncome ? 'text-[#1a6b3c]' : undefined}
          note={
            charge.currency !== mainCurrency && (
              <ConvertedAmount
                held={charge.currency}
                converted={charge.converted_amount}
                currency={mainCurrency}
              />
            )
          }
        />
      </Link>
    </li>
  );
}

function ChargeDetails({ charge }: { charge: RecurringCharge }) {
  const late = charge.status === 'overdue' ? overdueDays(charge) : 0;
  const price = recentPriceChangePct(charge);
  const day = formatDate(parseLocalDate(charge.next_predicted_date), {
    day: 'numeric',
    month: 'short',
  });
  const isInstallment =
    charge.is_installment && charge.installment_total != null && charge.installment_paid != null;
  return (
    <>
      {charge.status === 'overdue' && (
        <>
          <b className="font-bold text-red-600">Atrasado{late > 0 && ` ${late} d`}</b> ·{' '}
        </>
      )}
      {day} · {periodicityLabel(charge.periodicity)}
      {isInstallment && ` · ${charge.installment_paid}/${charge.installment_total}`}
      {price !== null && (
        <>
          {' '}
          ·{' '}
          <b className="font-bold text-amber-800">
            {price > 0 ? 'sube' : 'baja'} un {Math.abs(price)} %
          </b>
        </>
      )}
    </>
  );
}
