import type { Mutation, QueryClient } from '@tanstack/react-query';

/** How a change ended that nobody on the screen was waiting for any more. */
export interface LostResult {
  /** Why it failed, or null if it is saved. */
  error: Error | null;
}

/** So long after it ends, a page that was being left has already been left. */
const LEAVING_MS = 200;

/**
 * What asks for a change says how it ended, but the user may leave its page before. Then it is
 * told here: always if it failed, and if it went well only to who is already on another page.
 * With `meta.isQuiet`, a mutation is not something that the user has to know about.
 */
export function watchLostResults(
  client: QueryClient,
  tell: (result: LostResult) => void,
): () => void {
  const askedFrom = new WeakMap<Mutation, string>();
  const observers = new WeakMap<Mutation, number>();
  const timers = new Set<ReturnType<typeof setTimeout>>();
  const stop = client.getMutationCache().subscribe((event) => {
    const { mutation, type } = event;
    if (!mutation || mutation.meta?.isQuiet) return;
    if (type === 'observerAdded') observers.set(mutation, (observers.get(mutation) ?? 0) + 1);
    if (type === 'observerRemoved') observers.set(mutation, (observers.get(mutation) ?? 1) - 1);
    if (type !== 'updated') return;
    const { action } = event;
    if (action.type === 'pending') askedFrom.set(mutation, window.location.pathname);
    if (action.type !== 'error' && action.type !== 'success') return;
    const error = action.type === 'error' ? action.error : null;
    const timer = setTimeout(() => {
      timers.delete(timer);
      if ((observers.get(mutation) ?? 0) > 0 || !askedFrom.has(mutation)) return;
      if (error || askedFrom.get(mutation) !== window.location.pathname) tell({ error });
    }, LEAVING_MS);
    timers.add(timer);
  });
  return () => {
    stop();
    timers.forEach(clearTimeout);
  };
}
