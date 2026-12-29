import type { Transaction } from '@/types';
import { Amount, ConvertedAmount } from '@/components/features/amounts';

interface MovementAmountProps {
  transaction: Transaction;
}

/** The amount as the bank charged it and, in other currencies, what it was in euros. */
export function MovementAmount({ transaction }: MovementAmountProps) {
  const { amount, amount_eur, currency, credit_debit_indicator } = transaction;

  return (
    <>
      {credit_debit_indicator === 'CRDT' ? '+ ' : '- '}
      <Amount value={Math.abs(Number(amount))} currency={currency} />
      <ConvertedAmount
        held={currency}
        converted={amount_eur && Math.abs(Number(amount_eur))}
        currency="EUR"
        as="span"
        className="mt-0.5 block text-xs font-normal text-[#5d605f]"
      />
    </>
  );
}
