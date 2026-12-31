import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { bankNotice, lastBankUpdate } from '@/lib/bank-status';
import type { BankConnection } from '@/types/settings';

const NOW = Date.parse('2026-06-01T12:00:00Z');

function bank(values: Partial<BankConnection> = {}): BankConnection {
  return {
    id: 'a', bank_name: 'Banco', bank_country: 'ES', bank_logo: null, status: 'active',
    accounts_count: 1, last_synced_at: '2026-06-01T10:00:00Z',
    last_success_at: '2026-06-01T09:00:00Z', is_syncing: false,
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
  assert.equal(
    limited?.message,
    'Banco no admite más consultas por ahora. Lo intentaremos dentro de unas horas. ' +
      'Los últimos completos son de hace 3 h.',
  );
  assert.equal(
    failed?.message,
    'No hemos podido actualizar todos los datos de Banco. Los últimos completos son de hace 3 h.',
  );
  assert.deepEqual([limited?.canRenew, failed?.canRenew], [false, false]);
});

it('does not date the data of a bank that never sent everything', () => {
  const failed = bankNotice(bank({ sync_error: 'failed', last_success_at: null }), NOW);
  assert.equal(failed?.message, 'No hemos podido actualizar todos los datos de Banco.');
  assert.equal(bankNotice(bank({ last_success_at: null }), NOW), null);
});

describe('how old the figures are', () => {
  const at = (minutes: number) => new Date(NOW - minutes * 60_000).toISOString();
  const bbva = bank({ bank_name: 'BBVA', last_success_at: at(8) });
  const danske = bank({ bank_name: 'Danske Bank', last_success_at: at(0) });
  const failed = { sync_error: 'failed', last_success_at: at(180) } as const;
  const line = (...banks: BankConnection[]) => lastBankUpdate(banks, NOW);

  it('goes by the bank that was updated the longest ago', () => {
    assert.equal(line(danske, bbva), 'Actualizado hace 8 min');
    const offset = { ...bbva, last_success_at: '2026-06-01T13:20:00+02:00' };
    assert.equal(line(offset, danske), 'Actualizado hace 40 min');
  });

  it('does not go by the balance, which can be newer than the movements', () => {
    assert.equal(line({ ...bbva, last_synced_at: at(0) }), 'Actualizado hace 8 min');
  });

  it('names the bank that failed', () => {
    assert.equal(line(danske, { ...bbva, ...failed }), 'Actualizado hace un momento, salvo BBVA');
    const limited = { ...bbva, ...failed, sync_error: 'rate_limited' as const };
    assert.equal(line(limited, danske), 'Actualizado hace un momento, salvo BBVA');
    // Also if its consent is about to end, which is what its notice says.
    const ending = { ...bbva, ...failed, session_valid_until: '2026-06-05T12:00:00Z' };
    assert.match(bankNotice(ending, NOW)?.message ?? '', /caduca el 5 de junio/);
    assert.equal(line(danske, ending), 'Actualizado hace un momento, salvo BBVA');
  });

  it('names each bank once', () => {
    const savings = { ...bbva, ...failed, id: 'b' };
    const other = { ...bbva, ...failed, id: 'c', bank_name: 'ING' };
    assert.equal(
      line(danske, { ...bbva, ...failed }, savings, other),
      'Actualizado hace un momento, salvo BBVA e ING',
    );
  });

  it('dates what there is when all of them failed', () => {
    const older = { ...danske, sync_error: 'failed' as const, last_success_at: at(26 * 60) };
    assert.equal(line({ ...bbva, ...failed }), 'Última actualización completa: hace 3 h');
    assert.equal(line({ ...bbva, ...failed }, older), 'Última actualización completa: hace 1 día');
  });

  it('does not take the balance of a bank for a full update', () => {
    const never = { ...danske, last_success_at: null };
    assert.equal(line(bbva, never), 'Actualizado hace 8 min, salvo Danske Bank');
    assert.equal(line(never), 'Sin actualización completa todavía');
    assert.equal(line({ ...never, sync_error: 'failed' }), 'Sin actualización completa todavía');
    assert.equal(
      line({ ...bbva, ...failed }, never),
      'Última actualización completa: hace 3 h, salvo Danske Bank',
    );
  });

  it('leaves out the banks whose consent has ended', () => {
    const expired = bank({ status: 'expired', last_success_at: at(9999) });
    assert.equal(line(expired, bbva), 'Actualizado hace 8 min');
    assert.equal(line(expired), null);
  });
});

it('says nothing about a disconnected bank, nor dates the figures by it', () => {
  const gone = bank({
    status: 'disconnected', session_valid_until: '2026-05-01T00:00:00Z', sync_error: 'failed',
  });
  assert.equal(bankNotice(gone, NOW), null);
  assert.equal(lastBankUpdate([gone], NOW), null);
  assert.equal(lastBankUpdate([], NOW), null);
});
