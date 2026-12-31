import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';
import { formatCurrency } from '@/lib/format';
import {
  areAmountsHidden,
  maskAmounts,
  maskFormattedAmount,
  maskIbans,
  maskMerchantName,
  maskSentence,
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

describe('maskAmounts', () => {
  it('hides amounts in Spanish and English formats and leaves percentages, dates and counts', () => {
    const cases: Array<[string, string]> = [
      [
        'A este ritmo proyectarás gastar 1,234.56 € este mes (12/31 días transcurridos).',
        'A este ritmo proyectarás gastar •••• € este mes (12/31 días transcurridos).',
      ],
      [
        'Estás gastando un 14% menos que el mes pasado a estas alturas.',
        'Estás gastando un 14% menos que el mes pasado a estas alturas.',
      ],
      [
        'No hay suficiente dinero disponible para reservar 50.00 €',
        'No hay suficiente dinero disponible para reservar •••• €',
      ],
      [
        'Tu efectivo es negativo: Interactive Brokers te ha prestado 1.250,00 € y cobra intereses por ese saldo.',
        'Tu efectivo es negativo: Interactive Brokers te ha prestado •••• € y cobra intereses por ese saldo.',
      ],
      [
        'Acme Corp pesa un 24,3 % de tu cartera. Si cae un 10 %, tu cartera cae un 2,4 %.',
        'Acme Corp pesa un 24,3 % de tu cartera. Si cae un 10 %, tu cartera cae un 2,4 %.',
      ],
      [
        'En los últimos 12 meses has pagado 41,20 USD en comisiones, tasas e intereses, un 0,6 % del valor medio de tu cartera.',
        'En los últimos 12 meses has pagado •••• USD en comisiones, tasas e intereses, un 0,6 % del valor medio de tu cartera.',
      ],
      [
        'El efectivo lleva al menos 30 días por encima del 10 % de tu cartera. Ahora es un 14 %: 2.300,10 €.',
        'El efectivo lleva al menos 30 días por encima del 10 % de tu cartera. Ahora es un 14 %: •••• €.',
      ],
      [
        'Hay 3 dividendos anunciados para los próximos 30 días, 18,40 € netos en total. El primero es de ABC, el 05/01/2027.',
        'Hay 3 dividendos anunciados para los próximos 30 días, •••• € netos en total. El primero es de ABC, el 05/01/2027.',
      ],
      [
        'En los últimos 12 meses has cobrado 120,00 € brutos, un 12 % más que en los 12 anteriores (107,10 €).',
        'En los últimos 12 meses has cobrado •••• € brutos, un 12 % más que en los 12 anteriores (•••• €).',
      ],
      ['El token caduca el 14/02/2027.', 'El token caduca el 14/02/2027.'],
      ['COMPRA 12,50 EUR TIENDA SOL', 'COMPRA •••• EUR TIENDA SOL'],
      ['TIENDA 24 SOL 2026', 'TIENDA 24 SOL 2026'],
      ['Pago de 1.000€', 'Pago de ••••€'],
    ];

    for (const [input, expected] of cases) {
      assert.equal(maskAmounts(input), expected);
    }
  });
});

describe('maskIbans and maskSentence', () => {
  it('keeps only the last four digits of full IBANs and masks adjacent amounts', () => {
    const cases: Array<[string, string]> = [
      [
        'TRANSFERENCIA A ES00 0000 0000 0000 0000 4821 ANA',
        'TRANSFERENCIA A **** 4821 ANA',
      ],
      ['Overførsel DK0000000000000937', 'Overførsel **** 0937'],
      ['NO0000000000123 leie', '**** 0123 leie'],
      ['ES24 SOLE CAFE BARS', 'ES24 SOLE CAFE BARS'],
      ['COMPRA TARJ 4921*****1234 TIENDA', 'COMPRA TARJ 4921*****1234 TIENDA'],
      ['FACTURA 2026123456 LUZ', 'FACTURA 2026123456 LUZ'],
      [
        'A ES00 0000 0000 0000 0000 4821 12,50 EUR',
        'A **** 4821 •••• EUR',
      ],
      ['DK00 0000 0000 0009 37 leje', '**** 0937 leje'],
      ['PAGO ES0000000000000000004821 12,50 EUR', 'PAGO **** 4821 •••• EUR'],
    ];

    for (const [input, expected] of cases) {
      assert.equal(maskSentence(input), expected);
    }
    assert.equal(maskIbans('ES0000000000000000004821'), '**** 4821');
  });
});

describe('maskMerchantName', () => {
  it('masks euro/ISO amounts and falls back to a generic label when digits remain', () => {
    assert.equal(maskMerchantName('Kiosk Zurbax'), 'Kiosk Zurbax');
    assert.equal(maskMerchantName('Kiosk Zurbax 123.45 €'), 'Kiosk Zurbax •••• €');
    assert.equal(maskMerchantName('Kiosk Zurbax 123.45 EUR'), 'Kiosk Zurbax •••• EUR');
    assert.equal(
      maskMerchantName('Kiosk Zurbax 123.45 Dkk', 'Comercio sin confirmar'),
      'Comercio sin confirmar',
    );
    assert.equal(
      maskMerchantName('Kiosk Zurbax 123.45 Dkk', 'este comercio'),
      'este comercio',
    );
    assert.equal(maskMerchantName('Kiosk Zurbax 123,45'), 'Comercio sin confirmar');
    assert.equal(maskMerchantName('Kiosk Zurbax $49.99'), 'Comercio sin confirmar');
    assert.equal(maskMerchantName('Es0000000000000000004821'), 'Comercio sin confirmar');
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
