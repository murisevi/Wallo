import assert from 'node:assert/strict';
import { it } from 'node:test';
import { pendingLabel } from '@/lib/pending';

it('tells how many movements are pending, and nothing without any', () => {
  assert.equal(pendingLabel(0), null);
  assert.match(pendingLabel(1) ?? '', /^Incluye 1 movimiento pendiente,/);
  assert.match(pendingLabel(2) ?? '', /^Incluye 2 movimientos pendientes,/);
});
