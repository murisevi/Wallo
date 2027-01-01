import { formatDate, parseLocalDate } from '@/lib/format';
import type { SavingsProduct, SavingsSummary } from '@/types';

export const SAVINGS_NAMES: Record<SavingsProduct, string> = {
  savings_account: 'Cuenta remunerada',
  money_market_fund: 'Fondos monetarios flexibles',
};

/** Where the balance comes from: no bank gives it. */
export function savingsSource({ corrected_on }: Pick<SavingsSummary, 'corrected_on'>): string {
  if (!corrected_on) return 'Calculado con tus movimientos, sin intereses';
  const day = formatDate(parseLocalDate(corrected_on), { day: 'numeric', month: 'short' });
  return `Corregido el ${day} y calculado con tus movimientos desde entonces`;
}

/** What is different from money in the bank, if something is. */
export function savingsRisk({ product }: Pick<SavingsSummary, 'product'>): string | null {
  return product === 'money_market_fund'
    ? 'Inversión de bajo riesgo, sin garantía de depósitos'
    : null;
}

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
