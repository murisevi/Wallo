import assert from 'node:assert/strict';
import { it } from 'node:test';
import { parseLocalDate } from '@/lib/format';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import {
  buildRecurringUpdate,
  buildSeedCreateValues,
  dueDates,
  mergeCandidates,
  overdueDays,
  periodicityLabel,
  projectMonthEvents,
  projectedMonthEndBalance,
  reactivatedMessage,
  recentPriceChangePct,
  recurringEditForm,
  recurringLinkLabel,
  signalLabel,
  statusLabel,
  suggestNextDate,
  toIsoDate,
} from '@/lib/recurring';
import type { RecurringCharge, RecurringPayment } from '@/types/recurring';

function sampleCharge(overrides: Partial<RecurringCharge> = {}): RecurringCharge {
  return {
    id: 'rc-1',
    display_name: 'StreamBox',
    merchant_key: 'STREAMBOX',
    direction: 'DBIT',
    source: 'auto',
    amount: '15.99',
    amount_min: '12.99',
    amount_max: '15.99',
    amount_type: 'fixed',
    currency: 'EUR',
    converted_amount: '15.99',
    monthly_equivalent: '15.99',
    periodicity: 'MONTHLY',
    anchor_type: 'FIXED_DOM',
    anchor_value: 15,
    weekend_mode: 'none',
    status: 'active',
    end_reason: null,
    user_confirmed: true,
    confidence: 0.92,
    occurrence_count: 5,
    first_seen_date: '2026-01-15',
    last_seen_date: '2026-05-15',
    next_predicted_date: '2026-06-15',
    previous_amount: null,
    price_changed_at: null,
    paused_at: null,
    ended_at: null,
    is_user_modified: false,
    match_merchant_pattern: null,
    match_amount_min: null,
    match_amount_max: null,
    is_installment: false,
    installment_total: null,
    installment_paid: null,
    installment_start_date: null,
    contract_end_date: null,
    category_id: null,
    category_name: 'Suscripciones',
    category_icon: 'repeat',
    account_id: null,
    notes: null,
    signals: ['direct_debit'],
    ...overrides,
  };
}

it('formats all 8 periodicities, lifecycle statuses, and banking signals in Spanish', () => {
  assert.equal(periodicityLabel('WEEKLY'), 'Semanal');
  assert.equal(periodicityLabel('BIWEEKLY'), 'Quincenal');
  assert.equal(periodicityLabel('BIMONTHLY'), 'Bimestral');
  assert.equal(periodicityLabel('QUARTERLY'), 'Trimestral');
  assert.equal(periodicityLabel('SEMIANNUAL'), 'Semestral');
  assert.equal(periodicityLabel('ANNUAL'), 'Anual');
  assert.equal(statusLabel('suggested'), 'Por revisar');
  assert.equal(statusLabel('overdue'), 'Atrasado');
  assert.equal(signalLabel('direct_debit'), 'Adeudo directo');
});

it('does not say that a suggestion is recurring', () => {
  const movement = { recurring_display_name: 'Gimnasio' };
  assert.equal(
    recurringLinkLabel({ ...movement, recurring_status: 'suggested' }),
    'Posible recurrente: Gimnasio',
  );
  assert.equal(
    recurringLinkLabel({ ...movement, recurring_status: 'active' }),
    'Recurrente: Gimnasio',
  );
});

it('computes overdue days and recent price hikes within 35 days', () => {
  const today = new Date(2026, 5, 20); // June 20, 2026
  const late = sampleCharge({
    status: 'overdue',
    next_predicted_date: '2026-06-15',
    previous_amount: '12.99',
    price_changed_at: '2026-06-01',
  });
  assert.equal(overdueDays(late, today), 5);
  assert.equal(recentPriceChangePct(late, today), 23);

  const staleChange = sampleCharge({
    previous_amount: '12.99',
    price_changed_at: '2026-04-01',
  });
  assert.equal(recentPriceChangePct(staleChange, today), null);
});

it('projects month-end balance without modifying available balance semantics', () => {
  assert.equal(projectedMonthEndBalance('1500.00', '320.50', '500.00'), 1679.5);
  assert.equal(projectedMonthEndBalance(null, '100.00', '0.00'), null);
});

const paid = (charge: string, date: string): RecurringPayment => ({
  charge_id: charge,
  transaction_id: `${charge}-${date}`,
  date,
  amount: '12.99',
  currency: 'EUR',
  converted_amount: null,
});

/** State of each day of a month, as "day state". */
function calendar(
  charge: RecurringCharge,
  payments: RecurringPayment[],
  year: number,
  month: number,
  today: Date,
): string[] {
  const events = [...projectMonthEvents([charge], payments, year, month - 1, today)];
  return events
    .flatMap(([day, list]) => list.map((event) => `${day} ${event.state}`))
    .sort((a, b) => parseInt(a) - parseInt(b));
}

it('shows in the calendar every payment of a past month, and not only the last one', () => {
  const today = new Date(2026, 4, 18);
  const charge = sampleCharge({ price_changed_at: '2026-04-15' });
  const payments = ['2026-03-15', '2026-04-15', '2026-05-15'].map((d) => paid('rc-1', d));
  payments.push(paid('of-a-series-not-shown', '2026-03-20'));
  assert.deepEqual(calendar(charge, payments, 2026, 3, today), ['15 paid']);
  assert.deepEqual(calendar(charge, payments, 2026, 4, today), ['15 paid_changed']);
  assert.deepEqual(calendar(charge, payments, 2026, 5, today), ['15 paid']);
  assert.deepEqual(calendar(charge, payments, 2026, 6, today), ['15 upcoming']);
});

it('is overdue only on the date that passed, not in the months to come', () => {
  const today = new Date(2026, 4, 18);
  const late = sampleCharge({
    status: 'overdue',
    anchor_value: 10,
    next_predicted_date: '2026-05-10',
  });
  assert.deepEqual(calendar(late, [], 2026, 5, today), ['10 overdue']);
  assert.deepEqual(calendar(late, [], 2026, 6, today), ['10 upcoming']);
  assert.deepEqual(calendar(late, [], 2027, 1, today), ['10 upcoming']);

  const weekly = { ...late, periodicity: 'WEEKLY' as const, anchor_type: 'FIXED_DOW' as const };
  assert.deepEqual(calendar(weekly, [], 2026, 5, today), [
    '10 overdue',
    '17 overdue',
    '24 upcoming',
    '31 upcoming',
  ]);
});

const due = (overrides: Partial<RecurringCharge>, until: string) =>
  dueDates(sampleCharge(overrides), parseLocalDate(until)).map(toIsoDate);

it('keeps the end of the month after February', () => {
  for (const anchor of [
    { anchor_type: 'FIXED_DOM' as const, anchor_value: 31 },
    { anchor_type: 'END_OF_MONTH' as const, anchor_value: 31 },
  ]) {
    assert.deepEqual(due({ ...anchor, next_predicted_date: '2026-01-31' }, '2026-05-31'), [
      '2026-01-31',
      '2026-02-28',
      '2026-03-31',
      '2026-04-30',
      '2026-05-31',
    ]);
  }
  // 31 January and 28 February 2026 are Saturdays, and 31 May is a Sunday
  assert.deepEqual(
    due(
      { anchor_type: 'LAST_BUSINESS_DAY', anchor_value: 0, next_predicted_date: '2026-01-30' },
      '2026-05-31',
    ),
    ['2026-01-30', '2026-02-27', '2026-03-31', '2026-04-30', '2026-05-29'],
  );
});

it('moves a date off the weekend as the server does', () => {
  // 1 March 2026 and 1 November 2026 are Sundays, 1 August 2026 a Saturday
  const first = { anchor_value: 1, periodicity: 'QUARTERLY' as const };
  assert.deepEqual(
    due({ ...first, weekend_mode: 'before', next_predicted_date: '2026-02-27' }, '2026-09-30'),
    ['2026-02-27', '2026-06-01', '2026-09-01'],
  );
  const monthly = { anchor_value: 1, next_predicted_date: '2026-07-01' };
  assert.deepEqual(due({ ...monthly, weekend_mode: 'none' }, '2026-08-31')[1], '2026-08-01');
  assert.deepEqual(due({ ...monthly, weekend_mode: 'before' }, '2026-08-31')[1], '2026-07-31');
  assert.deepEqual(due({ ...monthly, weekend_mode: 'after' }, '2026-08-31')[1], '2026-08-03');
  assert.deepEqual(due({ ...monthly, weekend_mode: 'in_month' }, '2026-08-31')[1], '2026-08-03');
});

it('invalidating recurringCharges marks recurring, dashboard, and transactions stale', async () => {
  const client = createQueryClient();
  const keys = [
    queries.recurringList({ include_ended: true }).queryKey,
    queries.recurringDetail('rc-1').queryKey,
    queries.dashboard().queryKey,
    queries.transactions({}).queryKey,
  ];
  for (const key of keys) client.setQueryData(key as readonly unknown[], {});

  await invalidateAfter(client, 'recurringCharges');

  for (const key of keys) {
    assert.equal(client.getQueryState(key)?.isInvalidated, true);
  }
  client.clear();
});

it('sends only the fields that the user changed', () => {
  const before = recurringEditForm(sampleCharge({ amount: '15.9900', category_id: 'cat-1' }));
  assert.deepEqual(buildRecurringUpdate(before, before), {});
  assert.deepEqual(buildRecurringUpdate(before, { ...before, amount: '15.99' }), {});
  assert.deepEqual(
    buildRecurringUpdate(before, { ...before, display_name: ' Vídeo ', notes: '  ' }),
    { display_name: 'Vídeo' },
  );
  // The server moves the day of the charge with the date
  assert.deepEqual(
    buildRecurringUpdate(before, { ...before, next_predicted_date: '2026-06-20' }),
    { next_predicted_date: '2026-06-20' },
  );
  assert.deepEqual(buildRecurringUpdate(before, { ...before, category_id: '' }), {
    category_id: null,
  });
});

it('sends every field of the form when all of them change', () => {
  const before = recurringEditForm(sampleCharge());
  const form = {
    display_name: 'Otro',
    amount: '20',
    periodicity: 'ANNUAL' as const,
    next_predicted_date: '2027-01-31',
    anchor_type: 'END_OF_MONTH' as const,
    category_id: 'cat-2',
    contract_end_date: '2028-01-01',
    notes: 'Nota',
  };
  assert.deepEqual(buildRecurringUpdate(before, form), form);
});

it('offers to merge only series in use of the same direction', () => {
  const series = [
    sampleCharge(),
    sampleCharge({ id: 'same', status: 'overdue' }),
    sampleCharge({ id: 'income', direction: 'CRDT' }),
    sampleCharge({ id: 'ended', status: 'ended' }),
  ];
  assert.deepEqual(
    mergeCandidates(series[0], series).map((s) => s.id),
    ['same'],
  );
});

it('changing the main currency refreshes the recurring series', async () => {
  const client = createQueryClient();
  const key = queries.recurringList({ include_ended: true }).queryKey;
  client.setQueryData(key as readonly unknown[], {});
  await invalidateAfter(client, 'profile');
  assert.equal(client.getQueryState(key)?.isInvalidated, true);
  client.clear();
});

it('builds pre-filled recurring creation values from a seed transaction', () => {
  assert.equal(suggestNextDate('2026-01-31', 'MONTHLY'), '2026-02-28');
  assert.equal(suggestNextDate('2026-05-10', 'ANNUAL'), '2027-05-10');

  const seed = buildSeedCreateValues({
    id: 'txn-99',
    account_id: 'acc-1',
    date: '2026-05-15',
    amount: '-180.00',
    currency: 'EUR',
    credit_debit_indicator: 'DBIT',
    creditor_name: 'Seguros Hogar SA',
    debtor_name: null,
    description: 'RECIBO SEGUROS HOGAR',
    category_id: 'cat-1',
  });
  assert.equal(seed.display_name, 'Seguros Hogar SA');
  assert.equal(seed.amount, '180.00');
  assert.equal(seed.direction, 'DBIT');
  assert.equal(seed.next_predicted_date, '2026-06-15');
  assert.equal(seed.seed_transaction_id, 'txn-99');
});

it('says where a series goes when its rejection is undone', () => {
  assert.equal(
    reactivatedMessage(sampleCharge({ status: 'suggested' })),
    '«StreamBox» vuelve a «Por revisar»',
  );
  assert.equal(
    reactivatedMessage(sampleCharge({ status: 'active' })),
    '«StreamBox» reactivado',
  );
});
