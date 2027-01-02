import { QueryClient } from '@tanstack/react-query';
import { mayHaveHappened } from '@/lib/api';
import { watchBankSync, watchInvestmentConnection } from '@/lib/invalidation';

const MINUTE_MS = 60_000;

/** Retry once, and only what may work the second time: a 4xx answer is final. */
export function shouldRetry(failureCount: number, error: Error): boolean {
  return failureCount < 1 && mayHaveHappened(error);
}

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 2 * MINUTE_MS,
        gcTime: 10 * MINUTE_MS,
        retry: shouldRetry,
        refetchOnWindowFocus: false,
      },
      // By default a change without connection waits for it, and leaves when the user may
      // have discarded it already. Here it fails at once, and who asked for it says so.
      mutations: { networkMode: 'always' },
    },
  });
  watchInvestmentConnection(client);
  watchBankSync(client);
  return client;
}
