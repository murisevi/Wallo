/**
 * Spanish formatters, created once per set of options: building an Intl formatter costs
 * far more than using it, and lists need one per row and render.
 */
const LOCALE = 'es-ES';

const numberFormats = new Map<string, Intl.NumberFormat>();
const dateFormats = new Map<string, Intl.DateTimeFormat>();

export function numberFormat(options: Intl.NumberFormatOptions): Intl.NumberFormat {
  const key = JSON.stringify(options);
  let format = numberFormats.get(key);
  if (!format) {
    format = new Intl.NumberFormat(LOCALE, options);
    numberFormats.set(key, format);
  }
  return format;
}

/** An amount of money, with two decimals by default, e.g. "75,00 DKK". */
export function formatCurrency(
  amount: string | number,
  currency: string,
  decimals = 2,
): string {
  return numberFormat({
    style: 'currency',
    currency,
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(Number(amount));
}

/** What is worth in `currency` something held in another one, e.g. "≈ 10,05 €". */
export function convertedLabel(
  held: string,
  converted: string | number | null,
  currency: string,
): string | null {
  if (held === currency || converted === null) return null;
  return `≈ ${formatCurrency(converted, currency)}`;
}

/** The end of an IBAN, enough to recognise it, e.g. "**** 1332". */
export function maskIban(iban: string | null): string {
  if (!iban) return '—';
  const trimmed = iban.trim();
  if (!trimmed) return '—';
  if (trimmed.startsWith('****')) return trimmed;
  return `**** ${trimmed.slice(-4)}`;
}

/** With the currency, because a bank can hold several under the same IBAN. */
export function accountLabel(account: {
  iban: string | null;
  name?: string | null;
  currency: string;
}): string {
  const { iban, name, currency } = account;
  return [iban ? `·· ${iban.slice(-4)}` : name, currency].filter(Boolean).join(' · ');
}

/** How long ago something happened, e.g. "Hace 2 h". */
export function relativeTime(iso: string | null, now = Date.now()): string {
  if (!iso) return 'Nunca';
  const diff = now - new Date(iso).getTime();
  const mins = Math.floor(diff / 60_000);
  if (mins < 60) return mins <= 1 ? 'Hace un momento' : `Hace ${mins} min`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return hours === 1 ? 'Hace 1 hora' : `Hace ${hours} h`;
  const days = Math.floor(hours / 24);
  return days === 1 ? 'Hace 1 día' : `Hace ${days} días`;
}

/** Parse an ISO calendar date (`YYYY-MM-DD`) in local time without UTC day shift. */
export function parseLocalDate(isoDate: string): Date {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoDate);
  if (!match) return new Date(isoDate);
  return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

/** `value.toLocaleDateString('es-ES', options)` with a reused formatter. */
export function formatDate(value: Date, options: Intl.DateTimeFormatOptions): string {
  const key = JSON.stringify(options);
  let format = dateFormats.get(key);
  if (!format) {
    format = new Intl.DateTimeFormat(LOCALE, options);
    dateFormats.set(key, format);
  }
  return format.format(value);
}
