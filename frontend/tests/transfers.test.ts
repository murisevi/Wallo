import assert from 'node:assert/strict';
import { it } from 'node:test';
import { invalidateAfter } from '@/lib/invalidation';
import { queries } from '@/lib/queries';
import { createQueryClient } from '@/lib/query-client';
import { transactionsHref } from '@/lib/transaction-filters';
import {
  activeTransfer,
  hasSameAmount,
  otherHalf,
  transferReason,
  transferRoute,
  TRANSFERS_FILTER,
} from '@/lib/transfers';
import type { Transaction, Transfer, TransferHalf } from '@/types';

function half(id: string, bank: string, amount: string, currency = 'EUR'): TransferHalf {
  return {
    transaction_id: id,
    bank_name: bank,
    currency,
    amount,
    date: '2027-01-02',
    description: null,
  };
}

const sent = half('sent', 'Santander', '-50.00');
const received = half('received', 'Revolut', '50.00');

function transfer(values: Partial<Transfer> = {}): Transfer {
  return {
    id: 't',
    status: 'active',
    reason: 'own_name',
    outflow: sent,
    inflow: received,
    product: null,
    ...values,
  };
}

const movement = (id: string, linked: Transfer | null) =>
  ({ id, amount: '-50.00', currency: 'EUR', transfer: linked }) as Transaction;

it('a rejected transfer is shown as any other movement', () => {
  assert.equal(activeTransfer(movement('sent', transfer()))?.id, 't');
  assert.equal(activeTransfer(movement('sent', transfer({ status: 'rejected' }))), null);
  assert.equal(activeTransfer(movement('sent', null)), null);
});

it('finds the other half from both sides', () => {
  assert.equal(otherHalf(movement('sent', null), transfer()), received);
  assert.equal(otherHalf(movement('received', null), transfer()), sent);
  assert.equal(otherHalf(movement('sent', null), transfer({ inflow: null })), null);
  assert.equal(otherHalf(movement('received', null), transfer({ outflow: null })), null);
});

it('says from where to where the money goes', () => {
  assert.equal(transferRoute(transfer()), 'Santander → Revolut');
  assert.equal(transferRoute(transfer({ inflow: null })), 'Santander → otra cuenta');
  assert.equal(transferRoute(transfer({ outflow: null })), 'otra cuenta → Revolut');
  const saved = transfer({ inflow: null, product: 'savings_account' });
  assert.equal(transferRoute(saved), 'Santander → Cuenta remunerada');
  const inKroner = half('dkk', 'Revolut', '-370.00', 'DKK');
  assert.equal(transferRoute(transfer({ outflow: inKroner })), 'Revolut DKK → Revolut EUR');
});

it('explains why, also with a reason that it does not know yet', () => {
  assert.match(transferReason(transfer()), /tu nombre/);
  assert.match(transferReason(transfer({ reason: 'card' })), /tarjeta/);
  assert.match(transferReason(transfer({ reason: 'manual' })), /tú/);
  assert.match(transferReason(transfer({ reason: 'new' })), /Wallo/);
});

it('the same figure in another currency is another amount', () => {
  const chosen = movement('sent', null);
  assert.equal(hasSameAmount(chosen, received), true);
  assert.equal(hasSameAmount(chosen, half('x', 'Danske', '50.00', 'DKK')), false);
  assert.equal(hasSameAmount(chosen, half('x', 'Danske', '49.00')), false);
});

it('the link of the reports opens the list of transfers', () => {
  assert.equal(
    transactionsHref({ categoryId: TRANSFERS_FILTER, dateFrom: '2027-01-01' }),
    '/transactions?category_id=transfers&date_from=2027-01-01',
  );
});

it('a change of a transfer makes the lists and the figures out of date', async () => {
  const client = createQueryClient();
  const keys = [
    queries.transactions({}).queryKey,
    queries.transferCandidates('a').queryKey,
    queries.dashboard().queryKey,
    queries.budgets(1, 2027).queryKey,
    queries.reportsOverview('month', '2027-01-01').queryKey,
    queries.goals().queryKey,
  ];
  for (const key of keys) client.setQueryData(key as readonly unknown[], {});

  await invalidateAfter(client, 'transfers');

  for (const key of keys) assert.equal(client.getQueryState(key)?.isInvalidated, true);
  client.clear();
});
