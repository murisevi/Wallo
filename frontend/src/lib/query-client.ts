import { QueryClient } from '@tanstack/react-query';
import { ApiError, NetworkError } from '@/lib/api';

const MINUTE_MS = 60_000;

/** Retry once, and only what may work the second time: a 4xx answer is final. */
export function shouldRetry(failureCount: number, error: Error): boolean {
  if (failureCount >= 1) return false;
  return error instanceof NetworkError || (error instanceof ApiError && error.status >= 500);
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 2 * MINUTE_MS,
        gcTime: 10 * MINUTE_MS,
        retry: shouldRetry,
        refetchOnWindowFocus: false,
      },
    },
  });
}
