/** How the movements are shown, whatever the screen. */
import { formatDate, parseLocalDate } from '@/lib/format';
import type { Transaction, TransactionList } from '@/types';

export function movementTitle({ description, creditor_name, debtor_name }: Transaction): string {
  return description ?? creditor_name ?? debtor_name ?? 'Transacción';
}

export interface MovementDay {
  /** ISO 8601 date string */
  date: string;
  movements: Transaction[];
}

/**
 * The movements of each day, in the order of the server. A day may be in two pages, and a
 * movement too, if another one arrived between them: it is shown once.
 */
export function groupByDay(movements: Transaction[]): MovementDay[] {
  const seen = new Set<string>();
  const days = new Map<string, MovementDay>();
  for (const movement of movements) {
    if (seen.has(movement.id)) continue;
    seen.add(movement.id);
    const day = days.get(movement.date);
    if (day) day.movements.push(movement);
    else days.set(movement.date, { date: movement.date, movements: [movement] });
  }
  return [...days.values()];
}

/** E.g. "Hoy", "Ayer", "Lunes, 28 dic" or, in another year, "Lunes, 29 dic 2025". */
export function dayLabel(date: string, now = new Date()): string {
  const day = parseLocalDate(date);
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  // Rounded: the days when the clocks change do not have 24 hours.
  const ago = Math.round((today.getTime() - day.getTime()) / 86_400_000);
  if (ago === 0) return 'Hoy';
  if (ago === 1) return 'Ayer';
  const label = formatDate(day, { weekday: 'long', day: 'numeric', month: 'short' });
  const year = day.getFullYear() === now.getFullYear() ? '' : ` ${day.getFullYear()}`;
  return label.charAt(0).toUpperCase() + label.slice(1) + year;
}

/** In a row, where the day is a detail, e.g. "Hoy" or "28 dic". */
export function shortDayLabel(date: string, now = new Date()): string {
  const label = dayLabel(date, now);
  if (label === 'Hoy' || label === 'Ayer') return label;
  return formatDate(parseLocalDate(date), { day: 'numeric', month: 'short' });
}

/** For the sheet of a movement, e.g. "Ayer, 30 dic" or "Lunes, 28 dic". */
export function fullDayLabel(date: string, now = new Date()): string {
  const label = dayLabel(date, now);
  if (label !== 'Hoy' && label !== 'Ayer') return label;
  return `${label}, ${formatDate(parseLocalDate(date), { day: 'numeric', month: 'short' })}`;
}

/** The part that matters here of the answer to each page. */
export interface MovementPage {
  data: TransactionList | undefined;
  isError: boolean;
  isFetching: boolean;
  dataUpdatedAt: number;
}

export interface JoinedPages {
  movements: Transaction[];
  total: number;
  /** How many pages are there, and how many could be. */
  loaded: number;
  totalPages: number;
  /** Not even the first one has arrived. */
  isPending: boolean;
  /** One of them is still on its way for the first time. */
  isLoadingMore: boolean;
  isFetching: boolean;
  hasFailed: boolean;
  /** Those from before something arrived or left: with them a movement could be missing. */
  outdated: number[];
  /** There are not as many as there should be: something changed between two pages. */
  isUneven: boolean;
}

/**
 * Whether the pages have as many different movements as the server says. If one left and another
 * arrived between two of them, the total is the same, and one is twice and another in none.
 */
function areUneven(pages: TransactionList[], total: number): boolean {
  if (pages.length === 0) return false;
  const ids = new Set(pages.flatMap(({ transactions }) => transactions.map(({ id }) => id)));
  return ids.size !== Math.min(total, pages.length * pages[0].page_size);
}

/** The first pages as one list. It ends at the first one that is missing, without gaps. */
export function joinPages(pages: MovementPage[]): JoinedPages {
  const missing = pages.findIndex(({ data }) => !data);
  const loaded = pages
    .slice(0, missing === -1 ? pages.length : missing)
    .flatMap(({ data, dataUpdatedAt }) => (data ? [{ data, dataUpdatedAt }] : []));
  const isFetching = pages.some((page) => page.isFetching);
  const hasFailed = pages.some(({ isError }) => isError);
  const newest = loaded.reduce<(typeof loaded)[number] | undefined>(
    (last, page) => (last && last.dataUpdatedAt >= page.dataUpdatedAt ? last : page),
    undefined,
  );
  return {
    movements: loaded.flatMap(({ data }) => data.transactions),
    total: newest?.data.total ?? 0,
    isUneven: areUneven(loaded.map(({ data }) => data), newest?.data.total ?? 0),
    loaded: loaded.length,
    totalPages: newest?.data.total_pages ?? 1,
    isPending: loaded.length === 0,
    isLoadingMore: pages.some(({ data, isError }) => !data && !isError),
    isFetching,
    hasFailed,
    outdated: isFetching || hasFailed
      ? []
      : loaded.flatMap(({ data }, index) => (data.total === newest?.data.total ? [] : [index + 1])),
  };
}
