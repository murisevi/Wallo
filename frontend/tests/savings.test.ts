import assert from 'node:assert/strict';
import { it } from 'node:test';
import { parseBalance } from '@/lib/savings';

it('reads a balance as it is written in Spanish, or without thousands', () => {
  const written = {
    '2010': '2010',
    '2.010': '2010',
    '2.010,50': '2010.50',
    '1.002.010,5': '1002010.5',
    '2010,50': '2010.50',
    '2010.50': '2010.50',
    ' 2 010,50 € ': '2010.50',
    '0': '0',
  };
  for (const [typed, expected] of Object.entries(written)) {
    assert.equal(parseBalance(typed), expected, typed);
  }
});

it('rejects what is not a balance', () => {
  for (const typed of ['', 'x', '-5', '1,234', '2.0100', '1.2.3', '12.34,5', '12345678901']) {
    assert.equal(parseBalance(typed), null, typed);
  }
});
