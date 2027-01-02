/** The filters of the movements, which live in the address of their page. */
import { formatDate, parseLocalDate } from '@/lib/format';

export type CountsAs = 'expense' | 'income' | 'unassigned_refund';

const COUNTS_AS_SET: ReadonlySet<string> = new Set<CountsAs>([
  'expense',
  'income',
  'unassigned_refund',
]);

export function isCountsAs(value: string | null | undefined): value is CountsAs {
  return typeof value === 'string' && COUNTS_AS_SET.has(value);
}

/** Human-readable label for the `counts_as` filter, shown in desktop and phone views. */
export function countsAsLabel(countsAs: CountsAs): string {
  if (countsAs === 'expense') return 'Solo gastos y devoluciones';
  if (countsAs === 'income') return 'Solo ingresos';
  return 'Devoluciones sin asignar';
}

export interface TransactionFilters {
  page?: number;
  pageSize?: number;
  accountId?: string;
  search?: string;
  dateFrom?: string;
  dateTo?: string;
  categoryId?: string; // UUID, "uncategorized" or "transfers"
  countsAs?: CountsAs;
  /** Only the movements of the same shop as this one. Its name never goes in the address. */
  merchantOf?: string;
}

/** What is waiting for a category in the shop of that movement. */
export function unconfirmedOf(transactionId: string): TransactionFilters {
  return { categoryId: 'uncategorized', merchantOf: transactionId };
}

/** The address of the page and the API give each URL-safe filter the same name.
 *  Free-text `search` is intentionally excluded (T3.2) so private queries never
 *  appear in browser URLs, history, or access logs. */
const PARAMS = [
  ['accountId', 'account_id'],
  ['categoryId', 'category_id'],
  ['dateFrom', 'date_from'],
  ['dateTo', 'date_to'],
  ['merchantOf', 'merchant_of'],
] as const;

/** Only the filters in use, without the page. */
export function filterParams(filters: TransactionFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [field, name] of PARAMS) {
    const value = filters[field];
    if (value) params.set(name, value);
  }
  if (filters.countsAs) params.set('counts_as', filters.countsAs);
  return params;
}

export function readTransactionFilters(
  params: Pick<URLSearchParams, 'get'>,
): TransactionFilters & { page: number } {
  const page = Number(params.get('page'));
  const filters: TransactionFilters & { page: number } = {
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
  for (const [field, name] of PARAMS) {
    const value = params.get(name);
    if (value) filters[field] = value;
  }
  const countsAs = params.get('counts_as');
  if (isCountsAs(countsAs)) filters.countsAs = countsAs;
  return filters;
}

/** A calendar day, without the shift of a time zone. */
function isoDay(date: Date): string {
  const [year, month, day] = [date.getFullYear(), date.getMonth() + 1, date.getDate()];
  return [year, ...[month, day].map((part) => String(part).padStart(2, '0'))].join('-');
}

/** The dates that are asked for most. */
export function quickRanges(
  now = new Date(),
): Array<{ label: string; dateFrom: string; dateTo: string }> {
  const [year, month, day] = [now.getFullYear(), now.getMonth(), now.getDate()];
  const lastDay = (offset: number) => new Date(year, month + offset + 1, 0);
  const range = (label: string, from: Date, to: Date) => ({
    label,
    dateFrom: isoDay(from),
    dateTo: isoDay(to),
  });
  // On the 31st, three months ago may not have had one.
  const dayThen = Math.min(day, lastDay(-3).getDate());
  return [
    range('Este mes', new Date(year, month, 1), lastDay(0)),
    range('Mes pasado', new Date(year, month - 1, 1), lastDay(-1)),
    range('Últimos 3 meses', new Date(year, month - 3, dayThen), now),
  ];
}

/** E.g. "1 dic – 31 dic", "Desde 1 dic 2025". Null without dates. */
export function rangeLabel(
  { dateFrom, dateTo }: Pick<TransactionFilters, 'dateFrom' | 'dateTo'>,
  now = new Date(),
): string | null {
  const name = (date: string) => {
    const day = parseLocalDate(date);
    const label = formatDate(day, { day: 'numeric', month: 'short' });
    return day.getFullYear() === now.getFullYear() ? label : `${label} ${day.getFullYear()}`;
  };
  if (dateFrom && dateTo) return `${name(dateFrom)} – ${name(dateTo)}`;
  if (dateFrom) return `Desde ${name(dateFrom)}`;
  return dateTo ? `Hasta ${name(dateTo)}` : null;
}

/** The address of the page of movements with those filters. */
export function transactionsHref(filters: TransactionFilters): string {
  const params = filterParams(filters);
  if (filters.page && filters.page > 1) params.set('page', String(filters.page));
  const query = params.toString();
  return query ? `/transactions?${query}` : '/transactions';
}
