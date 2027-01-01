import { Amount } from '@/components/features/amounts';
import { projectedMonthEndBalance } from '@/lib/recurring';
import type { Dashboard } from '@/types';

interface MonthAheadProps {
  data: Dashboard;
  className: string;
}

/** What is still to be paid and received this month, if there is something. */
export function MonthAhead({ data, className }: MonthAheadProps) {
  const expenses = parseFloat(data.recurring_remaining_expenses ?? '0');
  const income = parseFloat(data.recurring_remaining_income ?? '0');
  if (!(expenses > 0) && !(income > 0)) return null;
  const projected = projectedMonthEndBalance(
    data.available_balance,
    data.recurring_remaining_expenses,
    data.recurring_remaining_income,
  );
  return (
    <div className={className}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 tabular-nums">
        <span className="font-semibold text-[#5d605f]">Quedan este mes:</span>
        {expenses > 0 && (
          <span className="font-bold text-[#303333]">
            -<Amount value={expenses} currency={data.currency} /> pagos
          </span>
        )}
        {income > 0 && (
          <span className="font-bold text-[#1a6b3c]">
            +<Amount value={income} currency={data.currency} /> cobros
          </span>
        )}
      </div>
      {projected !== null && (
        <p className="mt-1 tabular-nums text-[11px] text-[#5d605f] movil:text-[12.5px]">
          Tras pagos/cobros previstos este mes:{' '}
          <strong className="font-semibold text-[#303333]">
            <Amount value={projected} currency={data.currency} />
          </strong>
        </p>
      )}
    </div>
  );
}
