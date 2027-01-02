import type { TransactionFilters } from '@/lib/transaction-filters';
import { emptyTransactionsMessage } from '@/lib/transactions-view';

interface EmptyMovementsProps {
  filters: TransactionFilters;
  /** An old address may lead to an account or a page that no longer exist. */
  isAccountGone: boolean;
  isPageGone?: boolean;
  onReset: () => void;
}

export function EmptyMovements({
  filters,
  isAccountGone,
  isPageGone = false,
  onReset,
}: EmptyMovementsProps) {
  return (
    <div className="px-6 py-14 text-center">
      <p className="text-sm text-[#5d605f]">
        {emptyTransactionsMessage({
          accountGone: isAccountGone,
          pageGone: isPageGone,
          filters,
        })}
      </p>
      {(isAccountGone || isPageGone) && (
        <button
          type="button"
          onClick={onReset}
          className="mt-3 text-sm font-semibold text-[#0060ad] hover:underline"
        >
          {isAccountGone ? 'Ver todas las cuentas' : 'Ir a la primera página'}
        </button>
      )}
    </div>
  );
}
