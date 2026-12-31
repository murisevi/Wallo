import { categoryLabel, NO_CATEGORY_LABEL } from '@/lib/categories';
import type { Refund, Transaction } from '@/types';
import type { CategorySpending, SpendingByCategoryResponse } from '@/types/reports';

// Below this it may only be the exchange rate of a refund, which is of another day.
const WORTH_TELLING = 1;

/** The categories that a chart can draw: those where more was spent than given back. */
export function drawable(categories: CategorySpending[]): CategorySpending[] {
  return categories.filter((category) => parseFloat(category.amount) > 0);
}

/** What was given back and no chart can draw, in euros. */
export function refundsNotDrawn(spending: SpendingByCategoryResponse): number {
  const negative = spending.categories
    .map((category) => parseFloat(category.amount))
    .filter((amount) => amount < 0);
  return negative.reduce((sum, amount) => sum - amount, parseFloat(spending.unassigned_refunds));
}

/** How much of a bar to fill, from 0 to 100: a negative width would fill all of it. */
export function barPercentage(percentage: number): number {
  return Math.min(Math.max(percentage, 0), 100);
}

export function isMoreGivenBack(spent: string): boolean {
  return parseFloat(spent) <= -WORTH_TELLING;
}

// ─── A movement ──────────────────────────────────────────────────────────────

/** What a movement has to do with a refund, unless the user said that it is not one. */
export function activeRefund({ is_cancelled, refund }: Transaction): Refund | null {
  return !is_cancelled && refund && refund.kind !== 'rejected' ? refund : null;
}

/** Neither what was cancelled counts, nor a bill sent back and its money. */
export function usesCategory(transaction: Transaction): boolean {
  return !transaction.is_cancelled && activeRefund(transaction)?.kind !== 'returned';
}

/** Takes the place of the category in the lists, e.g. "Devolución: Ropa". */
export function refundLabel({ kind, category, is_unassigned, is_bonus }: Refund): string {
  if (kind === 'returned') return 'Devuelto';
  if (is_unassigned) return 'Devolución sin asignar';
  const prefix = is_bonus ? 'Bonificación' : 'Devolución';
  return `${prefix}: ${category ? categoryLabel(category) : NO_CATEGORY_LABEL}`;
}

/** What it counts as, and why. */
export function refundReason(refund: Refund, isIncome: boolean): string {
  const { kind, category, is_unassigned, can_reject, is_bonus } = refund;
  if (kind === 'returned') {
    return isIncome
      ? 'Es el dinero de un cobro que se devolvió: ninguno de los dos cuenta como gasto ni como ingreso.'
      : 'Este cobro se devolvió: ni él ni el dinero que volvió cuentan como gasto o ingreso.';
  }
  if (is_unassigned) {
    return 'Resta de tus gastos, pero no se sabe de qué cobro es. Si le pones una categoría de gasto, restará de ella.';
  }
  if (!category) {
    return is_bonus
      ? 'Resta de tus gastos sin categoría, como el cobro al que bonifica.'
      : 'Resta de tus gastos sin categoría, como el cobro que devuelve.';
  }
  const where = `Resta de tus gastos en «${categoryLabel(category)}»`;
  return can_reject
    ? is_bonus
      ? `${where}, la categoría del cobro al que bonifica.`
      : `${where}, la categoría del cobro que devuelve.`
    : `${where}, porque tiene una categoría de gasto. Si es un ingreso, cámbiala.`;
}
