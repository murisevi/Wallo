import { transactionsHref } from '@/lib/transaction-filters';
import type { Budget } from '@/types/budget';

/** The movements that count toward that category's budget in that month. */
export function budgetHref({ category_id, year, month }: Budget): string {
  const prefix = `${year}-${String(month).padStart(2, '0')}`;
  // Day 0 of the next month. In UTC, so that the time zone does not move it.
  const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return transactionsHref({
    categoryId: category_id,
    dateFrom: `${prefix}-01`,
    dateTo: `${prefix}-${lastDay}`,
    countsAs: 'expense',
  });
}

export function progressBarColor(percentage: number): string {
  if (percentage >= 100) return 'bg-red-500';
  if (percentage >= 80) return 'bg-yellow-500';
  return 'bg-green-500';
}

/** What is left of a limit, or how much it was passed by. In cents, which add up exactly. */
export function budgetRoom(limit: string, spent: string): { amount: number; isOver: boolean } {
  const cents = Math.round(Number(limit) * 100) - Math.round(Number(spent) * 100);
  return { amount: Math.abs(cents) / 100, isOver: cents < 0 };
}
