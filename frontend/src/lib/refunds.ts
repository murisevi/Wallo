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
