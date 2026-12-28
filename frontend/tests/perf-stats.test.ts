import assert from 'node:assert/strict';
import { it } from 'node:test';
import { countRepeated, percentile, summarize } from './perf/stats.mjs';

it('takes percentiles by nearest rank', () => {
  const values = [40, 10, 30, 20];
  assert.deepEqual([0.5, 0.75, 0.95].map((p) => percentile(values, p)), [20, 30, 40]);
  assert.deepEqual([0.5, 0.75].map((p) => percentile([3, 1, 2], p)), [2, 3]);
  const twenty = Array.from({ length: 20 }, (_, n) => n + 1);
  assert.deepEqual([0.5, 0.75, 0.95].map((p) => percentile(twenty, p)), [10, 15, 19]);
  assert.equal(percentile([7], 0.95), 7);
  assert.equal(percentile([], 0.5), null);
  assert.deepEqual(values, [40, 10, 30, 20]);
});

it('counts apart what never finished, instead of losing it among the times', () => {
  const row = summarize([
    { ms: 300, feedback: 10, cls: 0.0123 },
    { ms: null, feedback: 20, cls: 0 },
    { ms: null, feedback: null, cls: 0 },
    { ms: 100, feedback: null, cls: 0 },
  ]);
  assert.deepEqual(row, {
    ms: 100, ms_p75: 300, ms_p95: 300,
    feedback: 10, feedback_p75: 20, feedback_p95: 20,
    cls: 0, samples: 4, unsettled: 2,
  });
  const none = summarize([{ ms: null, feedback: null, cls: 0 }]);
  assert.deepEqual([none.ms, none.feedback, none.unsettled], [null, null, 1]);
});

it('tells two searches apart by what they send', () => {
  const search = (body: string) => ({ method: 'POST', url: '/api/v1/transactions/search', body });
  assert.equal(countRepeated([search('{"search":"a"}'), search('{"search":"b"}')]), 0);
  assert.equal(countRepeated([search('{"search":"a"}'), search('{"search":"a"}')]), 1);
  assert.equal(countRepeated([]), 0);
});
