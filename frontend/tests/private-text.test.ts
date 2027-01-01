import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { HIDDEN_PROBLEM, IBAN_FORMATS, maskName, maskProblem, maskText } from '@/lib/private-text';

function check(cases: Array<[string, string]>) {
  for (const [input, expected] of cases) assert.equal(maskText(input), expected);
}

/** Of nobody, with any letters that its country admits and with good check digits. */
function invent(country: string, format: string, seed: number): string {
  const admitted: Record<string, string> = { n: '0123456789', a: 'TESPRUBA', c: 'TEST1ABCDEFGH2' };
  let account = '';
  for (const [, size, kind] of format.matchAll(/(\d+)([nac])/g)) {
    for (let index = 0; index < Number(size); index += 1) {
      account += admitted[kind][(index * (seed + 1) + seed) % admitted[kind].length];
    }
  }
  const digits = Array.from(`${account}${country}00`, (char) => parseInt(char, 36)).join('');
  return `${country}${String(BigInt(98) - (BigInt(digits) % BigInt(97))).padStart(2, '0')}${account}`;
}

describe('maskText', () => {
  it('hides the amounts of a sentence and leaves percentages, dates and counts', () => {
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
    check(cases);
  });

  it('hides an amount however it is written', () => {
    check([
      ['Cobro 125 DKK', 'Cobro •••• DKK'],
      ['Cobro 125 Dkk', 'Cobro •••• Dkk'],
      ['€49,90', '€••••'],
      ['US$ 10', 'US$ ••••'],
      ['EUR: 125', 'EUR: ••••'],
      ['Viaje 85 €', 'Viaje •••• €'],
      ['50 euros', '•••• euros'],
      ['kr. 100', 'kr. ••••'],
      ['125,- kr', '••••,- kr'],
      ["1'234.50 CHF y 1 234,56 kr", '•••• CHF y •••• kr'],
      ['2k €', '••••k €'],
      ['12€50', '••••'],
      ['Kiosk 123,45', 'Kiosk ••••'],
      ['€49,90 DKK 100', '€•••• DKK ••••'],
    ]);
  });

  it('knows the digits, signs and spaces of any writing', () => {
    check([
      ['Gimnasio １２３,４５ €', 'Gimnasio •••• €'],
      ['Gimnasio ١٢٣٫٤٥ €', 'Gimnasio •••• €'],
      ['Gimnasio ۱۲۳ ﷼', 'Gimnasio •••• ﷼'],
      ['१२५ EUR', '•••• EUR'],
      ['𝟏𝟐𝟓 €', '•••• €'],
      ['②⑤ €', '•••• €'],
      ['＄１２３', '＄••••'],
      ['1\u200b25\u202fDKK', '•••• DKK'.replace(' ', '\u202f')],
      ['ＤＫ００００００００００００００００', '**** 0000'],
    ]);
  });

  it('leaves the end of an IBAN or of an account', () => {
    const cases: Array<[string, string]> = [
      ['TRANSFERENCIA A ES00 0000 0000 0000 0000 4821 ANA', 'TRANSFERENCIA A **** 4821 ANA'],
      ['Overførsel DK0000000000000937', 'Overførsel **** 0937'],
      ['NO0000000000123 leie', '**** 0123 leie'],
      ['ES24 SOLE CAFE BARS', 'ES24 SOLE CAFE BARS'],
      ['COMPRA TARJ 4921*****1234 TIENDA', 'COMPRA TARJ 4921*****1234 TIENDA'],
      ['FACTURA 2026123456 LUZ', 'FACTURA 2026123456 LUZ'],
      ['A ES00 0000 0000 0000 0000 4821 12,50 EUR', 'A **** 4821 •••• EUR'],
      ['IBANES0000000000000000004821', 'IBAN**** 4821'],
      // As a title, in lower case, with other groups, cut short, or of a country with letters.
      ['Dk0000000000000000', '**** 0000'],
      ['dk00-0000-0000-0009-37 100 DKK', '**** 0937 •••• DKK'],
      ['Ref es00.0000.0000.0000.0000.4567', 'Ref **** 4567'],
      ['ES00 0000 0000', '**** 0000'],
      ['GB00 TEST 0000 0000 0000 00', '**** 0000'],
      // Accounts without letters, and a card.
      ['0000 0000 00 0000000000', '**** 0000'],
      ['Til konto 1234 1234567', 'Til konto **** 4567'],
      ['4921 0000 0000 1234', '**** 1234'],
      ['Cta. nº 12345678', 'Cta. nº ••••'],
      // The end could be of the amount, so it is not left.
      ['1234 1234 1234 100 EUR', '•••• EUR'],
      ['DK00 0000 0000 0009 37 leje', '**** 0937 leje'],
      ['PAGO ES0000000000000000004821 12,50 EUR', 'PAGO **** 4821 •••• EUR'],
    ];
    check(cases);
  });

  it('hides an amount with any spaces before, after and inside', () => {
    const numbers = [['125'], ['1', '234', ',', '56'], ['1', '.', '234', ',', '56'], ['12', '345', '678'], ['1', '25']];
    const spaces = [' ', '    ', '\t', '\n', ' \r\n ', '\u00a0\u2009\u202f', '\u3000', '\u2800', '\u0085', ' \u200b '];
    for (const number of numbers) {
      for (const inside of spaces) {
        for (const beside of ['', ...spaces]) {
          for (const currency of ['€', 'EUR', 'dkk', 'kr', 'US$']) {
            const amount = number.join(inside);
            assert.equal(maskText(`Pago ${amount}${beside}${currency} Ana`), `Pago ••••${beside}${currency} Ana`);
            assert.equal(maskText(`Pago ${currency}${beside}${amount} Ana`), `Pago ${currency}${beside}•••• Ana`);
          }
        }
      }
    }
    check([
      ['Pago 125    EUR', 'Pago ••••    EUR'],
      ['Ingreso DKK     450', 'Ingreso DKK     ••••'],
      ['EUR  ( -  125 )', 'EUR  ( -  •••• )'],
      ['125  ,-  kr', '••••  ,-  kr'],
      ['2   mill.   €', '••••   mill.   €'],
      ['125 US $', '•••• US $'],
      ['Kiosk 49 , 90', 'Kiosk ••••'],
      ['50 do\u0301lares', '•••• do\u0301lares'],
      ['12€50 30 EUR', '••••€•••• EUR'],
      // What is next to it is still read.
      ['18:30  50 EUR', '18:30  •••• EUR'],
      ['31/12  50 EUR', '31/12  •••• EUR'],
      ['12/01/2027, 50 EUR', '12/01/2027, •••• EUR'],
      ['Navidad 2026  50 EUR', 'Navidad 2026  •••• EUR'],
      ['€49,90  24 horas', '€••••  24 horas'],
    ]);
  });

  it('leaves at most the end of an IBAN of any country', () => {
    for (const [country, format] of Object.entries(IBAN_FORMATS)) {
      for (let seed = 0; seed < 6; seed += 1) {
        const iban = invent(country, format, seed);
        const groups = iban.match(/.{1,4}/g)!;
        const covered = `**** ${iban.slice(-4)}`;
        const written: Array<[string, string]> = [
          [iban, covered],
          [`Ref ${iban} ANA`, `Ref ${covered} ANA`],
          [`Ref${iban}ANA`, `Ref${covered}ANA`],
          [`12${iban}34`, `12${covered}34`],
          [`IBAN: ${groups.join(' ')} 125 EUR`, `IBAN: ${covered} •••• EUR`],
          [`IBAN${groups.join(' \t\n ')}`, `IBAN${covered}`],
          [groups.join(' - '), covered],
          [`A ${Array.from(iban).join(' ')}`, `A ${covered}`],
        ];
        for (const [text, expected] of written) {
          assert.equal(maskText(text), expected);
          assert.equal(maskText(text.toLowerCase()), expected.toLowerCase());
        }
      }
    }
    // Invented or mistyped: its check digits are not good.
    check([['Ref MT00TEST12345ABCDEFGHIJKLMNOPQ1', 'Ref **** OPQ1']]);
  });

  it('leaves a number that is not an amount', () => {
    const texts = [
      '7-Eleven', 'Circle K 4021', 'Navidad 2026', 'XK 0092 PAGO', '31.12.2026 TIENDA', '2026-12-31 18:30',
      'Bizum de +34 612 345 678', 'Un 12,50 % de tu cartera', 'hace 3 días', 'Día', 'CaixaBank',
      'Tienda 24 31.12.2026', 'Día 12/01/2027', 'Tienda  24   Madrid', 'Mesas 24, 25 y 26', 'Tienda 24, - centro',
      'Compra de 24 botellas de agua',
    ];
    check(texts.map((text) => [text, text]));
  });

  it('is quick with a long text', () => {
    const pieces = [
      '1', '1 ', '12.', 'ES00 ', 'a1', '12,50 EUR ', '1-', 'cuenta 1 ', '123 ', '1 234,', '1 , ', ' ', '€ ', 'EUR-', '12/1 ',
    ];
    const started = performance.now();
    for (const piece of pieces) maskText(`€${piece.repeat(600)}x`);
    assert.ok(performance.now() - started < 2000);
  });
});

describe('maskName', () => {
  it('reads nothing of a name where a digit of any kind remains', () => {
    assert.equal(maskName('Kiosk Zurbax'), 'Kiosk Zurbax');
    assert.equal(maskName('Kiosk Zurbax 123.45 €'), 'Kiosk Zurbax •••• €');
    assert.equal(maskName('Kiosk Zurbax 125 Dkk'), 'Kiosk Zurbax •••• Dkk');
    assert.equal(maskName('Gimnasio １２３,４５ €'), 'Gimnasio •••• €');
    for (const name of ['Kiosk 123', 'Kiosk １２３', 'Kiosk ١٢٣', 'Es0000000000000000004821', '7-Eleven']) {
      assert.equal(maskName(name), 'Nombre oculto');
    }
    assert.equal(maskName('Kiosk 123', 'este comercio'), 'este comercio');
  });
});

describe('maskProblem', () => {
  it('leaves what Wallo says and takes the place of anything else with numbers', () => {
    for (const own of [
      'No se pudo conectar con el servidor.',
      'La contraseña debe tener al menos 15 caracteres.',
      'La contraseña supera el máximo de 72 bytes en UTF-8.',
    ]) {
      assert.equal(maskProblem(own), own);
    }
    assert.equal(
      maskProblem('No hay suficiente dinero disponible para reservar 50.00 €'),
      'No hay suficiente dinero disponible para reservar •••• €',
    );
    for (const other of ['Ejemplo 79,00 € DK0000000000000000', 'Saldo １２５', 'Le quedan 125 a Ana']) {
      assert.equal(maskProblem(other), HIDDEN_PROBLEM);
    }
  });
});
