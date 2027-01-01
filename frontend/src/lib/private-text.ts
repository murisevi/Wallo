/**
 * What is covered of a text that a person, a bank or a server wrote, with the eye closed.
 * Every free text goes through `maskText`. Names and errors, which allow less, add a last word.
 */
import { HIDDEN_DIGITS } from '@/lib/hidden-amounts';

const HIDDEN_NAME = 'Nombre oculto';
export const HIDDEN_PROBLEM = 'No se pudo completar la operación. Inténtalo de nuevo.';

// ─── Reading ─────────────────────────────────────────────────────────────────

/**
 * The text as it is searched: any digit as 0-9, any currency sign as €, one kind of space and
 * of dash, and without invisible characters. `from` and `to` say where each one was.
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
  if (/\p{Cf}/u.test(char)) return '';
  if (/\s/.test(char)) return ' ';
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
const CURRENCY = `(?:[A-Z]{0,3}€|(?:${CODES}|${WORDS})(?!\\p{L}))`;
const CURRENCY_BEFORE = `(?:€|(?<!\\p{L})(?:${CODES}|${WORDS})[.:]{0,2})`;
const SCALE = '(?: ?(?:k|m|mm|mil|mill|mio|mrd|mill[oó]n|millones)\\.?)?';
/** Not in the middle of another number. */
const START = "(?<!\\d)(?<!\\d[.,'])";
const NUMBER = `${START}(?:\\d{1,3}(?:[ .,']\\d{3})+(?!\\d)(?:[.,]\\d+)?|\\d+(?:[.,']\\d+)*)`;
const TWO_DECIMALS = `${START}(?:\\d{1,3}(?:[ .,']\\d{3})+|\\d+)[.,]\\d{2}(?!\\d)`;
const ENDING = "(?:[.,]-{1,2})?";

const DATES = new RegExp(
  `(?<![\\d.,-])(?:\\d{4}([-/.])(?:0?[1-9]|1[0-2])\\1(?:[12]\\d|3[01]|0?[1-9])|(?:[12]\\d|3[01]|0?[1-9])([-/.])(?:0?[1-9]|1[0-2])\\2(?:19|20)?\\d{2})(?![\\d]|[.,-]\\d| {0,3}${CURRENCY})`,
  'giu',
);
const PHONES = /(?<![\d+])\+\d{1,3}[ -]?\d(?:[ -]?\d){6,10}(?![ -]?\d)/g;

/** With two decimals the currency that follows is its own, and not of the next number. */
const WHOLE_AMOUNTS = new RegExp(
  `(?<!${CURRENCY_BEFORE} {0,3}[-+(]?)${TWO_DECIMALS} {0,3}${CURRENCY}`,
  'giu',
);
const AMOUNTS = [
  // "125 DKK", "1.234 €", "125,- kr", "2k €", "12€50"
  new RegExp(`${NUMBER}${ENDING}${SCALE} {0,3}${CURRENCY}(?:\\d{2}(?!\\d))?`, 'giu'),
  // "€49,90", "EUR: 125", "kr. -100"
  new RegExp(`${CURRENCY_BEFORE} {0,3}[-+(]? ?${NUMBER}`, 'giu'),
  // "49,90", "1.234.567", "125,-": nobody writes the number of a shop like this.
  new RegExp(`${TWO_DECIMALS}(?![.,]\\d)(?! ?%)`, 'gu'),
  new RegExp(`${START}\\d{1,3}(?:[.,']\\d{3})+(?:[.,]\\d{1,2})?(?!\\d|[.,]\\d)(?! ?%)`, 'gu'),
  new RegExp(`${START}\\d+(?:[.,]\\d+)*[.,]-{1,2}(?![\\d-])`, 'gu'),
];

const IBAN_LENGTHS: Record<string, number> = {
  AD: 24, AE: 23, AL: 28, AT: 20, AZ: 28, BA: 20, BE: 16, BG: 22, BH: 22, BR: 29, BY: 28, CH: 21, CR: 22,
  CY: 28, CZ: 24, DE: 22, DK: 18, DO: 28, EE: 20, EG: 29, ES: 24, FI: 18, FO: 18, FR: 27, GB: 22, GE: 22,
  GI: 23, GL: 18, GR: 27, GT: 28, HR: 21, HU: 28, IE: 22, IL: 23, IQ: 23, IS: 26, IT: 27, JO: 30, KW: 30,
  KZ: 20, LB: 28, LC: 32, LI: 21, LT: 20, LU: 20, LV: 21, LY: 25, MC: 27, MD: 24, ME: 22, MK: 19, MR: 27,
  MT: 31, MU: 30, NL: 18, NO: 15, PK: 24, PL: 28, PS: 29, PT: 25, QA: 29, RO: 24, RS: 22, SA: 24, SC: 31,
  SE: 24, SI: 19, SK: 24, SM: 27, ST: 25, SV: 28, TL: 23, TN: 24, TR: 26, UA: 29, VA: 22, VG: 24, XK: 20,
};
/** An IBAN cut short or of an unknown country: what remains of it is still of an account. */
const LOOSE_IBANS = [
  /(?<![A-Z0-9])[A-Z]{2}\d{2}[A-Z0-9]{11,30}(?![A-Z0-9])/gi,
  /(?<![A-Z0-9])[A-Z]{2}\d{2}(?:[ .-]\d{4}){2,7}(?:[ .-]\d{1,3}(?![\d.,]))?/gi,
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

/** Written together or in any groups, with the length that its country gives it. */
function findIbans(text: string): Span[] {
  const spans: Span[] = [];
  for (const { index, 0: head } of text.matchAll(/[A-Z]{2}\d{2}/gi)) {
    const length = IBAN_LENGTHS[head.slice(0, 2).toUpperCase()];
    if (!length || (spans.at(-1)?.end ?? 0) > index) continue;
    const [found] = new RegExp(`^(?:[A-Z0-9][ .-]{0,2}){${length - 1}}[A-Z0-9](?!\\d)`, 'i').exec(
      text.slice(index),
    ) ?? [''];
    // "ES24 SOLE CAFE BARS" is a shop.
    if (countOf(found, /\d/g) >= length / 2) {
      spans.push({ start: index, end: index + found.length, tail: lastFour(found) });
    }
  }
  return spans;
}

const lastFour = (account: string) => account.replace(/[^A-Z0-9]/gi, '').slice(-4);

function findPrivate(reading: string): Span[] {
  let text = reading;
  const ibans = findIbans(text);
  const spans = [...ibans];
  for (const span of ibans) text = withoutSpan(text, span);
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
