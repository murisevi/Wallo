import type { Query, QueryClient } from '@tanstack/react-query';
import { getSessionMark } from '@/lib/auth';
import { isServerSyncing } from '@/lib/bank-status';
import { BANK_SYNC } from '@/lib/bank-sync';
import { queries } from '@/lib/queries';
import { tellOtherTabs } from '@/lib/tabs';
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
  /** A movement is no longer a refund, or is one again. */
  refunds: ['transactions', 'dashboard', 'budgets', 'reports'],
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

// ─── Following a download of the server ──────────────────────────────────────

/**
 * Read everything again when the server ends a download that this tab only watches: its
 * answer was lost, or another device asked for it. The one that waits for its answer does
 * that by itself: see finishBankSync.
 */
export function watchBankSync(client: QueryClient): void {
  const [key] = queries.connections().queryKey;
  let wasSyncing = false;
  client.getQueryCache().subscribe((event) => {
    const { queryKey } = event.query;
    if (queryKey[0] !== key || queryKey.length > 1) return;
    if (event.type === 'removed') wasSyncing = false;
    if (event.type !== 'updated' || event.action.type !== 'success') return;
    const isSyncing = isServerSyncing(client.getQueryData(queries.connections().queryKey));
    const hasEnded = wasSyncing && !isSyncing;
    wasSyncing = isSyncing;
    if (!hasEnded || client.isMutating({ mutationKey: BANK_SYNC }) > 0) return;
    void invalidateAfter(client, 'bankData');
    tellOtherTabs('bank-synced');
  });
}

/** Call it when an answer says that there may be new data, before its mutation ends. */
export function finishBankSync(client: QueryClient): void {
  // The list may have been read halfway. Its next answer must not look like another end.
  const { queryKey } = queries.connections();
  void client.cancelQueries({ queryKey, exact: true });
  client.setQueryData(queryKey, (list) =>
    list?.map((connection) => ({ ...connection, is_syncing: false })),
  );
  void invalidateAfter(client, 'bankData');
  tellOtherTabs('bank-synced');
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

function reportChanged(a: InvestmentConnectionResponse, b: InvestmentConnectionResponse) {
  return (
    a.last_synced_at !== b.last_synced_at ||
    a.last_report_date !== b.last_report_date ||
    a.history_from !== b.history_from ||
    a.history_complete !== b.history_complete
  );
}

/**
 * Follow accepted writes, including GETs that finish before a visit's POST. React can
 * batch both into one render, hiding the previous broker or the end of a sync.
 */
export function watchInvestmentConnection(client: QueryClient): void {
  const { queryKey } = queries.investmentConnection();
  let previous = client.getQueryData(queryKey);
  client.getQueryCache().subscribe((event) => {
    if (!isInvestment(event.query) || event.query.queryKey[1] !== 'connection') return;
    if (event.type !== 'updated' && event.type !== 'removed') return;
    const before = previous;
    const current = client.getQueryData(queryKey);
    previous = current;
    if (event.type !== 'updated' || event.action.type !== 'success') return;
    if (!current) {
      if (before || event.action.manual) {
        client.removeQueries({ predicate: isInvestmentData });
        void forget(client, isDashboard);
      }
      return;
    }
    if (before && before.id !== current.id) {
      void forget(client, (query) => isInvestmentData(query) || isDashboard(query));
      return;
    }
    if (current.sync_status !== 'idle' || before === undefined) return;
    const finished = before?.sync_status === 'running';
    if (finished || !before || reportChanged(before, current)) {
      void invalidateInvestments(client);
      if (finished) tellOtherTabs('investments-synced');
    }
  });
}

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
  source: 'manual' | 'automatic' = 'manual',
): (connection: InvestmentConnectionResponse | null) => boolean {
  const changes = brokerChangesOf(queryClient);
  const turn = ++changes.requested;
  const mark = getSessionMark();
  const firstValid = changes.firstValid;
  const { queryKey } = queries.investmentConnection();
  const before = queryClient.getQueryData(queryKey);
  return (connection) => {
    if (getSessionMark() !== mark) return false;
    const current = queryClient.getQueryData(queryKey);
    if (source === 'automatic') {
      // A visit observes a possible disconnection. It must never supersede
      // a later request or an explicit change published in the meantime. But it may
      // have started a sync that the other answer does not know about: ask again.
      if (turn !== changes.requested || firstValid !== changes.firstValid) {
        void queryClient.invalidateQueries({ queryKey });
        return false;
      }
      // A GET may have already observed a replacement or a more recent report.
      // If the answers conflict, keep the newer observation and recheck it.
      if (current !== before && current !== undefined) {
        const conflictingReport =
          current && connection && reportChanged(current, connection) &&
          (current.last_synced_at ?? '') >= (connection.last_synced_at ?? '');
        if (current?.id !== connection?.id || conflictingReport) {
          void queryClient.invalidateQueries({ queryKey });
          return false;
        }
      }
      // No broker on first load is ordinary: keep the dashboard intact.
      if (!connection && !current) return false;
      changes.firstValid = turn;
      setInvestmentConnection(queryClient, connection);
      return true;
    }
    if (turn < changes.firstValid) {
      // A disconnection is never too old: what it deleted may still be on screen.
      if (connection === null) void forgetBrokerData(queryClient);
      else void queryClient.invalidateQueries({ queryKey });
      return false;
    }
    // A GET or a visit may have already seen this broker disappear elsewhere.
    if (
      connection && before?.id === connection.id &&
      current !== undefined && current?.id !== connection.id
    ) return false;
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
