import type { BankConnection, BankSessionClosure } from '@/types/settings';

const MIN_POLL_MS = 15_000;
const MAX_POLL_MS = 60 * 60_000;

export interface ClosureNotice {
  id: string;
  bank: string;
  status: 'pending' | 'failed' | 'expired';
  attempts: number;
  maxAttempts: number;
  /** While pending: when Wallo stops trying. */
  expiresAt: Date;
}

const isExpired = (closure: BankSessionClosure, now: number) =>
  new Date(closure.expires_at).getTime() <= now;

/** The sessions that the provider has not confirmed as closed, with their bank. */
export function closureNotices(
  closures: readonly BankSessionClosure[],
  connections: readonly BankConnection[],
  now = Date.now(),
): ClosureNotice[] {
  const names = new Map(connections.map(({ id, bank_name }) => [id, bank_name]));
  return closures.flatMap((closure) => {
    if (closure.status === 'closed') return [];
    return {
      id: closure.id,
      bank: names.get(closure.connection_id ?? '') ?? 'Banco desvinculado',
      // The server says so the next time it goes over them.
      status: closure.status === 'pending' && isExpired(closure, now) ? 'expired' : closure.status,
      attempts: closure.attempts,
      maxAttempts: closure.max_attempts,
      expiresAt: new Date(closure.expires_at),
    };
  });
}

/**
 * When to ask again for the closures, or false if none can change. Not before the next
 * attempt of the server, and less and less often for one that does not progress.
 */
export function closuresPollDelay(
  closures: readonly BankSessionClosure[] | undefined,
  now = Date.now(),
): number | false {
  const delays = (closures ?? [])
    .filter((closure) => closure.status === 'pending' && !isExpired(closure, now))
    .map((closure) => {
      const nextRetry = closure.next_retry_at ? new Date(closure.next_retry_at).getTime() - now : 0;
      const sinceChange = now - new Date(closure.updated_at).getTime();
      const untilExpiry = new Date(closure.expires_at).getTime() - now;
      return Math.min(Math.max(nextRetry, sinceChange / 4, MIN_POLL_MS), untilExpiry + 1_000);
    });
  if (delays.length === 0) return false;
  return Math.min(Math.max(Math.min(...delays), MIN_POLL_MS), MAX_POLL_MS);
}
