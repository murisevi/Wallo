/**
 * Pure presentation, calendar projection, and formatting helpers for recurring series.
 */
import { parseLocalDate } from '@/lib/format';
import type {
  RecurringAnchorType,
  RecurringCharge,
  RecurringPeriodicity,
  RecurringStatus,
  RecurringUpdatePayload,
} from '@/types/recurring';

export const PERIODICITY_LABELS: Record<RecurringPeriodicity, string> = {
  WEEKLY: 'Semanal',
  BIWEEKLY: 'Quincenal',
  SEMI_MONTHLY: 'Bimensual',
  MONTHLY: 'Mensual',
  BIMONTHLY: 'Bimestral',
  QUARTERLY: 'Trimestral',
  SEMIANNUAL: 'Semestral',
  ANNUAL: 'Anual',
};

export const STATUS_LABELS: Record<RecurringStatus, string> = {
  suggested: 'Por revisar',
  active: 'Activo',
  overdue: 'Atrasado',
  paused: 'Pausado',
  ended: 'Finalizado',
  rejected: 'Descartado',
  suspended: 'Banco desconectado',
};

export const SIGNAL_LABELS: Record<string, string> = {
  direct_debit: 'Adeudo directo',
  standing_order: 'Orden permanente',
  salary_or_grant: 'Nómina / ayuda',
  bank_plan_fee: 'Cuota de plan bancario',
  utility_or_housing: 'Suministro / vivienda',
  category_prior: 'Categoría recurrente',
  p2p: 'Bizum / P2P',
  manual: 'Manual',
};

export const END_REASON_LABELS: Record<string, string> = {
  user_cancelled: 'Baja manual',
  auto_lapsed: 'Sin cobros recientes',
  installment_completed: 'Plazos completados',
  merged: 'Fusionado',
};

export function periodicityLabel(periodicity: string): string {
  return PERIODICITY_LABELS[periodicity as RecurringPeriodicity] ?? periodicity.toLowerCase();
}

export function statusLabel(status: string): string {
  return STATUS_LABELS[status as RecurringStatus] ?? status;
}

export function signalLabel(signal: string): string {
  return SIGNAL_LABELS[signal] ?? signal;
}

export function endReasonLabel(reason: string | null): string | null {
  if (!reason) return null;
  return END_REASON_LABELS[reason] ?? reason;
}

function dayDiff(a: Date, b: Date): number {
  const utcA = Date.UTC(a.getFullYear(), a.getMonth(), a.getDate());
  const utcB = Date.UTC(b.getFullYear(), b.getMonth(), b.getDate());
  return Math.round((utcA - utcB) / 86_400_000);
}

/** Positive number of days past next_predicted_date, or 0 if not overdue. */
export function overdueDays(charge: Pick<RecurringCharge, 'next_predicted_date'>, today = new Date()): number {
  const next = parseLocalDate(charge.next_predicted_date);
  return Math.max(0, dayDiff(today, next));
}

/**
 * Percentage price change if price_changed_at happened within the last 35 days.
 * Returns null if there is no recent price change.
 */
export function recentPriceChangePct(
  charge: Pick<RecurringCharge, 'amount' | 'previous_amount' | 'price_changed_at'>,
  today = new Date(),
): number | null {
  if (!charge.previous_amount || !charge.price_changed_at) return null;
  const changedDate = parseLocalDate(charge.price_changed_at);
  const ageDays = dayDiff(today, changedDate);
  if (ageDays < 0 || ageDays > 35) return null;
  const prev = parseFloat(charge.previous_amount);
  const curr = parseFloat(charge.amount);
  if (!Number.isFinite(prev) || prev <= 0 || !Number.isFinite(curr)) return null;
  const pct = ((curr - prev) / prev) * 100;
  return Math.abs(pct) >= 1 ? Math.round(pct) : null;
}

/** Complementary projected balance after remaining expected expenses & income this month. */
export function projectedMonthEndBalance(
  availableBalance: string | number | null | undefined,
  remainingExpenses: string | number | null | undefined,
  remainingIncome: string | number | null | undefined,
): number | null {
  if (availableBalance == null) return null;
  const avail = Number(availableBalance);
  const exp = Number(remainingExpenses ?? 0);
  const inc = Number(remainingIncome ?? 0);
  if (!Number.isFinite(avail) || !Number.isFinite(exp) || !Number.isFinite(inc)) return null;
  return Math.round((avail + inc - exp) * 100) / 100;
}

/** Format a local Date object to YYYY-MM-DD. */
export function toIsoDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

/** Suggest next expected ISO date after ``dateIso`` for a given periodicity. */
export function suggestNextDate(
  dateIso: string,
  periodicity: RecurringPeriodicity = 'MONTHLY',
): string {
  return toIsoDate(advanceDate(parseLocalDate(dateIso), periodicity));
}

/** Pre-filled defaults for creating a manual recurring series from a transaction. */
export function buildSeedCreateValues(txn: {
  id: string;
  account_id: string;
  date: string;
  amount: string;
  currency: string;
  credit_debit_indicator: 'CRDT' | 'DBIT';
  creditor_name: string | null;
  debtor_name: string | null;
  description: string | null;
  category_id: string | null;
}) {
  const rawName =
    (txn.credit_debit_indicator === 'CRDT' ? txn.debtor_name : txn.creditor_name) ||
    txn.description ||
    'Recurrente';
  const absAmount = Math.abs(parseFloat(txn.amount));
  return {
    display_name: rawName.trim().slice(0, 80),
    amount: Number.isFinite(absAmount) ? absAmount.toFixed(2) : '0.00',
    currency: txn.currency,
    direction: txn.credit_debit_indicator,
    periodicity: 'MONTHLY' as RecurringPeriodicity,
    next_predicted_date: suggestNextDate(txn.date, 'MONTHLY'),
    category_id: txn.category_id,
    account_id: txn.account_id,
    seed_transaction_id: txn.id,
  };
}

/** What the panel lets the user edit, as its inputs hold it. */
export interface RecurringEditForm {
  display_name: string;
  amount: string;
  periodicity: RecurringPeriodicity;
  next_predicted_date: string;
  anchor_type: RecurringAnchorType;
  category_id: string;
  contract_end_date: string;
  notes: string;
}

export function recurringEditForm(charge: RecurringCharge): RecurringEditForm {
  return {
    display_name: charge.display_name,
    amount: charge.amount,
    periodicity: charge.periodicity,
    next_predicted_date: charge.next_predicted_date,
    anchor_type: charge.anchor_type,
    category_id: charge.category_id ?? '',
    contract_end_date: charge.contract_end_date ?? '',
    notes: charge.notes ?? '',
  };
}

/**
 * Only what the user changed: the server stops updating from the bank every field it
 * receives. The day of the charge is not sent because the server takes it from the date.
 */
export function buildRecurringUpdate(
  before: RecurringEditForm,
  form: RecurringEditForm,
): RecurringUpdatePayload {
  const payload: RecurringUpdatePayload = {};
  const name = form.display_name.trim();
  const notes = form.notes.trim();
  if (name !== before.display_name) payload.display_name = name;
  if (Number(form.amount) !== Number(before.amount)) payload.amount = form.amount;
  if (form.periodicity !== before.periodicity) payload.periodicity = form.periodicity;
  if (form.next_predicted_date !== before.next_predicted_date) {
    payload.next_predicted_date = form.next_predicted_date;
  }
  if (form.anchor_type !== before.anchor_type) payload.anchor_type = form.anchor_type;
  if (form.category_id !== before.category_id) payload.category_id = form.category_id || null;
  if (form.contract_end_date !== before.contract_end_date) {
    payload.contract_end_date = form.contract_end_date || null;
  }
  if (notes !== before.notes.trim()) payload.notes = notes || null;
  return payload;
}

/** Series in use that can receive the payments of this one. */
export function mergeCandidates(
  charge: Pick<RecurringCharge, 'id' | 'direction'>,
  series: RecurringCharge[],
): RecurringCharge[] {
  return series.filter(
    (s) =>
      s.id !== charge.id &&
      s.direction === charge.direction &&
      (s.status === 'active' || s.status === 'overdue' || s.status === 'suggested'),
  );
}

export type CalendarEventState = 'paid' | 'paid_changed' | 'upcoming' | 'overdue';

export interface CalendarDayEvent {
  charge: RecurringCharge;
  dateIso: string;
  day: number;
  state: CalendarEventState;
}

function advanceDate(d: Date, periodicity: RecurringPeriodicity): Date {
  if (periodicity === 'WEEKLY') return new Date(d.getFullYear(), d.getMonth(), d.getDate() + 7);
  if (periodicity === 'BIWEEKLY') return new Date(d.getFullYear(), d.getMonth(), d.getDate() + 14);
  if (periodicity === 'SEMI_MONTHLY') return new Date(d.getFullYear(), d.getMonth(), d.getDate() + 15);
  const months =
    periodicity === 'MONTHLY'
      ? 1
      : periodicity === 'BIMONTHLY'
        ? 2
        : periodicity === 'QUARTERLY'
          ? 3
          : periodicity === 'SEMIANNUAL'
            ? 6
            : 12;
  const totalMonths = d.getFullYear() * 12 + d.getMonth() + months;
  const y = Math.floor(totalMonths / 12);
  const m = totalMonths % 12;
  const maxDay = new Date(y, m + 1, 0).getDate();
  return new Date(y, m, Math.min(d.getDate(), maxDay));
}

/**
 * Project active/overdue recurring series onto a given calendar month (0-indexed month).
 * Marks already-paid occurrences in that month (green / yellow if price changed),
 * upcoming dates (blue), and overdue dates (red).
 */
export function projectMonthEvents(
  items: RecurringCharge[],
  year: number,
  month: number,
  today = new Date(),
): Map<number, CalendarDayEvent[]> {
  const byDay = new Map<number, CalendarDayEvent[]>();
  const monthStart = new Date(year, month, 1);
  const monthEnd = new Date(year, month + 1, 0);
  const todayStart = new Date(today.getFullYear(), today.getMonth(), today.getDate());

  const push = (day: number, event: CalendarDayEvent) => {
    const list = byDay.get(day) ?? [];
    if (!list.some((e) => e.charge.id === event.charge.id && e.state === event.state)) {
      list.push(event);
      byDay.set(day, list);
    }
  };

  for (const charge of items) {
    if (charge.status !== 'active' && charge.status !== 'overdue') continue;

    // 1. If last_seen_date falls inside this month (and occurrence_count > 0), show as paid
    if (charge.occurrence_count > 0 && charge.last_seen_date) {
      const last = parseLocalDate(charge.last_seen_date);
      if (last >= monthStart && last <= monthEnd) {
        const changed = Boolean(
          charge.price_changed_at &&
            parseLocalDate(charge.price_changed_at).getFullYear() === year &&
            parseLocalDate(charge.price_changed_at).getMonth() === month,
        );
        push(last.getDate(), {
          charge,
          dateIso: toIsoDate(last),
          day: last.getDate(),
          state: changed ? 'paid_changed' : 'paid',
        });
      }
    }

    // 2. Project next_predicted_date forward into this month
    let cursor = parseLocalDate(charge.next_predicted_date);
    for (let step = 0; step < 60 && cursor <= monthEnd; step++) {
      if (cursor >= monthStart && cursor <= monthEnd) {
        const isOverdue = charge.status === 'overdue' || cursor < todayStart;
        push(cursor.getDate(), {
          charge,
          dateIso: toIsoDate(cursor),
          day: cursor.getDate(),
          state: isOverdue ? 'overdue' : 'upcoming',
        });
      }
      const next = advanceDate(cursor, charge.periodicity);
      if (next <= cursor) break;
      cursor = next;
    }
  }

  return byDay;
}
