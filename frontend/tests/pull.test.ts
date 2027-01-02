import assert from 'node:assert/strict';
import { it } from 'node:test';
import { isPull } from '@/hooks/usePullToReload';

/** A finger that goes through these points, counted from where it starts. */
const through = (...way: Array<[number, number]>) =>
  isPull([[0, 0], ...way].map(([dx, dy]) => ({ clientX: 100 + dx, clientY: 100 + dy })));
const to = (dx: number, dy: number) => through([dx, dy]);

it('takes a long gesture down for a pull, wherever it drifts a little', () => {
  assert.deepEqual([to(0, 71), to(30, 100), to(-30, 100)], [true, true, true]);
});

it('does not take a short, upward or sideways gesture for one', () => {
  assert.deepEqual([to(0, 70), to(0, 0), to(0, -200)], [false, false, false]);
  assert.deepEqual([to(60, 100), to(-60, 100), to(200, 71)], [false, false, false]);
});

it('looks at the whole way, not only at where it ends', () => {
  assert.equal(through([3, 40], [-6, 80], [8, 120]), true);
  assert.equal(through([9, 0], [9, 120]), true); // A finger is never still
  // Sideways first, in the middle, and only for a moment.
  assert.equal(through([190, 0], [8, 80]), false);
  assert.equal(through([0, 60], [-70, 62], [0, 130]), false);
  assert.equal(through([11, 5], [11, 120]), false);
});

it('needs to have moved', () => {
  assert.deepEqual([isPull([]), through()], [false, false]);
});
