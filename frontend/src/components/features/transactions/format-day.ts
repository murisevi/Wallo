import { formatDate, parseLocalDate } from '@/lib/format';

/** E.g. "28 dic 2026". */
export function formatDay(value: string | null): string {
  if (!value) return '—';
  return formatDate(parseLocalDate(value), { day: 'numeric', month: 'short', year: 'numeric' });
}
