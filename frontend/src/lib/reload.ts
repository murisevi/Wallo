import { getSessionMark } from '@/lib/auth';

/**
 * Whether the user has just reloaded the page. It is the only visit that is told to the
 * banks as a request of the user, so in doubt the answer is no.
 */

/** Left for the page that comes next when it is not the user who reloads this one. */
const BY_CODE_KEY = 'wallo:reloaded_by_code';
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

function takeReloadByCode(): boolean {
  try {
    const wasByCode = sessionStorage.getItem(BY_CODE_KEY) !== null;
    sessionStorage.removeItem(BY_CODE_KEY);
    return wasByCode;
  } catch {
    return true;
  }
}

/**
 * Look at how this page started, and note if it is going to be reloaded by code. Call it
 * once, before the router starts (src/instrumentation-client.ts).
 *
 * The router of Next reloads the page when the user goes back or forward to an entry of the
 * history that is not its own. Nothing else does in production, and ESLint forbids it here.
 * tests/sync/reload.mjs checks that a new version of Next has not added any other.
 */
export function captureReload(): void {
  if (typeof window === 'undefined') return;
  const wasByCode = takeReloadByCode();
  reloadedSession = !wasByCode && startedAsReload() ? getSessionMark() : null;
  window.addEventListener('popstate', ({ state }: PopStateEvent) => {
    if (!state || (state as { __NA?: boolean }).__NA) return;
    try {
      sessionStorage.setItem(BY_CODE_KEY, '1');
    } catch {
      // Without storage, no reload counts: see takeReloadByCode.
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
