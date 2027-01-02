'use client';

import { useState } from 'react';
import {
  AlertCircle,
  ArrowDownLeft,
  ArrowUpRight,
  ChevronRight,
  RotateCcw,
  Search,
  TrendingUp,
} from 'lucide-react';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { formatDate, parseLocalDate } from '@/lib/format';
import {
  endReasonLabel,
  overdueDays,
  periodicityLabel,
  recentPriceChangePct,
  statusLabel,
} from '@/lib/recurring';
import type { RecurringCharge, RecurringDirection } from '@/types/recurring';

interface RecurringListProps {
  items: RecurringCharge[];
  mainCurrency: string;
  mode: 'active' | 'archive';
  onSelect: (charge: RecurringCharge) => void;
  onResume?: (charge: RecurringCharge) => void;
  isResuming?: boolean;
}

const categoryOf = (item: RecurringCharge) =>
  item.category_display_name ?? item.category_name;

export function RecurringList({
  items,
  mainCurrency,
  mode,
  onSelect,
  onResume,
  isResuming = false,
}: RecurringListProps) {
  const { name, sentence } = useAmountText();
  const [direction, setDirection] = useState<'ALL' | RecurringDirection>('ALL');
  const [query, setQuery] = useState('');

  const trimmed = query.trim().toLowerCase();
  const filtered = items.filter((item) => {
    if (direction !== 'ALL' && item.direction !== direction) return false;
    if (
      trimmed &&
      !item.display_name.toLowerCase().includes(trimmed) &&
      !(categoryOf(item) ?? '').toLowerCase().includes(trimmed)
    ) {
      return false;
    }
    return true;
  });

  return (
    <div className="space-y-4">
      {/* Filter bar */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="inline-flex rounded-xl bg-[#f3f4f3] p-1 self-start">
          {(
            [
              ['ALL', 'Todos'],
              ['DBIT', 'Pagos'],
              ['CRDT', 'Cobros'],
            ] as const
          ).map(([val, label]) => (
            <button
              key={val}
              type="button"
              onClick={() => setDirection(val)}
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition-all ${
                direction === val
                  ? 'bg-white text-[#303333] shadow-sm'
                  : 'text-[#5d605f] hover:text-[#303333]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="relative w-full sm:w-64">
          <Search
            size={14}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
          />
          <input
            type="text"
            aria-label="Buscar por nombre o categoría"
            placeholder="Buscar por nombre o categoría…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="w-full rounded-xl bg-white py-2 pl-9 pr-3 text-sm text-[#303333] shadow-card outline-none placeholder:text-[#5d605f]/60 focus:ring-2 focus:ring-[#0060ad]/20"
          />
        </div>
      </div>

      {/* Items */}
      {filtered.length === 0 ? (
        <div className="rounded-2xl bg-white px-6 py-12 text-center shadow-card-md">
          <p className="text-sm text-[#5d605f]">
            {items.length === 0
              ? mode === 'active'
                ? 'Todavía no tienes pagos ni cobros recurrentes activos.'
                : 'No hay series pausadas, finalizadas ni descartadas.'
              : 'No hay resultados con los filtros actuales.'}
          </p>
        </div>
      ) : (
        <div className="overflow-hidden rounded-2xl bg-white shadow-card-md divide-y divide-[#f3f4f3]">
          {filtered.map((item) => {
            const isCredit = item.direction === 'CRDT';
            const overdue = item.status === 'overdue' ? overdueDays(item) : 0;
            const pricePct = recentPriceChangePct(item);
            const hasConverted =
              item.currency !== mainCurrency && item.converted_amount !== null;
            const reasonText = endReasonLabel(item.end_reason);

            return (
              <div
                key={item.id}
                className="flex flex-col gap-3 p-4 transition-colors hover:bg-[#faf9f8] sm:flex-row sm:items-center sm:justify-between"
              >
                <button
                  type="button"
                  onClick={() => onSelect(item)}
                  className="flex min-w-0 flex-1 items-start gap-3 text-left"
                >
                  <div
                    className={`mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${
                      isCredit
                        ? 'bg-[#e8f5ee] text-[#1a6b3c]'
                        : 'bg-[#f3f4f3] text-[#5d605f]'
                    }`}
                  >
                    {isCredit ? <ArrowDownLeft size={18} /> : <ArrowUpRight size={18} />}
                  </div>

                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="truncate text-sm font-bold text-[#303333]">
                        {name(item.display_name)}
                      </span>
                      <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-[10px] font-semibold text-[#5d605f]">
                        {periodicityLabel(item.periodicity)}
                      </span>
                      {item.source === 'manual' && (
                        <span className="rounded-full bg-[#e8f0f8] px-2 py-0.5 text-[10px] font-semibold text-[#0060ad]">
                          Manual
                        </span>
                      )}
                      {item.status === 'overdue' && (
                        <span className="inline-flex items-center gap-1 rounded-full bg-red-50 px-2 py-0.5 text-[10px] font-bold text-red-600">
                          <AlertCircle size={10} />
                          Atrasado {overdue > 0 ? `${overdue} d` : ''}
                        </span>
                      )}
                      {mode === 'archive' && (
                        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
                          {statusLabel(item.status)}
                          {reasonText ? ` · ${reasonText}` : ''}
                        </span>
                      )}
                      {pricePct !== null && (
                        <span
                          className={`inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-bold ${
                            pricePct > 0
                              ? 'bg-amber-100 text-amber-800'
                              : 'bg-emerald-100 text-emerald-700'
                          }`}
                        >
                          <TrendingUp size={10} />
                          {pricePct > 0 ? '+' : ''}
                          {pricePct}%
                        </span>
                      )}
                      {item.is_installment &&
                        item.installment_total != null &&
                        item.installment_paid != null && (
                          <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-bold text-[#0060ad]">
                            Plazo {item.installment_paid}/{item.installment_total}
                          </span>
                        )}
                    </div>

                    <p className="mt-1 text-xs text-[#5d605f]">
                      {mode === 'active' ? (
                        <>
                          Próximo:{' '}
                          <strong className="font-semibold text-[#303333]">
                            {formatDate(parseLocalDate(item.next_predicted_date), {
                              day: 'numeric',
                              month: 'short',
                              year: 'numeric',
                            })}
                          </strong>
                        </>
                      ) : (
                        <>
                          Último movimiento:{' '}
                          {formatDate(parseLocalDate(item.last_seen_date), {
                            day: 'numeric',
                            month: 'short',
                            year: 'numeric',
                          })}
                        </>
                      )}
                      {categoryOf(item) && ` · ${sentence(categoryOf(item) ?? '')}`}
                      {item.occurrence_count > 0 &&
                        ` · ${item.occurrence_count} ${
                          item.occurrence_count === 1 ? 'movimiento' : 'movimientos'
                        }`}
                    </p>
                  </div>
                </button>

                {/* Right amount + actions */}
                <div className="flex items-center justify-between gap-3 sm:justify-end">
                  <div className="text-right tabular-nums">
                    <p
                      className={`text-sm font-extrabold ${
                        isCredit ? 'text-[#1a6b3c]' : 'text-[#303333]'
                      }`}
                    >
                      {isCredit ? '+' : ''}
                      <Amount value={item.amount} currency={item.currency} />
                    </p>
                    {hasConverted ? (
                      <ConvertedAmount
                        held={item.currency}
                        converted={item.converted_amount}
                        currency={mainCurrency}
                        as="p"
                        className="text-[11px] text-[#5d605f]"
                      />
                    ) : (
                      item.monthly_equivalent &&
                      item.periodicity !== 'MONTHLY' && (
                        <p className="text-[11px] text-[#5d605f]">
                          <Amount value={item.monthly_equivalent} currency={mainCurrency} />/mes
                        </p>
                      )
                    )}
                  </div>

                  {mode === 'archive' &&
                  onResume &&
                  item.status !== 'suspended' ? (
                    <button
                      type="button"
                      disabled={isResuming}
                      onClick={() => onResume(item)}
                      className="inline-flex items-center gap-1 rounded-xl bg-[#e8f0f8] px-3 py-1.5 text-xs font-bold text-[#0060ad] transition-colors hover:bg-[#d9e6f3] disabled:opacity-50"
                    >
                      <RotateCcw size={12} />
                      {item.status === 'rejected' ? 'Deshacer' : 'Reactivar'}
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => onSelect(item)}
                      aria-label={`Ver detalles de ${name(item.display_name)}`}
                      className="flex h-8 w-8 items-center justify-center rounded-lg text-[#9ca3af] hover:bg-[#f3f4f3] hover:text-[#303333]"
                    >
                      <ChevronRight size={16} />
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
