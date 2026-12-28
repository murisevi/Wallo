import assert from 'node:assert/strict';
import { it } from 'node:test';
import { closureNotices, closuresPollDelay } from '@/lib/bank-closures';
import type { BankConnection, BankSessionClosure } from '@/types/settings';

const NOW = Date.parse('2026-06-01T12:00:00Z');
const at = (seconds: number) => new Date(NOW + seconds * 1_000).toISOString();
const HOUR = 3_600;

function closure(values: Partial<BankSessionClosure> = {}): BankSessionClosure {
  return {
    id: 'c', connection_id: 'a', status: 'pending', attempts: 1, max_attempts: 5,
    next_retry_at: null, expires_at: at(7 * 24 * HOUR), last_error_code: null,
    created_at: at(0), updated_at: at(0), ...values,
  };
}

const BANKS = [{ id: 'a', bank_name: 'Banco Sintético' }] as BankConnection[];

it('says which bank each closure belongs to', () => {
  const notices = closureNotices(
    [closure({ id: '1' }), closure({ id: '2', connection_id: 'b' }), closure({ id: '3', connection_id: null })],
    BANKS,
    NOW,
  );
  assert.deepEqual(
    notices.map(({ id, bank }) => [id, bank]),
    [['1', 'Banco Sintético'], ['2', 'Banco desvinculado'], ['3', 'Banco desvinculado']],
  );
});

it('leaves out what is closed, and does not call pending what has expired', () => {
  const statuses = closureNotices(
    [
      closure({ status: 'closed' }),
      closure(),
      closure({ expires_at: at(-1) }),
      closure({ status: 'failed', expires_at: at(-1) }),
      closure({ status: 'expired' }),
    ],
    BANKS,
    NOW,
  ).map(({ status }) => status);
  assert.deepEqual(statuses, ['pending', 'expired', 'failed', 'expired']);
});

it('only asks again while there is something that can change', () => {
  assert.equal(closuresPollDelay(undefined, NOW), false);
  assert.equal(closuresPollDelay([], NOW), false);
  const settled = [
    closure({ status: 'closed' }),
    closure({ status: 'failed' }),
    closure({ status: 'expired' }),
    closure({ expires_at: at(0) }),
  ];
  assert.equal(closuresPollDelay(settled, NOW), false);
  assert.equal(closuresPollDelay([...settled, closure()], NOW), 15_000);
});

it('waits for the next attempt, and longer the longer nothing happens', () => {
  assert.equal(closuresPollDelay([closure({ next_retry_at: at(120) })], NOW), 120_000);
  assert.equal(closuresPollDelay([closure({ updated_at: at(-HOUR) })], NOW), 900_000);
  // The one that comes first decides.
  const two = [closure({ next_retry_at: at(120) }), closure({ next_retry_at: at(60) })];
  assert.equal(closuresPollDelay(two, NOW), 60_000);
});

it('asks right after it expires, and at least every hour', () => {
  const ending = closure({ next_retry_at: at(HOUR), expires_at: at(60) });
  assert.equal(closuresPollDelay([ending], NOW), 61_000);
  assert.equal(closuresPollDelay([closure({ next_retry_at: at(48 * HOUR) })], NOW), HOUR * 1_000);
});

it('makes few requests for a closure that never ends', () => {
  let now = NOW;
  let polls = 0;
  for (let delay = closuresPollDelay([closure()], now); delay; delay = closuresPollDelay([closure()], now)) {
    now += delay;
    polls += 1;
  }
  assert.ok(polls < 200, `${polls} requests in seven days`);
});
