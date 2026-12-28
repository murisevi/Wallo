import type { Transaction } from '@/types';
import { convertedLabel, formatCurrency } from '@/lib/format';

interface MovementAmountProps {
  transaction: Transaction;
}

/** The amount as the bank charged it and, in other currencies, what it was in euros. */
export function MovementAmount({ transaction }: MovementAmountProps) {
  const { amount, amount_eur, currency, credit_debit_indicator } = transaction;
  const inEuros = convertedLabel(
    currency,
    amount_eur && Math.abs(Number(amount_eur)),
    'EUR',
  );

  return (
    <>
      {credit_debit_indicator === 'CRDT' ? '+ ' : '- '}
      {formatCurrency(Math.abs(Number(amount)), currency)}
      {inEuros && (
        <span className="mt-0.5 block text-xs font-normal text-[#5d605f]">{inEuros}</span>
      )}
    </>
  );
}
