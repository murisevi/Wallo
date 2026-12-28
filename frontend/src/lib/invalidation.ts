import type { QueryClient, QueryFilters } from '@tanstack/react-query';
import { queries } from '@/lib/queries';
import type { InvestmentConnectionResponse } from '@/types/investments';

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
  /** Movements were linked as a transfer or no longer are, or the savings changed. */
  transfers: ['transactions', 'dashboard', 'budgets', 'reports', 'goals'],
  budgets: ['budgets', 'budget-copy-source'],
  goals: ['goals', 'dashboard'],
  recurringCharges: ['recurring-charges', 'dashboard'],
  /** The main currency decides what the balances are converted to. */
  profile: ['dashboard', 'accounts'],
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

const investmentData: QueryFilters = {
  queryKey: ['investments'],
  predicate: (query) => query.queryKey[1] !== 'connection',
};

/** Publish a mutation to the existing observer before an older GET can win. */
export function setInvestmentConnection(
  queryClient: QueryClient,
  connection: InvestmentConnectionResponse | null,
): void {
  const queryKey = queries.investmentConnection().queryKey;
  // TanStack aborts and reverts the query synchronously. Keep both writes in
  // the same turn so a logout cannot clear the cache between them.
  void queryClient.cancelQueries({ queryKey, exact: true });
  queryClient.setQueryData(queryKey, connection);
  if (connection === null) {
    queryClient.removeQueries(investmentData);
    void queryClient.invalidateQueries({ queryKey: queries.dashboard().queryKey });
  }
}

/** The investments data and the net worth, but not the connection that announced it. */
export async function invalidateInvestments(queryClient: QueryClient): Promise<void> {
  await Promise.all([
    queryClient.invalidateQueries(investmentData),
    queryClient.invalidateQueries({ queryKey: ['dashboard'] }),
  ]);
}
