import assert from 'node:assert/strict';
import { it } from 'node:test';
import { measurePassword, passwordProblem } from '@/lib/password';

it('counts characters as the server does, and not as JavaScript', () => {
  const emojis = '🔑'.repeat(8);
  assert.equal(emojis.length, 16);
  assert.deepEqual(measurePassword(emojis), { chars: 8, bytes: 32 });
  assert.match(passwordProblem(emojis) ?? '', /llevas 8/);
  assert.equal(passwordProblem('🔑'.repeat(15)), null);
});

it('accepts from 15 characters to 72 bytes', () => {
  assert.match(passwordProblem('a'.repeat(14)) ?? '', /llevas 14/);
  assert.equal(passwordProblem('a'.repeat(15)), null);
  assert.equal(passwordProblem('a'.repeat(72)), null);
  assert.match(passwordProblem('a'.repeat(73)) ?? '', /llevas 73/);
});

it('measures the bytes of accents, and of a letter with its accent apart', () => {
  assert.deepEqual(measurePassword('ñ'), { chars: 1, bytes: 2 });
  assert.deepEqual(measurePassword('n\u0303'), { chars: 2, bytes: 3 });
  assert.equal(passwordProblem('ñ'.repeat(36)), null);
  assert.match(passwordProblem('ñ'.repeat(37)) ?? '', /llevas 74/);
});
