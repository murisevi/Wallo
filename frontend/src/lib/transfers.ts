/** Money moved between accounts of the user: neither an expense nor an income. */
import { SAVINGS_NAMES } from '@/lib/savings';
import type { Transaction, Transfer, TransferHalf } from '@/types';

/** The value of the category filter that shows only the transfers. */
export const TRANSFERS_FILTER = 'transfers';

/** The transfer that a movement is part of, unless the user said that it is not. */
export function activeTransfer(transaction: Transaction): Transfer | null {
  const { transfer } = transaction;
  return transfer?.status === 'active' ? transfer : null;
}

/** The half that is not `transaction`. Null if its account is not in Wallo. */
export function otherHalf(transaction: Transaction, transfer: Transfer): TransferHalf | null {
  return transfer.outflow?.transaction_id === transaction.id ? transfer.inflow : transfer.outflow;
}

/** From where to where, e.g. "Santander → Revolut". */
export function transferRoute({ outflow, inflow, product }: Transfer): string {
  // One bank can hold several accounts, one per currency.
  const sameBank = outflow?.bank_name === inflow?.bank_name;
  const name = (half: TransferHalf | null) => {
    if (!half) return product ? SAVINGS_NAMES[product] : 'otra cuenta';
    return sameBank ? `${half.bank_name} ${half.currency}` : half.bank_name;
  };
  return `${name(outflow)} → ${name(inflow)}`;
}

const REASONS: Record<string, string> = {
  reference: 'Los dos movimientos comparten una referencia y uno lleva tu nombre.',
  own_name: 'Los dos movimientos llevan tu nombre.',
  card: 'Es una recarga con una tarjeta que ya has usado entre estas dos cuentas.',
  product: 'Lo has movido dentro de Revolut.',
  manual: 'Lo indicaste tú.',
};

/** Why Wallo takes it for a transfer. */
export function transferReason({ reason }: Transfer): string {
  return REASONS[reason] ?? 'Lo ha detectado Wallo.';
}

/** Whether a candidate has the amount of the movement, going the other way. */
export function hasSameAmount(transaction: Transaction, half: TransferHalf): boolean {
  return (
    half.currency === transaction.currency &&
    Number(half.amount) === -Number(transaction.amount)
  );
}
