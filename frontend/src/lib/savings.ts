import type { SavingsProduct } from '@/types';

export const SAVINGS_NAMES: Record<SavingsProduct, string> = {
  savings_account: 'Cuenta remunerada',
  money_market_fund: 'Fondos monetarios flexibles',
};

/**
 * What the user types as a balance, e.g. "2.010,50", as the API expects it, or null.
 * In Spanish the dot separates thousands, so "2.010" is not two euros.
 */
export function parseBalance(typed: string): string | null {
  const text = typed.replace(/[\s€]/g, '');
  const isInSpanish = /^\d{1,3}(\.\d{3})+(,\d{1,2})?$/.test(text);
  const plain = (isInSpanish ? text.replaceAll('.', '') : text).replace(',', '.');
  return /^\d{1,10}(\.\d{1,2})?$/.test(plain) ? plain : null;
}
