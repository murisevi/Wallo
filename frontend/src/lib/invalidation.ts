import type { QueryClient } from '@tanstack/react-query';

/** The first element of the keys whose answers each change makes out of date. */
const AFFECTED = {
  /** Movements were downloaded, or a bank was connected or disconnected. */
  bankData: [
    'dashboard',
    'accounts',
    'connections',
    'transactions',
    'recurring-charges',
    'budgets',
    'reports',
  ],
  /** Movements changed category. */
  categorization: ['transactions', 'dashboard', 'budgets', 'reports'],
  budgets: ['budgets', 'budget-copy-source'],
  goals: ['goals', 'dashboard'],
  recurringCharges: ['recurring-charges', 'dashboard'],
  /** The main currency decides which balances the dashboard adds up. */
  profile: ['dashboard'],
} as const;

export type Change = keyof typeof AFFECTED;

/**
 * Mark as out of date everything that depends on a change. Only what is on screen is
 * requested again now; the rest, when the user goes back to it.
 */
export async function invalidateAfter(queryClient: QueryClient, change: Change): Promise<void> {
  await Promise.all(
    AFFECTED[change].map((key) => queryClient.invalidateQueries({ queryKey: [key] })),
  );
}

/** The investments data and the net worth, but not the connection that announced it. */
export async function invalidateInvestments(queryClient: QueryClient): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries({
      queryKey: ['investments'],
      predicate: (query) => query.queryKey[1] !== 'connection',
    }),
    queryClient.invalidateQueries({ queryKey: ['dashboard'] }),
  ]);
}
