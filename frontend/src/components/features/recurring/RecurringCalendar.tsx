'use client';

import { useMemo, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useRecurringPayments } from '@/hooks/useRecurringCharges';
import { formatDate } from '@/lib/format';
import {
  periodicityLabel,
  projectMonthEvents,
  type CalendarDayEvent,
  type CalendarEventState,
} from '@/lib/recurring';
import type { RecurringCharge } from '@/types/recurring';

interface RecurringCalendarProps {
  items: RecurringCharge[];
  mainCurrency: string;
  onSelect: (charge: RecurringCharge) => void;
}

const WEEKDAYS = ['L', 'M', 'X', 'J', 'V', 'S', 'D'];

const DOT_STYLES: Record<CalendarEventState, string> = {
  paid: 'bg-emerald-500',
  paid_changed: 'bg-amber-400',
  upcoming: 'bg-[#0060ad]',
  overdue: 'bg-red-500',
};

const STATE_LABELS: Record<CalendarEventState, string> = {
  paid: 'Pagado / cobrado',
  paid_changed: 'Pagado con cambio de importe',
  upcoming: 'Próximo previsto',
  overdue: 'Atrasado',
};

export function RecurringCalendar({
  items,
  mainCurrency,
  onSelect,
}: RecurringCalendarProps) {
  const { name } = useAmountText();
  const now = new Date();
  const [cursor, setCursor] = useState({ year: now.getFullYear(), month: now.getMonth() });
  const [selectedDay, setSelectedDay] = useState<number>(now.getDate());

  const {
    data: payments,
    isLoading,
    isError,
  } = useRecurringPayments(cursor.year, cursor.month + 1);

  const eventsByDay = useMemo(
    () => projectMonthEvents(items, payments ?? [], cursor.year, cursor.month),
    [items, payments, cursor.year, cursor.month],
  );

  const firstDayOfMonth = new Date(cursor.year, cursor.month, 1);
  // Monday-first grid offset (0..6)
  const startOffset = (firstDayOfMonth.getDay() + 6) % 7;
  const daysInMonth = new Date(cursor.year, cursor.month + 1, 0).getDate();

  const monthTitle = formatDate(firstDayOfMonth, { month: 'long', year: 'numeric' });
  const isCurrentMonth =
    cursor.year === now.getFullYear() && cursor.month === now.getMonth();

  const selectedEvents: CalendarDayEvent[] = eventsByDay.get(selectedDay) ?? [];

  function shiftMonth(delta: number) {
    const next = new Date(cursor.year, cursor.month + delta, 1);
    setCursor({ year: next.getFullYear(), month: next.getMonth() });
    setSelectedDay(1);
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
      {/* Month calendar grid */}
      <div className="rounded-2xl bg-white p-5 shadow-card-md lg:col-span-2">
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-base font-bold capitalize text-[#303333]">{monthTitle}</h3>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => shiftMonth(-1)}
              aria-label="Mes anterior"
              className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#f3f4f3] text-[#5d605f] hover:bg-[#edeeed] hover:text-[#303333]"
            >
              <ChevronLeft size={16} />
            </button>
            <button
              type="button"
              onClick={() => {
                setCursor({ year: now.getFullYear(), month: now.getMonth() });
                setSelectedDay(now.getDate());
              }}
              className="rounded-lg bg-[#f3f4f3] px-3 py-1.5 text-xs font-semibold text-[#5d605f] hover:bg-[#edeeed] hover:text-[#303333]"
            >
              Hoy
            </button>
            <button
              type="button"
              onClick={() => shiftMonth(1)}
              aria-label="Mes siguiente"
              className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#f3f4f3] text-[#5d605f] hover:bg-[#edeeed] hover:text-[#303333]"
            >
              <ChevronRight size={16} />
            </button>
          </div>
        </div>

        {/* Weekday header */}
        <div className="grid grid-cols-7 gap-1 text-center text-[11px] font-bold uppercase text-[#9ca3af]">
          {WEEKDAYS.map((day) => (
            <div key={day} className="py-1.5">
              {day}
            </div>
          ))}
        </div>

        {/* Day cells */}
        <div className="mt-1 grid grid-cols-7 gap-1">
          {Array.from({ length: startOffset }, (_, i) => (
            <div key={`pad-${i}`} className="h-14 rounded-xl bg-transparent" />
          ))}

          {Array.from({ length: daysInMonth }, (_, idx) => {
            const day = idx + 1;
            const dayEvents = eventsByDay.get(day) ?? [];
            const isSelected = selectedDay === day;
            const isToday = isCurrentMonth && day === now.getDate();

            return (
              <button
                key={day}
                type="button"
                onClick={() => setSelectedDay(day)}
                className={`flex h-14 flex-col items-center justify-between rounded-xl p-1.5 text-xs transition-all ${
                  isSelected
                    ? 'bg-[#0060ad]/10 font-bold text-[#0060ad] ring-1 ring-[#0060ad]'
                    : isToday
                      ? 'bg-[#e8f5ee] font-bold text-[#1a6b3c]'
                      : 'hover:bg-[#f3f4f3] text-[#303333]'
                }`}
              >
                <span className="tabular-nums">{day}</span>
                {dayEvents.length > 0 && (
                  <div className="flex flex-wrap items-center justify-center gap-1">
                    {dayEvents.slice(0, 4).map((ev, i) => (
                      <span
                        key={`${ev.charge.id}-${i}`}
                        className={`h-1.5 w-1.5 rounded-full ${DOT_STYLES[ev.state]}`}
                        title={`${name(ev.charge.display_name)} (${STATE_LABELS[ev.state]})`}
                      />
                    ))}
                    {dayEvents.length > 4 && (
                      <span className="text-[9px] font-bold text-[#5d605f]">+</span>
                    )}
                  </div>
                )}
              </button>
            );
          })}
        </div>

        {isError && (
          <p role="alert" className="mt-3 text-xs text-red-600">
            No se pudieron cargar los movimientos de este mes. Solo se ven las previsiones.
          </p>
        )}

        {/* Legend */}
        <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1.5 border-t border-[#f3f4f3] pt-3 text-[11px] text-[#5d605f]">
          {(['paid', 'paid_changed', 'upcoming', 'overdue'] as CalendarEventState[]).map(
            (st) => (
              <span key={st} className="inline-flex items-center gap-1.5">
                <span className={`h-2 w-2 rounded-full ${DOT_STYLES[st]}`} />
                {STATE_LABELS[st]}
              </span>
            ),
          )}
        </div>
      </div>

      {/* Selected day detail panel */}
      <div className="rounded-2xl bg-white p-5 shadow-card-md">
        <p className="text-xs font-bold uppercase tracking-wider text-[#9ca3af]">
          {formatDate(new Date(cursor.year, cursor.month, selectedDay), {
            weekday: 'long',
            day: 'numeric',
            month: 'long',
          })}
        </p>

        {selectedEvents.length === 0 ? (
          <p className="py-10 text-center text-sm text-[#5d605f]">
            {isLoading ? 'Cargando movimientos…' : 'Sin pagos ni cobros este día.'}
          </p>
        ) : (
          <div className="mt-4 space-y-2.5">
            {selectedEvents.map((ev, idx) => {
              const isCredit = ev.charge.direction === 'CRDT';
              // What was really paid, or what the series usually costs
              const { amount, currency, converted_amount } = ev.payment ?? ev.charge;
              return (
                <button
                  key={`${ev.charge.id}-${idx}`}
                  type="button"
                  onClick={() => onSelect(ev.charge)}
                  className="w-full rounded-xl border border-[#f0f1f0] p-3 text-left transition-colors hover:border-[#0060ad]/30 hover:bg-[#fafbfc]"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span
                          className={`h-2 w-2 shrink-0 rounded-full ${DOT_STYLES[ev.state]}`}
                        />
                        <span className="truncate text-sm font-semibold text-[#303333]">
                          {name(ev.charge.display_name)}
                        </span>
                      </div>
                      <p className="mt-1 text-xs text-[#5d605f]">
                        {STATE_LABELS[ev.state]} · {periodicityLabel(ev.charge.periodicity)}
                      </p>
                    </div>
                    <div className="shrink-0 text-right tabular-nums">
                      <p
                        className={`text-sm font-bold ${
                          isCredit ? 'text-[#1a6b3c]' : 'text-[#303333]'
                        }`}
                      >
                        {isCredit ? '+' : ''}
                        <Amount value={amount} currency={currency} />
                      </p>
                      <ConvertedAmount
                        held={currency}
                        converted={converted_amount}
                        currency={mainCurrency}
                        as="p"
                        className="text-[11px] text-[#5d605f]"
                      />
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
