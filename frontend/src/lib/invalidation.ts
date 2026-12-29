import type { Query, QueryClient } from '@tanstack/react-query';
import { queries } from '@/lib/queries';
import type { BankConnection } from '@/types/settings';
import type { InvestmentConnectionResponse } from '@/types/investments';

/** The first element of the keys whose answers each change makes out of date. */
const AFFECTED = {
  /** Movements were downloaded, or a bank was connected or disconnected. */
  bankData: [
    'dashboard',
    'accounts',
    'connections',
    'closures',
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
  recurringCharges: ['recurring-charges', 'dashboard', 'transactions'],
  /** The main currency decides what the balances are converted to. */
  profile: ['dashboard', 'accounts', 'recurring-charges'],
} as const;

export type Change = keyof typeof AFFECTED;

type Filter = (query: Query) => boolean;

const startsWith =
  (keys: readonly string[]): Filter =>
  ({ queryKey }) =>
    keys.includes(String(queryKey[0]));

/**
 * Mark as out of date everything that depends on a change. Only what is on screen is
 * requested again now; the rest, when the user goes back to it.
 */
async function refresh(queryClient: QueryClient, predicate: Filter): Promise<void> {
  // An answer on its way may have been read before the change, and would be taken for a
  // new one when it arrived. invalidateQueries alone lets a section that is loading for
  // the first time, or being prefetched, finish with it.
  void queryClient.cancelQueries({ predicate });
  await queryClient.invalidateQueries({ predicate });
}

/**
 * Leave nothing of what was downloaded before, not even to show it while the new data
 * arrives. What is on screen starts from scratch.
 */
async function forget(queryClient: QueryClient, predicate: Filter): Promise<void> {
  const refetched = queryClient.resetQueries({ predicate });
  queryClient.removeQueries({ predicate, type: 'inactive' });
  await refetched;
}

export function invalidateAfter(queryClient: QueryClient, change: Change): Promise<void> {
  return refresh(queryClient, startsWith(AFFECTED[change]));
}

// ─── Disconnecting a bank ────────────────────────────────────────────────────

const isConnectionList = startsWith(['connections']);

/**
 * A bank was disconnected. With the answer of the server at hand, the lists show it at
 * once; without it (another tab, or a lost answer), they are requested again.
 */
export async function forgetBankData(
  queryClient: QueryClient,
  disconnected?: { id: string; historyPreserved: boolean },
): Promise<void> {
  const isBankData = startsWith(AFFECTED.bankData);
  if (!disconnected) return forget(queryClient, isBankData);

  void queryClient.cancelQueries({ predicate: isConnectionList });
  const { id, historyPreserved } = disconnected;
  const without = (list?: BankConnection[]) => list?.filter((bank) => bank.id !== id);
  queryClient.setQueryData(queries.connections().queryKey, without);
  queryClient.setQueryData(queries.allConnections().queryKey, (list) =>
    historyPreserved
      ? list?.map((bank) => (bank.id === id ? { ...bank, status: 'disconnected' as const } : bank))
      : without(list),
  );
  await Promise.all([
    forget(queryClient, (query) => isBankData(query) && !isConnectionList(query)),
    refresh(queryClient, isConnectionList),
  ]);
}

// ─── Investments ─────────────────────────────────────────────────────────────

const isInvestment = startsWith(['investments']);
const isDashboard = startsWith(['dashboard']);
const isInvestmentData: Filter = (query) =>
  isInvestment(query) && query.queryKey[1] !== 'connection';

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
    queryClient.removeQueries({ predicate: isInvestmentData });
    void forget(queryClient, isDashboard); // Its net worth included them.
  }
}

/** How many changes of the connection have been requested, and the first still valid. */
const brokerChanges = new WeakMap<QueryClient, { requested: number; firstValid: number }>();

function brokerChangesOf(queryClient: QueryClient) {
  let changes = brokerChanges.get(queryClient);
  if (!changes) {
    changes = { requested: 0, firstValid: 0 };
    brokerChanges.set(queryClient, changes);
  }
  return changes;
}

/**
 * Call it when requesting a change of the broker connection, and the result with its
 * answer. Several can be on their way at once (an update started by the page, another by
 * the user, a disconnection) and nothing aborts them: an answer older than the last one
 * published is discarded, and nothing requested before a disconnection survives it.
 */
export function startBrokerChange(
  queryClient: QueryClient,
): (connection: InvestmentConnectionResponse | null) => boolean {
  const changes = brokerChangesOf(queryClient);
  const turn = ++changes.requested;
  return (connection) => {
    if (turn < changes.firstValid) {
      void queryClient.invalidateQueries({ queryKey: queries.investmentConnection().queryKey });
      return false;
    }
    changes.firstValid = connection ? turn : changes.requested + 1;
    setInvestmentConnection(queryClient, connection);
    return true;
  };
}

/** The broker was disconnected, or may have been: in another tab, or without an answer. */
export function forgetBrokerData(queryClient: QueryClient): Promise<void> {
  const changes = brokerChangesOf(queryClient);
  changes.firstValid = changes.requested + 1;
  return forget(queryClient, (query) => isInvestment(query) || isDashboard(query));
}

/** The investments data and the net worth, but not the connection that announced it. */
export function invalidateInvestments(queryClient: QueryClient): Promise<void> {
  return refresh(queryClient, (query) => isInvestmentData(query) || isDashboard(query));
}
