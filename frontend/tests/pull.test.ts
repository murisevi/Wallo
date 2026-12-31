import assert from 'node:assert/strict';
import { it } from 'node:test';
import { isPull } from '@/hooks/usePullToReload';

const from = { clientX: 100, clientY: 100 };
const to = (dx: number, dy: number) => isPull(from, { clientX: 100 + dx, clientY: 100 + dy });

it('takes a long gesture down for a pull, wherever it drifts a little', () => {
  assert.deepEqual([to(0, 71), to(30, 100), to(-30, 100)], [true, true, true]);
});

it('does not take a short, upward or sideways gesture for one', () => {
  assert.deepEqual([to(0, 70), to(0, 0), to(0, -200)], [false, false, false]);
  assert.deepEqual([to(60, 100), to(-60, 100), to(200, 71)], [false, false, false]);
});
