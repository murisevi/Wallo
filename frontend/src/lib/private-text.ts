/**
 * What is covered of a text that a person, a bank or a server wrote, with the eye closed.
 * Every free text goes through `maskText`. Names and errors, which allow less, add a last word.
 */
import { HIDDEN_DIGITS } from '@/lib/hidden-amounts';

const HIDDEN_NAME = 'Nombre oculto';
export const HIDDEN_PROBLEM = 'No se pudo completar la operación. Inténtalo de nuevo.';

// ─── Reading ─────────────────────────────────────────────────────────────────

/**
 * The text as it is searched: any digit as 0-9, any currency sign as €, one kind of dash, one
 * space for any run of them, and without accents apart or invisible characters. `from` and
 * `to` say where each one was.
 */
interface Reading {
  text: string;
  from: number[];
  to: number[];
}

const isDecimalDigit = (code: number) => /\p{Nd}/u.test(String.fromCodePoint(code));

/** Unicode keeps the ten digits of a writing together and in order. */
function digitValue(char: string): string {
  const code = char.codePointAt(0)!;
  let before = 0;
  while (isDecimalDigit(code - before - 1)) before += 1;
  return String(before % 10);
}

function plain(char: string): string {
  if (/\p{Sc}/u.test(char)) return '€';
  if (char >= ' ' && char <= '~') return char;
  if (/\p{Nd}/u.test(char)) return digitValue(char);
  if (/[\s\p{Cc}\u115f\u1160\u2800\u3164\uffa0]/u.test(char)) return ' '; // All of them look empty
  if (/[\p{Cf}\p{M}]/u.test(char)) return '';
  if (/[\p{Pd}\u2212]/u.test(char)) return '-';
  if (char === '\u066b' || char === '\u066c') return ','; // Of Arabic numbers
  if (/['\u2018\u2019\u00b4]/.test(char)) return "'";
  const same = char.normalize('NFKC');
  return same === char ? char : Array.from(same, plain).join('');
}

function read(original: string): Reading {
  const reading: Reading = { text: '', from: [], to: [] };
  let index = 0;
  for (const char of original) {
    const end = index + char.length;
    for (const unit of plain(char).split('')) {
      if (unit === ' ' && reading.text.endsWith(' ')) {
        reading.to[reading.to.length - 1] = end;
        continue;
      }
      reading.text += unit;
      reading.from.push(index);
      reading.to.push(end);
    }
    index = end;
  }
  return reading;
}

// ─── What is private ─────────────────────────────────────────────────────────

/** Of a reading. `tail` is what may still be read, to tell one account from another. */
interface Span {
  start: number;
  end: number;
  tail?: string;
}

const CODES =
  'AED|AFN|ALL|AMD|ANG|AOA|ARS|AUD|AWG|AZN|BAM|BBD|BDT|BGN|BHD|BIF|BMD|BND|BOB|BRL|BSD|BTN|BWP|BYN|BZD|CAD|CDF|CHF|CLF|CLP|CNH|CNY|COP|CRC|CUP|CVE|CZK|DJF|DKK|DOP|DZD|EGP|ERN|ETB|EUR|FJD|FKP|GBP|GEL|GHS|GIP|GMD|GNF|GTQ|GYD|HKD|HNL|HRK|HTG|HUF|IDR|ILS|INR|IQD|IRR|ISK|JMD|JOD|JPY|KES|KGS|KHR|KMF|KPW|KRW|KWD|KYD|KZT|LAK|LBP|LKR|LRD|LSL|LYD|MAD|MDL|MGA|MKD|MMK|MNT|MOP|MRU|MUR|MVR|MWK|MXN|MYR|MZN|NAD|NGN|NIO|NOK|NPR|NZD|OMR|PAB|PEN|PGK|PHP|PKR|PLN|PYG|QAR|RON|RSD|RUB|RWF|SAR|SBD|SCR|SDG|SEK|SGD|SHP|SLE|SOS|SRD|SSP|STN|SYP|SZL|THB|TJS|TMT|TND|TOP|TRY|TTD|TWD|TZS|UAH|UGX|USD|UYU|UZS|VES|VND|VUV|WST|XAF|XCD|XOF|XPF|YER|ZAR|ZMW|ZWG';
const WORDS =
  'euros?|kr|dkr|kron(?:er?|or)|coronas?|d[oó]lar(?:es)?|dollars?|libras?|pounds?|francos?|pesos?|yen(?:es)?|c[eé]ntimos?|cents?|cts?|øre|zł|zl|kč|ft|lei|ptas?|pesetas?';
const CURRENCY = `(?:(?:[A-Z]{0,3}|US )€|(?:${CODES}|${WORDS})(?!\\p{L}))`;
const CURRENCY_BEFORE = `(?:€|(?<!\\p{L})(?:${CODES}|${WORDS}))[ .:(+-]*`;
const SCALE = '(?: ?(?:k|m|mm|mil|mill|mio|mrd|mill[oó]n|millones)\\.?)?';
/** Not in the middle of another number. */
const START = "(?<!\\d)(?<!\\d[.,'])";
/** Without a currency, "24, 25" are two numbers, but nobody writes "24 , 25" for them. */
const SEPARATOR = "(?:[.,']| [.,'] ?)";
const DECIMAL = '(?:[.,]| [.,] ?)';
const TWO_DECIMALS = `${START}(?:\\d{1,3}(?:(?: |${SEPARATOR})\\d{3})+|\\d+)${DECIMAL}\\d{2}(?!\\d)`;

/**
 * Next to a currency, a number may be broken anywhere: "1 25 , 50 €". A space does not join
 * what is before it when that has its decimals, or is as long as a year or the number of a
 * shop, or ends a date or a time, unless thousands follow. There must be only one way to read
 * each space: with two, the time doubles with every group.
 */
const GAP = '(?<!\\d{4}|[.,]\\d{2}) (?!(?<=\\d[/:-]\\d{1,3} )(?!\\d{3}(?!\\d)))';
const JOINT = `(?: ?[.,'] ?|${GAP})`;
/** Only from its beginning, so that a long row of numbers is read once. */
const BROKEN = `(?<!\\d)(?<!\\d${JOINT})\\d+(?:${JOINT}\\d+)*`;
const ENDING = '(?: ?[.,] ?-+)?';

const DATES = new RegExp(
  `(?<![\\d.,-])(?:\\d{4}([-/.])(?:0?[1-9]|1[0-2])\\1(?:[12]\\d|3[01]|0?[1-9])|(?:[12]\\d|3[01]|0?[1-9])([-/.])(?:0?[1-9]|1[0-2])\\2(?:19|20)?\\d{2})(?![\\d]|[.,-]\\d| ?${CURRENCY})`,
  'giu',
);
const PHONES = /(?<![\d+])\+\d{1,3}[ -]?\d(?:[ -]?\d){6,10}(?![ -]?\d)/g;

/** With two decimals the currency that follows is its own, and not of the next number. */
const WHOLE_AMOUNTS = new RegExp(
  `(?<!${CURRENCY_BEFORE})${BROKEN}(?<=\\d ?[.,] ?\\d{2}) ?${CURRENCY}`,
  'giu',
);
const AMOUNTS = [
  // "125 DKK", "1.234 €", "125,- kr", "2k €", "12€50"
  new RegExp(`${BROKEN}${ENDING}${SCALE} ?${CURRENCY}(?:\\d{2}(?!\\d| ?[.,']? ?\\d))?`, 'giu'),
  // "€49,90", "EUR: 125", "kr. -100"
  new RegExp(`${CURRENCY_BEFORE}${BROKEN}`, 'giu'),
  // "49,90", "1.234.567", "125,-": nobody writes the number of a shop like this.
  new RegExp(`${TWO_DECIMALS}(?![.,]\\d)(?! ?%)`, 'gu'),
  new RegExp(`${START}\\d{1,3}(?:${SEPARATOR}\\d{3})+(?:${DECIMAL}\\d{1,2})?(?!\\d|[.,]\\d)(?! ?%)`, 'gu'),
  new RegExp(`${START}\\d+(?:[.,]\\d+)* ?[.,]-+(?![\\d-])`, 'gu'),
];

/** What follows the country and the two check digits: n is a digit, a is a letter, c is both. */
export const IBAN_FORMATS: Record<string, string> = {
  AD: '8n12c', AE: '19n', AL: '8n16c', AT: '16n', AZ: '4a20c', BA: '16n', BE: '12n', BG: '4a6n8c',
  BH: '4a14c', BI: '23n', BR: '23n1a1c', BY: '4c4n16c', CH: '5n12c', CR: '18n', CY: '8n16c', CZ: '20n',
  DE: '18n', DJ: '23n', DK: '14n', DO: '4c20n', EE: '16n', EG: '25n', ES: '20n', FI: '14n',
  FK: '2a12n', FO: '14n', FR: '10n11c2n', GB: '4a14n', GE: '2a16n', GI: '4a15c', GL: '14n',
  GR: '7n16c', GT: '24c', HN: '4a20n', HR: '17n', HU: '24n', IE: '4a14n', IL: '19n', IQ: '4a15n',
  IS: '22n', IT: '1a10n12c', JO: '4a4n18c', KW: '4a22c', KZ: '3n13c', LB: '4n20c', LC: '4a24c',
  LI: '5n12c', LT: '16n', LU: '3n13c', LV: '4a13c', LY: '21n', MC: '10n11c2n', MD: '20c', ME: '18n',
  MK: '3n10c2n', MN: '16n', MR: '23n', MT: '4a5n18c', MU: '4a19n3a', NI: '4a20n', NL: '4a10n',
  NO: '11n', OM: '3n16c', PK: '4a16c', PL: '24n', PS: '4a21c', PT: '21n', QA: '4a21c', RO: '4a16c',
  RS: '18n', RU: '14n15c', SA: '2n18c', SC: '4a20n3a', SD: '14n', SE: '20n', SI: '15n', SK: '20n',
  SM: '1a10n12c', SO: '19n', ST: '21n', SV: '4a20n', TL: '19n', TN: '20n', TR: '6n16c', UA: '6n19c',
  VA: '18n', VG: '4a16n', XK: '16n', YE: '4a4n18c',
};
const KINDS: Record<string, string> = { n: '\\d', a: '[A-Z]', c: '[A-Z0-9]' };

/** Of a country: its whole length, how it is written, and how many digits it always has. */
function readFormat(format: string) {
  const parts = Array.from(format.matchAll(/(\d+)([nac])/g), ([, size, kind]) => ({ size: Number(size), kind }));
  const sizeOf = (some: typeof parts) => some.reduce((total, { size }) => total + size, 0);
  return {
    length: 4 + sizeOf(parts),
    shape: new RegExp(`^.{4}${parts.map(({ size, kind }) => `${KINDS[kind]}{${size}}`).join('')}$`, 'i'),
    digits: sizeOf(parts.filter(({ kind }) => kind === 'n')),
  };
}

const COUNTRIES = new Map(
  Object.entries(IBAN_FORMATS).map(([country, format]) => [country, readFormat(format)]),
);
/** An IBAN cut short or of an unknown country: what remains of it is still of an account. */
const LOOSE_IBANS = [
  /(?<![A-Z0-9])[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?![A-Z0-9])/gi,
  /(?<![A-Z0-9])[A-Z]{2}\d{2}(?:[ .-]+\d{4}){2,7}(?:[ .-]+\d{1,3}(?![\d.,]))?/gi,
];
/** Without letters: of Spain, of Denmark, a card... An invoice or a phone are shorter. */
const ACCOUNTS = [
  { pattern: /(?<!\d)\d{2,}(?:[ .\-/]\d{2,})*(?!\d|[.,]\d)/g, digits: 11 },
  { pattern: /(?<!\d)\d{4}[ .-]\d{7,10}(?!\d|[.,]\d)/g, digits: 11 },
  {
    pattern:
      /(?<!\p{L})(?:cuenta|cta|ccc|c\/c|iban|konto(?:nr|nummer)?|kto|account|acct|acc|a\/c)(?:[ .:#-]|no|n|num|nr)*\d(?:[ .\-/]?\d)+(?![\d]|[.,]\d)/giu,
    digits: 6,
  },
];

const countOf = (text: string, pattern: RegExp) => text.match(pattern)?.length ?? 0;

/** From its first digit to the last one: signs and currencies are still read. */
function digitsOf(match: RegExpMatchArray): Span {
  const [text] = match;
  return {
    start: match.index! + text.search(/\d/),
    end: match.index! + text.length - /\D*$/.exec(text)![0].length,
  };
}

const withoutSpan = (text: string, { start, end }: Span) =>
  text.slice(0, start) + '\0'.repeat(end - start) + text.slice(end);

/** The check digits of an IBAN: its letters are numbers from 10, and the remainder is 1. */
function isChecked(iban: string): boolean {
  let rest = 0;
  for (const char of iban.slice(4) + iban.slice(0, 4)) {
    const value = parseInt(char, 36);
    rest = (rest * (value > 9 ? 100 : 10) + value) % 97;
  }
  return rest === 1;
}

/** The valid ones, with any letters, and with any spaces and signs between their characters. */
function findValidIbans(text: string): Span[] {
  const spans: Span[] = [];
  const places: number[] = [];
  let joined = '';
  for (let index = 0; index < text.length; index += 1) {
    const isPart = /[A-Z0-9]/i.test(text[index]);
    if (!isPart && !/\p{L}/u.test(text[index])) continue;
    joined += isPart ? text[index] : '\0';
    places.push(index);
  }
  let after = 0;
  for (const { index, 0: head } of joined.matchAll(/[A-Z]{2}\d{2}/gi)) {
    const country = COUNTRIES.get(head.slice(0, 2).toUpperCase());
    if (!country || index < after) continue;
    const iban = joined.slice(index, index + country.length);
    if (!country.shape.test(iban) || !isChecked(iban)) continue;
    after = index + country.length;
    spans.push({ start: places[index], end: places[after - 1] + 1, tail: iban.slice(-4) });
  }
  return spans;
}

/** The ones that only look like it: mistyped, or invented. */
function findLikelyIbans(text: string): Span[] {
  const spans: Span[] = [];
  for (const { index, 0: head } of text.matchAll(/[A-Z]{2}\d{2}/gi)) {
    const country = COUNTRIES.get(head.slice(0, 2).toUpperCase());
    if (!country || (spans.at(-1)?.end ?? 0) > index) continue;
    const [found] = new RegExp(`^(?:[A-Z0-9][ .-]*){${country.length - 1}}[A-Z0-9](?!\\d)`, 'i').exec(
      text.slice(index),
    ) ?? [''];
    const hasShape = country.digits >= 4 && country.shape.test(found.replace(/[ .-]/g, ''));
    // "ES24 SOLE CAFE BARS" is a shop.
    if (hasShape || countOf(found, /\d/g) >= country.length / 2) {
      spans.push({ start: index, end: index + found.length, tail: lastFour(found) });
    }
  }
  return spans;
}

const lastFour = (account: string) => account.replace(/[^A-Z0-9]/gi, '').slice(-4);

function findPrivate(reading: string): Span[] {
  let text = reading;
  const spans: Span[] = [];
  for (const find of [findValidIbans, findLikelyIbans]) {
    const ibans = find(text);
    spans.push(...ibans);
    for (const span of ibans) text = withoutSpan(text, span);
  }
  for (const match of text.matchAll(DATES)) {
    text = withoutSpan(text, { start: match.index, end: match.index + match[0].length });
  }
  for (const match of text.matchAll(WHOLE_AMOUNTS)) {
    spans.push(digitsOf(match));
    text = withoutSpan(text, { start: match.index, end: match.index + match[0].length });
  }
  for (const pattern of AMOUNTS) spans.push(...Array.from(text.matchAll(pattern), digitsOf));

  for (const pattern of LOOSE_IBANS) {
    for (const match of text.matchAll(pattern)) {
      const [iban] = match;
      if (countOf(iban, /\d/g) < 10 || countOf(iban, /\d/g) < countOf(iban, /[A-Z]/gi)) continue;
      spans.push({ start: match.index, end: match.index + iban.length, tail: lastFour(iban) });
    }
  }
  for (const match of text.matchAll(PHONES)) {
    text = withoutSpan(text, { start: match.index, end: match.index + match[0].length });
  }
  for (const { pattern, digits } of ACCOUNTS) {
    for (const match of text.matchAll(pattern)) {
      const count = countOf(match[0], /\d/g);
      if (count < digits) continue;
      spans.push({ ...digitsOf(match), tail: count >= 10 ? lastFour(match[0]) : undefined });
    }
  }
  return merge(spans);
}

/** What is two things at once has no end that can be shown: it could be of the amount. */
function merge(spans: Span[]): Span[] {
  const merged: Span[] = [];
  for (const span of spans.sort((a, b) => a.start - b.start || b.end - a.end)) {
    const last = merged.at(-1);
    if (!last || span.start >= last.end) merged.push({ ...span });
    else if (span.start !== last.start || span.end !== last.end || span.tail !== last.tail) {
      const isInside = span.tail !== undefined && last.tail !== undefined && span.end <= last.end;
      if (!isInside) last.tail = undefined;
      last.end = Math.max(last.end, span.end);
    }
  }
  return merged;
}

// ─── What is shown ───────────────────────────────────────────────────────────

/**
 * Any free text: covers only its amounts, IBANs and accounts, in any kind of digits. Of an
 * account, its last four characters are left. A loose number, like that of a shop, stays.
 */
export function maskText(text: string): string {
  if (!/\p{N}/u.test(text)) return text;
  const reading = read(text);
  let shown = '';
  let index = 0;
  for (const { start, end, tail } of findPrivate(reading.text)) {
    const from = reading.from[start];
    if (from < index) continue;
    shown += text.slice(index, from) + (tail === undefined ? HIDDEN_DIGITS : `**** ${tail}`);
    index = reading.to[end - 1];
  }
  return shown + text.slice(index);
}

/**
 * The name of a shop, a recurring charge, a goal, an account or the user: the same, but if
 * any digit remains, it may be an amount without its currency and nothing is read.
 */
export function maskName(name: string, fallback = HIDDEN_NAME): string {
  const masked = maskText(name);
  return /\p{N}/u.test(masked) ? fallback : masked;
}

/** What Wallo says with numbers in it, as in the server. */
const OWN_PROBLEMS = [
  /^La contraseña debe tener al menos \d{1,3} caracteres\.$/,
  /^La contraseña supera el máximo de \d{1,3} bytes en UTF-8\.$/,
  /^No hay suficiente dinero disponible para reservar -?[\d.,]+ (?:€|[A-Z]{3})$/,
];

/** Why something failed. With numbers that Wallo did not write, nothing of it is read. */
export function maskProblem(text: string): string {
  if (!/\p{N}/u.test(text)) return text;
  return OWN_PROBLEMS.some((own) => own.test(text)) ? maskText(text) : HIDDEN_PROBLEM;
}
