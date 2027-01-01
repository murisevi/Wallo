import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { dayLabel, groupByDay, joinPages, shortDayLabel, type MovementPage } from '@/lib/movements';
import type { Transaction, TransactionList } from '@/types';

const movement = (id: string, date = '2026-12-30') => ({ id, date }) as Transaction;

const page = (ids: string[], overrides: Partial<MovementPage & TransactionList> = {}): MovementPage => {
  const { total = 60, total_pages = 3, isError = false, isFetching = false, dataUpdatedAt = 1 } = overrides;
  return {
    data: { transactions: ids.map((id) => movement(id)), total, total_pages, page: 1, page_size: 20 },
    isError,
    isFetching,
    dataUpdatedAt,
  };
};
const waiting: MovementPage = { data: undefined, isError: false, isFetching: true, dataUpdatedAt: 0 };
const failed: MovementPage = { data: undefined, isError: true, isFetching: false, dataUpdatedAt: 0 };

describe('the movements by days', () => {
  it('joins a day that is in two pages, and shows once what is in both', () => {
    const days = groupByDay([
      movement('a', '2026-12-31'),
      movement('b', '2026-12-30'),
      // Another one arrived between the two pages, and moved this one to the second.
      movement('b', '2026-12-30'),
      movement('c', '2026-12-30'),
      movement('d', '2026-12-28'),
    ]);
    assert.deepEqual(
      days.map(({ date, movements }) => [date, movements.map(({ id }) => id)]),
      [
        ['2026-12-31', ['a']],
        ['2026-12-30', ['b', 'c']],
        ['2026-12-28', ['d']],
      ],
    );
  });

  it('names the days as a person does, with the year only when it is another one', () => {
    const now = new Date(2026, 0, 2, 0, 5);
    assert.equal(dayLabel('2026-01-02', now), 'Hoy');
    assert.equal(dayLabel('2026-01-01', now), 'Ayer');
    assert.equal(dayLabel('2026-01-05', now), 'Lunes, 5 ene');
    assert.equal(dayLabel('2025-12-31', now), 'Miércoles, 31 dic 2025');
  });

  it('is not one day off when the clocks change', () => {
    assert.equal(dayLabel('2026-03-28', new Date(2026, 2, 29, 23, 0)), 'Ayer');
    assert.equal(dayLabel('2026-10-24', new Date(2026, 9, 25, 23, 0)), 'Ayer');
  });
});

describe('the pages as one list', () => {
  it('ends at the first page that is missing, so that no gap goes unseen', () => {
    const list = joinPages([page(['a']), waiting, page(['c'])]);
    assert.deepEqual(list.movements.map(({ id }) => id), ['a']);
    assert.deepEqual([list.loaded, list.isPending, list.isLoadingMore], [1, false, true]);

    const broken = joinPages([page(['a']), failed]);
    assert.deepEqual([broken.loaded, broken.hasFailed, broken.isLoadingMore], [1, true, false]);
    assert.deepEqual([joinPages([waiting]).isPending, joinPages([failed]).isPending], [true, true]);
  });

  it('asks again for the pages from before a movement arrived', () => {
    const old = page(['a'], { total: 60, dataUpdatedAt: 1 });
    const recent = page(['b'], { total: 61, total_pages: 4, dataUpdatedAt: 2 });
    const list = joinPages([old, recent]);
    assert.deepEqual([list.outdated, list.total, list.totalPages], [[1], 61, 4]);
    // Not while something is on its way, nor again and again without connection.
    assert.deepEqual(joinPages([old, { ...recent, isFetching: true }]).outdated, []);
    assert.deepEqual(joinPages([{ ...old, isError: true }, recent]).outdated, []);
    assert.deepEqual(joinPages([page(['a']), page(['b'])]).outdated, []);
  });

  it('knows when a movement is missing although the total is the same', () => {
    const ids = (from: number, to: number) => Array.from({ length: to - from }, (_, index) => `m${from + index}`);
    const first = page(ids(0, 20), { total: 40, total_pages: 2 });
    const isUneven = (...pages: MovementPage[]) => joinPages(pages).isUneven;
    assert.equal(isUneven(first, page(ids(20, 40), { total: 40, total_pages: 2 })), false);
    // One left and another arrived: the last of the first page is the first of the second.
    assert.equal(isUneven(first, page(ids(19, 39), { total: 40, total_pages: 2 })), true);
    // The last page is shorter, and the ones that are not loaded are not missing.
    assert.equal(isUneven(first, page(ids(20, 23), { total: 23, total_pages: 2, dataUpdatedAt: 2 })), false);
    assert.equal(isUneven(first, waiting), false);
    assert.equal(isUneven(page([], { total: 0, total_pages: 1 })), false);
    assert.equal(isUneven(waiting), false);
  });
});

it('says the day of a row in a word or as a date', () => {
  const now = new Date(2027, 0, 1, 9, 30);
  const labels = ['2027-01-01', '2026-12-31', '2026-12-28'].map((day) => shortDayLabel(day, now));
  assert.deepEqual(labels, ['Hoy', 'Ayer', '28 dic']);
});
