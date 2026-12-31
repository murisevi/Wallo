import { CancelledError, skipToken, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { mayHaveHappened } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';

/** Stands for the goal being created, which has no id yet. */
export const NEW_GOAL = 'new';

/**
 * The goals with a change on its way. In the cache, because the change goes on when the
 * user leaves the page, and has to be forgotten when the session ends.
 */
const CHANGING_KEY = ['changing-goals'];

const goalsChanging = (client: QueryClient) => client.getQueryData<string[]>(CHANGING_KEY) ?? [];

/** Wait until the list has been read again after a change, or cannot be. */
async function listReloaded(client: QueryClient): Promise<void> {
  const list = queries.goals();
  while (client.getQueryState(list.queryKey)?.isInvalidated) {
    try {
      await client.fetchQuery(list);
    } catch (error) {
      // Another change cancels this reload and starts its own: wait for that one.
      if (!(error instanceof CancelledError)) return;
    }
  }
}

/**
 * One change at a time for each goal. The edit window sends every field, so opening it
 * with data from before the last change would undo that change.
 */
export function useGoalChanges() {
  const client = useQueryClient();
  const { data: changing = [] } = useQuery<string[]>({ queryKey: CHANGING_KEY, queryFn: skipToken });

  async function change(
    goal: string,
    save: () => Promise<unknown>,
    { onSaved, onError }: { onSaved?: () => void; onError: (error: unknown) => void },
  ): Promise<void> {
    if (goalsChanging(client).includes(goal)) return;
    client.setQueryData(CHANGING_KEY, [...goalsChanging(client), goal]);
    try {
      await save();
      onSaved?.();
      await listReloaded(client);
    } catch (error) {
      if (mayHaveHappened(error)) {
        void invalidateAfter(client, 'goals');
        await listReloaded(client);
      }
      onError(error);
    } finally {
      client.setQueryData(
        CHANGING_KEY,
        goalsChanging(client).filter((other) => other !== goal),
      );
    }
  }

  return { changing, change };
}
