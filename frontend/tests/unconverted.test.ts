import assert from 'node:assert/strict';
import { it } from 'node:test';
import { unconvertedNoticeText } from '@/lib/unconverted';

it('returns null when every currency has a rate', () => {
  assert.equal(unconvertedNoticeText([]), null);
  assert.equal(unconvertedNoticeText([], {}), null);
  assert.equal(unconvertedNoticeText([], { SEK: 0 }), null);
});

it('keeps the account-level message when no movement counts are given', () => {
  assert.equal(
    unconvertedNoticeText(['NOK']),
    'Las cifras no incluyen tu dinero en NOK: aún no hay tipo de cambio.',
  );
  assert.equal(
    unconvertedNoticeText(['XAF', 'NOK']),
    'Las cifras no incluyen tu dinero en NOK y XAF: aún no hay tipo de cambio.',
  );
});

it('names the exact count of unconverted movements per currency (E9)', () => {
  assert.equal(
    unconvertedNoticeText(['SEK'], { SEK: 1 }),
    'No incluye 1 movimiento en SEK: aún no hay tipo de cambio.',
  );
  assert.equal(
    unconvertedNoticeText(['SEK'], { SEK: 3 }),
    'No incluye 3 movimientos en SEK: aún no hay tipo de cambio.',
  );
  assert.equal(
    unconvertedNoticeText(['XAF', 'SEK'], { SEK: 3, XAF: 1 }),
    'No incluye 3 movimientos en SEK y 1 movimiento en XAF: aún no hay tipo de cambio.',
  );
});

it('combines counted period movements with balance-only unconverted currencies', () => {
  assert.equal(
    unconvertedNoticeText(['NOK', 'SEK'], { SEK: 3 }),
    'No incluye 3 movimientos en SEK y tu dinero en NOK: aún no hay tipo de cambio.',
  );
  assert.equal(
    unconvertedNoticeText([], { SEK: 2 }),
    'No incluye 2 movimientos en SEK: aún no hay tipo de cambio.',
  );
});
