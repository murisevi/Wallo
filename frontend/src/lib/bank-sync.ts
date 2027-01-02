import type { QueryClient } from '@tanstack/react-query';
import { bankingApi, mayHaveHappened } from '@/lib/api';
import { getSessionMark } from '@/lib/auth';
import { isServerSyncing } from '@/lib/bank-status';
import { queries } from '@/lib/queries';
import { isRecentGesture } from '@/lib/reload';

/** The key of every mutation that asks the banks for new data. */
export const BANK_SYNC = ['bank-sync'];

/**
 * - updated: there may be something new to read.
 * - recent: what is stored was recent enough, or the banks accept no more requests.
 * - running: the answer was lost, but the server goes on. See watchBankSync.
 */
export type BankSyncResult = 'updated' | 'recent' | 'running';

/** A reason to bring the data up to date, with when and in which session it happened. */
export interface BankVisit {
  visit: 'login' | 'reload' | 'automatic' | 'return';
  at: number;
  mark: string | null;
}

/** Ask the server whether it goes on. It answers no if it cannot be asked. */
async function goesOnWithout(client: QueryClient): Promise<boolean> {
  const { queryKey } = queries.connections();
  await client.invalidateQueries({ queryKey, exact: true });
  const state = client.getQueryState(queryKey);
  return state !== undefined && !state.isInvalidated && isServerSyncing(state.data);
}

/** A request that never got its answer is not repeated: the bank may have been asked. */
async function followed(
  client: QueryClient,
  request: Promise<BankSyncResult>,
): Promise<BankSyncResult> {
  try {
    return await request;
  } catch (error) {
    if (mayHaveHappened(error) && (await goesOnWithout(client))) return 'running';
    throw error;
  }
}

/** The user has pressed the button. */
export function syncBanksNow(client: QueryClient): Promise<BankSyncResult> {
  return followed(client, bankingApi.sync().then(() => 'updated'));
}

/**
 * React Query keeps a request without network and sends it later, so what it says is
 * decided when it leaves: by then the user may be another one, or not be waiting any more.
 */
export async function syncBanksOnVisit(
  client: QueryClient,
  { visit, at, mark }: BankVisit,
): Promise<BankSyncResult> {
  if (mark === null || mark !== getSessionMark()) return 'recent';
  const isWaiting = isRecentGesture(at);
  const answer =
    visit === 'login' && isWaiting
      ? bankingApi.syncOnLogin()
      : visit === 'reload' && isWaiting
        ? bankingApi.syncOnReload()
        : bankingApi.syncAutomatically();
  return followed(client, answer.then(({ updated }) => (updated ? 'updated' : 'recent')));
}
