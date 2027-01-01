import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { MutationObserver, QueryClient, type MutationOptions } from '@tanstack/react-query';
import { watchLostResults, type LostResult } from '@/lib/lost-results';

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const visit = (pathname: string) => Object.assign(globalThis, { window: { location: { pathname } } });
const client = new QueryClient();

afterEach(() => {
  client.clear();
  visit('/');
});

/** A change asked for from /goals, which ends when it is told. */
function ask(options: Partial<MutationOptions<void, Error, void>> = {}) {
  const told: LostResult[] = [];
  const stop = watchLostResults(client, (result) => told.push(result));
  visit('/goals');
  let end: (error?: Error) => void = () => {};
  const observer = new MutationObserver<void, Error, void>(client, {
    mutationFn: () =>
      new Promise((resolve, reject) => {
        end = (error) => (error ? reject(error) : resolve());
      }),
    ...options,
  });
  const leave = observer.subscribe(() => {});
  observer.mutate().catch(() => {});
  return {
    told,
    leave,
    finish: async (error?: Error) => {
      await wait(5);
      end(error);
      await wait(260);
      stop();
    },
  };
}

test('nothing is told while its page is still there', async () => {
  for (const error of [undefined, new Error('No')]) {
    const change = ask();
    await change.finish(error);
    assert.deepEqual(change.told, []);
  }
});

test('a failure is always told to who has left', async () => {
  const change = ask();
  change.leave();
  await change.finish(new Error('No'));
  assert.deepEqual(change.told.map(({ error }) => error?.message), ['No']);
});

test('what is saved is told only on another page', async () => {
  const here = ask();
  here.leave();
  await here.finish();
  assert.deepEqual(here.told, []);

  const away = ask();
  away.leave();
  visit('/transactions');
  await away.finish();
  assert.deepEqual(away.told, [{ error: null }]);
});

test('the page may still be leaving when it ends', async () => {
  const change = ask();
  const finished = change.finish(new Error('No'));
  await wait(50);
  change.leave();
  await finished;
  assert.equal(change.told.length, 1);
});

test('what the user has not asked for is not told', async () => {
  const change = ask({ meta: { isQuiet: true } });
  change.leave();
  visit('/transactions');
  await change.finish(new Error('No'));
  assert.deepEqual(change.told, []);
});
