'use client';

import { ArrowDownLeft, ArrowUpRight, CheckCircle2, Eye, XCircle } from 'lucide-react';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { formatDate, parseLocalDate } from '@/lib/format';
import { periodicityLabel, signalLabel } from '@/lib/recurring';
import type { RecurringCharge } from '@/types/recurring';

interface RecurringReviewQueueProps {
  items: RecurringCharge[];
  mainCurrency: string;
  onConfirm: (charge: RecurringCharge) => void;
  onReject: (charge: RecurringCharge) => void;
  onInspect: (charge: RecurringCharge) => void;
  isBusy?: boolean;
}

export function RecurringReviewQueue({
  items,
  mainCurrency,
  onConfirm,
  onReject,
  onInspect,
  isBusy = false,
}: RecurringReviewQueueProps) {
  const { name } = useAmountText();
  if (items.length === 0) {
    return (
      <div className="rounded-2xl bg-white px-6 py-12 text-center shadow-card-md">
        <p className="text-sm font-medium text-[#303333]">
          No hay sugerencias pendientes por revisar.
        </p>
        <p className="mt-1 text-xs text-[#5d605f]">
          Cuando detectemos un posible pago o cobro recurrente nuevo aparecerá aquí.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {items.map((item) => {
        const isCredit = item.direction === 'CRDT';
        const hasRange =
          item.amount_min &&
          item.amount_max &&
          item.amount_min !== item.amount_max;

        return (
          <div
            key={item.id}
            className="rounded-2xl border border-amber-200/70 bg-white p-5 shadow-card-md"
          >
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div className="flex min-w-0 items-start gap-3">
                <div
                  className={`mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${
                    isCredit
                      ? 'bg-[#e8f5ee] text-[#1a6b3c]'
                      : 'bg-amber-50 text-amber-700'
                  }`}
                >
                  {isCredit ? <ArrowDownLeft size={18} /> : <ArrowUpRight size={18} />}
                </div>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-base font-bold text-[#303333]">
                      {name(item.display_name)}
                    </h3>
                    <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-bold text-amber-800">
                      {periodicityLabel(item.periodicity)}
                    </span>
                    <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-[11px] font-medium text-[#5d605f]">
                      Confianza {Math.round(item.confidence * 100)}%
                    </span>
                  </div>

                  <p className="mt-1.5 text-xs text-[#5d605f]">
                    Detectados{' '}
                    <strong className="font-semibold text-[#303333]">
                      {item.occurrence_count} movimientos
                    </strong>
                    {item.first_seen_date && (
                      <>
                        {' '}
                        entre{' '}
                        {formatDate(parseLocalDate(item.first_seen_date), {
                          day: 'numeric',
                          month: 'short',
                        })}{' '}
                        y{' '}
                        {formatDate(parseLocalDate(item.last_seen_date), {
                          day: 'numeric',
                          month: 'short',
                        })}
                      </>
                    )}
                    {' · '}Próximo previsto:{' '}
                    <strong className="font-semibold text-[#303333]">
                      {formatDate(parseLocalDate(item.next_predicted_date), {
                        day: 'numeric',
                        month: 'short',
                        year: 'numeric',
                      })}
                    </strong>
                  </p>

                  {hasRange && (
                    <p className="mt-1 text-xs tabular-nums text-[#5d605f]">
                      Rango observado:{' '}
                      <Amount value={item.amount_min} currency={item.currency} /> –{' '}
                      <Amount value={item.amount_max} currency={item.currency} />
                    </p>
                  )}

                  {item.signals && item.signals.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {item.signals.map((sig) => (
                        <span
                          key={sig}
                          className="rounded-md bg-[#e8f0f8] px-2 py-0.5 text-[10px] font-semibold text-[#0060ad]"
                        >
                          {signalLabel(sig)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <div className="shrink-0 text-left sm:text-right tabular-nums">
                <p
                  className={`text-lg font-extrabold ${
                    isCredit ? 'text-[#1a6b3c]' : 'text-[#303333]'
                  }`}
                >
                  {isCredit ? '+' : ''}
                  <Amount value={item.amount} currency={item.currency} />
                </p>
                <ConvertedAmount
                  held={item.currency}
                  converted={item.converted_amount}
                  currency={mainCurrency}
                  as="p"
                  className="text-xs text-[#5d605f]"
                />
              </div>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-[#f3f4f3] pt-3.5">
              <button
                type="button"
                disabled={isBusy}
                onClick={() => onConfirm(item)}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#1a6b3c] px-4 py-2 text-xs font-bold text-white transition-opacity hover:opacity-90 disabled:opacity-50"
              >
                <CheckCircle2 size={14} />
                Confirmar
              </button>
              <button
                type="button"
                disabled={isBusy}
                onClick={() => onReject(item)}
                className="inline-flex items-center gap-1.5 rounded-xl bg-red-50 px-4 py-2 text-xs font-bold text-red-600 transition-colors hover:bg-red-100 disabled:opacity-50"
              >
                <XCircle size={14} />
                No es recurrente
              </button>
              <button
                type="button"
                onClick={() => onInspect(item)}
                className="ml-auto inline-flex items-center gap-1.5 rounded-xl bg-[#f3f4f3] px-3 py-2 text-xs font-semibold text-[#5d605f] transition-colors hover:bg-[#edeeed] hover:text-[#303333]"
              >
                <Eye size={13} />
                Ver movimientos
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
}
