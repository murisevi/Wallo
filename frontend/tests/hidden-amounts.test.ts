import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { formatCurrency } from '@/lib/format';
import {
  areAmountsHidden,
  maskFormattedAmount,
  setAmountsHidden,
  splitAmount,
  subscribeToHiddenAmounts,
} from '@/lib/hidden-amounts';
import { createQueryClient } from '@/lib/query-client';
import { endSession, signOut, startSession } from '@/lib/session';
import {
  deliverStorageEvents,
  installBrowser,
  inTab,
  openTab,
  requests,
  type Tab,
} from './browser';

const plain = (text: string) => text.replace(/\u00a0/g, ' ');

describe('splitAmount', () => {
  it('separates only the numeric digits across currencies, signs and prefixes', () => {
    const eurNeg = plain(formatCurrency(-1234.5, 'EUR'));
    assert.deepEqual(splitAmount(eurNeg), { before: '-', digits: '1234,50', after: ' €' });

    const dkk = plain(formatCurrency(75, 'DKK'));
    assert.deepEqual(splitAmount(dkk), { before: '', digits: '75,00', after: ' DKK' });

    const usd = plain(formatCurrency(10, 'USD'));
    assert.deepEqual(splitAmount(usd), { before: '', digits: '10,00', after: ' US$' });

    const converted = `≈ ${plain(formatCurrency(10.05, 'EUR'))}`;
    assert.deepEqual(splitAmount(converted), { before: '≈ ', digits: '10,05', after: ' €' });

    assert.deepEqual(splitAmount('\u22121.234,56 USD'), {
      before: '\u2212',
      digits: '1.234,56',
      after: ' USD',
    });
    assert.deepEqual(splitAmount('+0,00 €'), { before: '+', digits: '0,00', after: ' €' });
    assert.deepEqual(splitAmount('12,5'), { before: '', digits: '12,5', after: '' });
  });

  it('returns null for placeholders without digits', () => {
    assert.equal(splitAmount('—'), null);
    assert.equal(splitAmount('Faltan datos'), null);
  });

  it('masks formatted amounts while preserving signs, prefixes and currencies', () => {
    assert.equal(maskFormattedAmount('\u22121.234,56 USD'), '\u2212•••• USD');
    assert.equal(maskFormattedAmount('≈ 10,05 €'), '≈ •••• €');
    assert.equal(maskFormattedAmount('—'), '—');
    assert.equal(maskFormattedAmount('Faltan datos'), 'Faltan datos');
  });
});

describe('hidden amounts preference', () => {
  let first: Tab;
  let second: Tab;

  beforeEach(() => {
    first = installBrowser();
    second = openTab();
  });

  it('remembers the preference in localStorage and defaults to visible', () => {
    assert.equal(areAmountsHidden(), false);
    setAmountsHidden(true);
    assert.equal(areAmountsHidden(), true);
    assert.equal(localStorage.getItem('wallo:hide_amounts'), '1');

    setAmountsHidden(false);
    assert.equal(areAmountsHidden(), false);
    assert.equal(localStorage.getItem('wallo:hide_amounts'), null);
  });

  it('syncs across tabs via storage events and persisted pageshow', () => {
    let firstHits = 0;
    let secondHits = 0;
    const stopFirst = inTab(first, () => subscribeToHiddenAmounts(() => { firstHits += 1; }));
    const stopSecond = inTab(second, () => subscribeToHiddenAmounts(() => { secondHits += 1; }));

    inTab(first, () => setAmountsHidden(true));
    assert.equal(firstHits, 1);
    assert.equal(secondHits, 0);

    deliverStorageEvents();
    assert.equal(secondHits, 1);
    assert.equal(inTab(second, () => areAmountsHidden()), true);

    // Unrelated localStorage keys do not trigger listeners.
    inTab(first, () => localStorage.setItem('other:key', 'value'));
    deliverStorageEvents();
    assert.equal(secondHits, 1);

    // Persisted bfcache restore notifies listeners; non-persisted pageshow does not.
    inTab(second, () => {
      second.window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false }));
    });
    assert.equal(secondHits, 1);
    inTab(second, () => {
      second.window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    });
    assert.equal(secondHits, 2);

    stopFirst();
    stopSecond();
    inTab(first, () => setAmountsHidden(false));
    deliverStorageEvents();
    assert.equal(firstHits, 1);
    assert.equal(secondHits, 2);
  });

  it('keeps working in memory when localStorage throws or ignores writes', () => {
    const broken = {
      getItem: () => {
        throw new Error('blocked');
      },
      setItem: () => {
        throw new Error('blocked');
      },
      removeItem: () => {
        throw new Error('blocked');
      },
    };
    Object.defineProperty(globalThis, 'localStorage', {
      value: broken,
      configurable: true,
      writable: true,
    });

    let hits = 0;
    const stop = subscribeToHiddenAmounts(() => { hits += 1; });
    assert.equal(areAmountsHidden(), false);
    setAmountsHidden(true);
    assert.equal(areAmountsHidden(), true);
    assert.equal(hits, 1);
    setAmountsHidden(false);
    assert.equal(areAmountsHidden(), false);
    assert.equal(hits, 2);
    stop();

    // Quota-full or silently ignored writes while getItem still returns null.
    const readonly = {
      getItem: () => null,
      setItem: () => undefined,
      removeItem: () => undefined,
    };
    Object.defineProperty(globalThis, 'localStorage', {
      value: readonly,
      configurable: true,
      writable: true,
    });
    setAmountsHidden(true);
    assert.equal(areAmountsHidden(), true);
    setAmountsHidden(false);
    assert.equal(areAmountsHidden(), false);
  });

  it('survives closing the session', async () => {
    const client = createQueryClient();
    startSession(client, 'token-ana');
    setAmountsHidden(true);

    endSession(client);
    assert.equal(areAmountsHidden(), true);
    assert.equal(localStorage.getItem('wallo:hide_amounts'), '1');

    startSession(client, 'token-ana-2');
    const signingOut = signOut(client);
    requests.at(-1)?.answer(204, null);
    await signingOut;

    assert.equal(areAmountsHidden(), true);
    assert.equal(localStorage.getItem('wallo:hide_amounts'), '1');
    client.clear();
  });
});
