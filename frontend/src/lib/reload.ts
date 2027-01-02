import { getSessionMark } from '@/lib/auth';

/**
 * Whether the user has just reloaded the page. It is the only visit that is told to the
 * banks as a request of the user, so in doubt the answer is no.
 */

/**
 * Kept in the tab while only the user can reload the page, and taken away before the code
 * does. A full storage can still be read and deleted, but not written: what has to be
 * noted in it must be that the reload counts, never that it does not.
 */
const ONLY_BY_USER_KEY = 'wallo:reloads_are_by_user';
/** A gesture older than this no longer says that the user is waiting. */
export const GESTURE_LASTS_MS = 60_000;

/** The session of a page that started as a reload, or null for any other one. */
let reloadedSession: string | null = null;

/** Whether that moment is recent. A clock that went back is not trusted. */
export function isRecentGesture(at: number): boolean {
  const age = Date.now() - at;
  return age >= 0 && age <= GESTURE_LASTS_MS;
}

function startedAsReload(): boolean {
  // In development, Next reloads the page on its own after some changes.
  if (process.env.NODE_ENV === 'development') return false;
  const [entry] = performance.getEntriesByType('navigation') as PerformanceNavigationTiming[];
  // A tab that the browser restores can say "reload" too, but there was no page to unload.
  return (
    entry?.type === 'reload' &&
    entry.unloadEventStart > 0 &&
    !(document as { wasDiscarded?: boolean }).wasDiscarded
  );
}

/** Whether the page before this one left it noted. Notes the same for the next one. */
function takeOnlyByUser(): boolean {
  try {
    const wasNoted = sessionStorage.getItem(ONLY_BY_USER_KEY) !== null;
    if (!wasNoted) sessionStorage.setItem(ONLY_BY_USER_KEY, '1');
    return wasNoted;
  } catch {
    return false; // Without storage, or without room in it, no reload counts.
  }
}

/**
 * Look at how this page started, and watch for when the code is going to reload it. Call it
 * once, before the router starts (src/instrumentation-client.ts).
 *
 * The router of Next reloads the page when the user goes back or forward to an entry of the
 * history that is not its own. Nothing else does in production, and ESLint forbids it here.
 * tests/sync/reload.mjs checks that a new version of Next has not added any other.
 */
export function captureReload(): void {
  if (typeof window === 'undefined') return;
  const wasByUser = takeOnlyByUser();
  reloadedSession = wasByUser && startedAsReload() ? getSessionMark() : null;
  window.addEventListener('popstate', ({ state }: PopStateEvent) => {
    if (!state || (state as { __NA?: boolean }).__NA) return;
    try {
      sessionStorage.removeItem(ONLY_BY_USER_KEY);
    } catch {
      // It cannot be read either: see takeOnlyByUser.
    }
  });
}

/** In this page, with this session and a moment ago. */
export function hasJustReloaded(): boolean {
  return (
    reloadedSession !== null &&
    reloadedSession === getSessionMark() &&
    isRecentGesture(performance.timeOrigin)
  );
}
