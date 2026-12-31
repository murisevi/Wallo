import assert from 'node:assert/strict';
import { it } from 'node:test';
import { formatPoints } from '@/components/features/investments/format';
import { accountLabel, convertedLabel, formatCurrency, maskIban, parseLocalDate } from '@/lib/format';

/** Intl separates the amount and the currency with a non-breaking space. */
const plain = (text: string | null) => text?.replace(/\u00a0/g, ' ');

it('writes every currency with its own symbol or code', () => {
  assert.equal(plain(formatCurrency('75.00', 'DKK')), '75,00 DKK');
  assert.equal(plain(formatCurrency('-10.05', 'EUR')), '-10,05 €');
  assert.equal(plain(formatCurrency('1234.56', 'EUR', 0)), '1235 €');
});

it('says what an amount in another currency is worth', () => {
  assert.equal(plain(convertedLabel('DKK', '10.05', 'EUR')), '≈ 10,05 €');
  assert.equal(plain(convertedLabel('DKK', 0, 'EUR')), '≈ 0,00 €');
});

it('does not repeat an amount that is already in the main currency', () => {
  assert.equal(convertedLabel('EUR', '10.05', 'EUR'), null);
});

it('says nothing without an exchange rate', () => {
  assert.equal(convertedLabel('SEK', null, 'EUR'), null);
});

it('tells apart the accounts that share an IBAN', () => {
  const iban = 'LT000000000000001234';
  assert.equal(accountLabel({ iban, currency: 'EUR' }), '·· 1234 · EUR');
  assert.equal(accountLabel({ iban, currency: 'DKK' }), '·· 1234 · DKK');
  assert.equal(accountLabel({ iban: null, name: 'Ahorro', currency: 'EUR' }), 'Ahorro · EUR');
  assert.equal(accountLabel({ iban: null, name: null, currency: 'EUR' }), 'EUR');
});

it('masks full IBANs and preserves already-masked dashboard IBANs', () => {
  assert.equal(maskIban('LT000000000000001234'), '**** 1234');
  assert.equal(maskIban('**** 1234'), '**** 1234');
  assert.equal(maskIban('   '), '—');
  assert.equal(maskIban(null), '—');
});

it('parses YYYY-MM-DD in local time without UTC shift', () => {
  const parsed = parseLocalDate('2026-05-01');
  assert.equal(parsed.getFullYear(), 2026);
  assert.equal(parsed.getMonth(), 4);
  assert.equal(parsed.getDate(), 1);
});

it('only signs differences that still differ from zero after rounding', () => {
  const options = { signed: true, decimals: 2 };
  assert.equal(formatPoints(-0.000049, options), '0,00');
  assert.equal(formatPoints(0.000049, options), '0,00');
  assert.equal(formatPoints(-0.00005, options), '−0,01');
  assert.equal(formatPoints(0.00005, options), '+0,01');
  assert.equal(formatPoints(-0.0004, { signed: true }), '0,0');
});
