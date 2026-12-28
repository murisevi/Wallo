import assert from 'node:assert/strict';
import { it } from 'node:test';
import { bankNotice, lastBankUpdate } from '@/lib/bank-status';
import type { BankConnection } from '@/types/settings';

const NOW = Date.parse('2026-06-01T12:00:00Z');

function bank(values: Partial<BankConnection> = {}): BankConnection {
  return {
    id: 'a', bank_name: 'Banco', bank_country: 'ES', bank_logo: null, status: 'active',
    accounts_count: 1, last_synced_at: '2026-06-01T10:00:00Z',
    session_valid_until: '2026-11-01T00:00:00Z', sync_error: null,
    created_at: '2026-01-01T00:00:00Z', ...values,
  };
}

it('says nothing about a bank that works', () => {
  assert.equal(bankNotice(bank(), NOW), null);
  assert.equal(bankNotice(bank({ session_valid_until: null }), NOW), null);
});

it('asks to renew a consent that has ended or is about to', () => {
  const expired = bankNotice(bank({ status: 'expired', sync_error: 'session_expired' }), NOW);
  assert.equal(expired?.severity, 'error');
  assert.equal(expired?.canRenew, true);

  const ending = bankNotice(bank({ session_valid_until: '2026-06-10T12:00:00Z' }), NOW);
  assert.equal(ending?.message, 'Tu permiso con Banco caduca el 10 de junio.');
  assert.equal(ending?.canRenew, true);
});

it('explains why a bank could not be updated, without anything to press', () => {
  const limited = bankNotice(bank({ sync_error: 'rate_limited' }), NOW);
  const failed = bankNotice(bank({ sync_error: 'failed' }), NOW);
  assert.match(limited?.message ?? '', /no admite más consultas/);
  assert.match(failed?.message ?? '', /No hemos podido actualizar/);
  assert.deepEqual([limited?.canRenew, failed?.canRenew], [false, false]);
});

it('dates the figures by the bank that was updated the longest ago', () => {
  const recent = bank({ last_synced_at: '2026-06-01T11:00:00+00:00' });
  const old = bank({ last_synced_at: '2026-06-01T12:30:00+02:00' });
  const expired = bank({ status: 'expired', last_synced_at: '2026-01-01T00:00:00Z' });
  const never = bank({ last_synced_at: null });
  assert.equal(lastBankUpdate([recent, old, expired, never]), old.last_synced_at);
  assert.equal(lastBankUpdate([expired, never]), null);
});

it('says nothing about a disconnected bank, nor dates the figures by it', () => {
  const gone = bank({
    status: 'disconnected', session_valid_until: '2026-05-01T00:00:00Z', sync_error: 'failed',
  });
  assert.equal(bankNotice(gone, NOW), null);
  assert.equal(lastBankUpdate([gone]), null);
});
