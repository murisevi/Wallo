import { getSessionMark } from '@/lib/auth';
import { hasJustReloaded, isRecentGesture } from '@/lib/reload';

/**
 * How each session starts bringing its data up to date, once for each source. It is kept
 * only in memory: after reloading the page, nobody has just signed in.
 */

export type SyncChannel = 'banking' | 'investments';
/** `skip`: it has already started here, or another tab takes care of it. */
type InitialSyncMode = 'login' | 'reload' | 'automatic' | 'skip';

/** `at`: when the user sent the password. By the time the answer arrives, they may be gone. */
let login: { mark: string | null; at: number } | null = null;
let externalMark: string | null = null;
const taken = new Map<SyncChannel, string>();

/** The user has just signed in here. Call it once the session has started. */
export function markLoginSyncPending(at: number): void {
  login = { mark: getSessionMark(), at };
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
  // A tab can wait hidden for hours between signing in and this.
  if (login?.mark === mark && isRecentGesture(login.at)) return 'login';
  return hasJustReloaded() ? 'reload' : 'automatic';
}

/** When the user did what started this. It goes with the request until it is sent. */
export function startedAt(mode: InitialSyncMode | 'return'): number {
  if (mode === 'login') return login?.at ?? NaN; // Not known: never recent
  return mode === 'reload' ? performance.timeOrigin : Date.now();
}

/** What was started never reached the server: the next call has to start it again. */
export function retryInitialSync(channel: SyncChannel): void {
  taken.delete(channel);
}

export function clearLoginSyncState(): void {
  login = null;
  externalMark = null;
  taken.clear();
}
