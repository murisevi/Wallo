import type { QueryClient } from '@tanstack/react-query';
import { clearToken, setToken } from '@/lib/auth';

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
