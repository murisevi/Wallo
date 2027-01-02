import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { csvFilename, movePeriod, reportParams } from '@/lib/report-period';
import type { ViewPeriod } from '@/types/reports';

function periodIndex(period: ViewPeriod, date: Date): number {
  const year = date.getFullYear();
  const month = date.getMonth();
  if (period === 'month') return year * 12 + month;
  if (period === 'quarter') return year * 4 + Math.floor(month / 3);
  return year;
}

function allDaysOfYear(year: number): Date[] {
  const days: Date[] = [];
  for (let d = new Date(year, 0, 1); d.getFullYear() === year; d = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1)) {
    days.push(d);
  }
  return days;
}

describe('movePeriod', () => {
  for (const period of ['month', 'quarter', 'year'] as const) {
    it(`moves backward and forward without skipping or repeating any ${period} from every day of a leap and common year`, () => {
      for (const year of [2024, 2026]) {
        const days = allDaysOfYear(year);
        assert.equal(days.length, year === 2024 ? 366 : 365);

        for (const day of days) {
          const base = periodIndex(period, day);

          const prev = movePeriod(period, day, -1);
          assert.equal(prev.getDate(), 1);
          assert.equal(periodIndex(period, prev), base - 1);
          const backFromPrev = movePeriod(period, prev, 1);
          assert.equal(backFromPrev.getDate(), 1);
          assert.equal(periodIndex(period, backFromPrev), base);
          assert.equal(backFromPrev.getFullYear(), day.getFullYear());
          assert.equal(backFromPrev.getMonth(), day.getMonth());

          const next = movePeriod(period, day, 1);
          assert.equal(next.getDate(), 1);
          assert.equal(periodIndex(period, next), base + 1);
          const backFromNext = movePeriod(period, next, -1);
          assert.equal(backFromNext.getDate(), 1);
          assert.equal(periodIndex(period, backFromNext), base);
          assert.equal(backFromNext.getFullYear(), day.getFullYear());
          assert.equal(backFromNext.getMonth(), day.getMonth());
        }
      }
    });
  }

  it('handles Dec 31, Jan 31, Mar 31 and Feb 29 explicitly (E3)', () => {
    const dec31 = new Date(2026, 11, 31);
    assert.deepEqual(reportParams('month', movePeriod('month', dec31, -1), null), {
      period: 'month',
      date: '2026-11-01',
    });
    assert.deepEqual(reportParams('quarter', movePeriod('quarter', dec31, -1), null), {
      period: 'quarter',
      date: '2026-09-01',
    });

    const jan31 = new Date(2026, 0, 31);
    assert.deepEqual(reportParams('month', movePeriod('month', jan31, 1), null), {
      period: 'month',
      date: '2026-02-01',
    });

    const mar31 = new Date(2026, 2, 31);
    assert.deepEqual(reportParams('month', movePeriod('month', mar31, -1), null), {
      period: 'month',
      date: '2026-02-01',
    });

    const feb29 = new Date(2024, 1, 29);
    assert.deepEqual(reportParams('year', movePeriod('year', feb29, 1), null), {
      period: 'year',
      date: '2025-02-01',
    });
  });

  it('does not mutate the input Date', () => {
    const original = new Date(2026, 11, 31);
    const snapshot = original.getTime();
    movePeriod('month', original, -1);
    assert.equal(original.getTime(), snapshot);
  });
});

describe('csvFilename (E17)', () => {
  it('uses the exported period instead of today for month, quarter, year and week', () => {
    assert.equal(csvFilename('month', '2025-11-01'), 'wallo_movimientos_2025-11.csv');
    assert.equal(csvFilename('quarter', '2025-10-01'), 'wallo_movimientos_2025-T4.csv');
    assert.equal(csvFilename('quarter', '2026-01-15'), 'wallo_movimientos_2026-T1.csv');
    assert.equal(csvFilename('year', '2025-01-01'), 'wallo_movimientos_2025.csv');
    assert.equal(
      csvFilename('week', '2026-03-08'),
      'wallo_movimientos_2026-03-08_2026-03-14.csv',
    );
    assert.equal(
      csvFilename('week', '2024-02-22'),
      'wallo_movimientos_2024-02-22_2024-02-28.csv',
    );
    assert.equal(
      csvFilename('week', '2024-02-29'),
      'wallo_movimientos_2024-02-29_2024-02-29.csv',
    );
    assert.equal(
      csvFilename('week', '2026-03-29'),
      'wallo_movimientos_2026-03-29_2026-03-31.csv',
    );
  });
});
