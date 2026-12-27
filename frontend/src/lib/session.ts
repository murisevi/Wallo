import type { QueryClient } from '@tanstack/react-query';
import { clearToken, getToken, setToken } from '@/lib/auth';

/** Only the most recent authentication attempt may update this provider. */
export function createAuthAttempts() {
  let generation = 0;
  return {
    invalidate() {
      generation++;
    },
    async run<T>(request: () => Promise<T>, accept: (result: T) => void): Promise<void> {
      const attempt = ++generation;
      const token = getToken();
      const current = () => generation === attempt && getToken() === token;
      let result: T;
      try {
        result = await request();
      } catch (error) {
        if (current()) throw error;
        return;
      }
      if (current()) accept(result);
    },
  };
}

/**
 * Everything in the query cache belongs to one user. These are the only two ways of
 * changing user, and both leave the cache empty: clearing it also aborts the requests
 * in flight, and lib/api.ts rejects the answers to a token that is no longer in use.
 */

export function startSession(queryClient: QueryClient, token: string): void {
  queryClient.clear();
  setToken(token);
}

export function endSession(queryClient: QueryClient): void {
  clearToken();
  queryClient.clear();
}
