/**
 * Client-only privacy mode to hide monetary amounts, share quantities and full IBANs.
 *
 * The preference lives in localStorage (kept across reloads and sign-outs, shared
 * between tabs) and degrades to per-window memory if storage is blocked or full.
 */

const STORAGE_KEY = 'wallo:hide_amounts';
const CHANGE_EVENT = 'wallo:hide_amounts_change';

export const HIDDEN_DIGITS = '••••';

const fallbackByWindow = new WeakMap<EventTarget, boolean>();
let fallbackNoWindow = false;

function currentWindow(): EventTarget | null {
  return typeof window === 'undefined' ? null : window;
}

function readFallback(): boolean {
  const win = currentWindow();
  return win ? (fallbackByWindow.get(win) ?? false) : fallbackNoWindow;
}

function writeFallback(hidden: boolean): void {
  const win = currentWindow();
  if (win) fallbackByWindow.set(win, hidden);
  else fallbackNoWindow = hidden;
}

function clearFallback(): void {
  const win = currentWindow();
  if (win) fallbackByWindow.delete(win);
  else fallbackNoWindow = false;
}

/** Whether amounts should be hidden in this browser right now. */
export function areAmountsHidden(): boolean {
  const win = currentWindow();
  if (win && fallbackByWindow.has(win)) return fallbackByWindow.get(win)!;
  try {
    return localStorage.getItem(STORAGE_KEY) === '1';
  } catch {
    return readFallback();
  }
}

/** Persist the preference and notify this tab (and the others via storage events). */
export function setAmountsHidden(hidden: boolean): void {
  let persisted = false;
  try {
    const expected = hidden ? '1' : null;
    if (hidden) localStorage.setItem(STORAGE_KEY, '1');
    else localStorage.removeItem(STORAGE_KEY);
    persisted = localStorage.getItem(STORAGE_KEY) === expected;
  } catch {
    persisted = false;
  }
  if (persisted) clearFallback();
  else writeFallback(hidden);
  currentWindow()?.dispatchEvent(new Event(CHANGE_EVENT));
}

/** Follow changes from this tab, other tabs and pages restored from bfcache. */
export function subscribeToHiddenAmounts(listener: () => void): () => void {
  const win = currentWindow();
  if (!win) return () => undefined;

  const onChange = () => listener();
  const onStorage = (event: Event) => {
    const { key } = event as StorageEvent;
    if (key === null || key === STORAGE_KEY) {
      clearFallback();
      listener();
    }
  };
  const onPageShow = (event: Event) => {
    if ((event as PageTransitionEvent).persisted) listener();
  };

  win.addEventListener(CHANGE_EVENT, onChange);
  win.addEventListener('storage', onStorage);
  win.addEventListener('pageshow', onPageShow);

  return () => {
    win.removeEventListener(CHANGE_EVENT, onChange);
    win.removeEventListener('storage', onStorage);
    win.removeEventListener('pageshow', onPageShow);
  };
}

/** The digits of an amount already formatted, apart from what is around them. */
export function splitAmount(
  text: string,
): { before: string; digits: string; after: string } | null {
  const match = /\d[\d.,]*/.exec(text);
  if (!match) return null;
  const end = match.index + match[0].length;
  return {
    before: text.slice(0, match.index),
    digits: match[0],
    after: text.slice(end),
  };
}

/** Cover the digits of a formatted amount with bullets, keeping sign and currency. */
export function maskFormattedAmount(text: string): string {
  const parts = splitAmount(text);
  return parts ? `${parts.before}${HIDDEN_DIGITS}${parts.after}` : text;
}

// A number followed by € or, with two decimals, by the code of a currency.
const MONEY =
  /\d[\d.,]*(?=[ \u00a0\u202f]?€)|\d[\d.,]*[.,]\d{2}(?=[ \u00a0\u202f][A-Z]{3}\b)/g;

/** Cover the amounts of a sentence and leave the rest: percentages, dates, counts. */
export function maskAmounts(text: string): string {
  return text.replace(MONEY, HIDDEN_DIGITS);
}

// Written together, or in groups of four digits. It must not swallow what comes next.
const IBAN =
  /\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}\b|(?: \d{4}){2,7}(?: \d{1,3}(?![\d.,]))?)/g;

/** Leave only the end of the IBANs that a bank writes inside its texts. */
export function maskIbans(text: string): string {
  return text.replace(IBAN, (iban) => `**** ${iban.replaceAll(' ', '').slice(-4)}`);
}

/** Cover both IBANs and amounts inside a sentence or bank description. */
export function maskSentence(text: string): string {
  return maskAmounts(maskIbans(text));
}

/**
 * Any name that a person or a bank wrote: of a shop, a recurring charge, a goal, an account
 * or the user. Covers recognised amounts and IBANs; if any digit remains (for instance, a
 * title-cased currency code such as "123.45 Dkk" or a bare figure), returns a generic label
 * instead.
 */
export function maskName(name: string, fallback = 'Nombre oculto'): string {
  const masked = maskSentence(name);
  return /\d/.test(masked) ? fallback : masked;
}
