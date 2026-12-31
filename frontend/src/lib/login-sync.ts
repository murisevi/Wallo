import { getSessionMark } from '@/lib/auth';
import { hasJustReloaded } from '@/lib/reload';

/**
 * How each session starts bringing its data up to date, once for each source. It is kept
 * only in memory: after reloading the page, nobody has just signed in.
 */

export type SyncChannel = 'banking' | 'investments';
/** `skip`: it has already started here, or another tab takes care of it. */
type InitialSyncMode = 'login' | 'reload' | 'automatic' | 'skip';

let loginMark: string | null = null;
let externalMark: string | null = null;
const taken = new Map<SyncChannel, string>();

/** The user has just signed in here. Call it once the session has started. */
export function markLoginSyncPending(): void {
  loginMark = getSessionMark();
}

/** Another tab has changed the session, and it is the one that asks for new data. */
export function markExternalSessionChange(): void {
  externalMark = getSessionMark();
}

/** What to start now. Only the first call of each session gets something to do. */
export function takeInitialSyncMode(channel: SyncChannel): InitialSyncMode {
  const mark = getSessionMark();
  if (mark === null || mark === externalMark || taken.get(channel) === mark) return 'skip';
  taken.set(channel, mark);
  if (mark === loginMark) return 'login';
  return hasJustReloaded() ? 'reload' : 'automatic';
}

/** What was started never reached the server: the next call has to start it again. */
export function retryInitialSync(channel: SyncChannel): void {
  taken.delete(channel);
}

export function clearLoginSyncState(): void {
  loginMark = externalMark = null;
  taken.clear();
}
