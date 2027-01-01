'use client';

import { useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { Money, Quantity } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useInvestmentActivity } from '@/hooks/useInvestments';
import type { ActivityItem } from '@/types/investments';
import { formatFullDate, sectionLabel } from './format';

const PAGE_SIZE = 20;

interface ActivityTabProps {
  emptySections: string[];
}

function kindMeta(item: ActivityItem): { label: string; badgeClass: string } {
  const amount = Number.parseFloat(item.amount);
  switch (item.kind) {
    case 'buy':
      return { label: 'Compra', badgeClass: 'bg-[#e8f0f8] text-[#0060ad]' };
    case 'sell':
      return { label: 'Venta', badgeClass: 'bg-indigo-50 text-indigo-700' };
    case 'deposit_withdrawal':
      return amount >= 0
        ? { label: 'Aportación', badgeClass: 'bg-[#e9f7ec] text-[#216c36]' }
        : { label: 'Retirada', badgeClass: 'bg-[#f3f4f3] text-[#303333]' };
    case 'dividend':
      return { label: 'Dividendo', badgeClass: 'bg-[#e9f7ec] text-[#216c36]' };
    case 'payment_in_lieu':
      return {
        label: 'Pago dividendo',
        badgeClass: 'bg-[#e9f7ec] text-[#216c36]',
      };
    case 'withholding_tax':
      return { label: 'Retención', badgeClass: 'bg-amber-50 text-amber-800' };
    case 'interest_received':
      return {
        label: 'Interés recibido',
        badgeClass: 'bg-[#e9f7ec] text-[#216c36]',
      };
    case 'interest_paid':
      return { label: 'Interés pagado', badgeClass: 'bg-red-50 text-red-700' };
    case 'fee':
      return { label: 'Tasa / comisión', badgeClass: 'bg-amber-50 text-amber-800' };
    case 'asset_transfer':
      return { label: 'Traspaso', badgeClass: 'bg-[#f3f4f3] text-[#303333]' };
    default:
      return { label: 'Otro', badgeClass: 'bg-[#f3f4f3] text-[#5d605f]' };
  }
}

function amountClass(amountBase: string): string {
  const num = Number.parseFloat(amountBase);
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) return 'text-[#5d605f]';
  return num > 0 ? 'text-[#216c36]' : 'text-red-600';
}

function Pagination({
  page,
  totalPages,
  total,
  pageSize,
  onPage,
}: {
  page: number;
  totalPages: number;
  total: number;
  pageSize: number;
  onPage: (p: number) => void;
}) {
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, total);

  const pages: (number | '...')[] = [];
  if (totalPages <= 7) {
    for (let i = 1; i <= totalPages; i++) pages.push(i);
  } else {
    pages.push(1);
    if (page > 3) pages.push('...');
    for (
      let i = Math.max(2, page - 1);
      i <= Math.min(totalPages - 1, page + 1);
      i++
    ) {
      pages.push(i);
    }
    if (page < totalPages - 2) pages.push('...');
    pages.push(totalPages);
  }

  return (
    <div className="flex flex-col items-center gap-3 px-6 py-4 sm:flex-row sm:justify-between">
      <p className="text-xs text-[#5d605f]">
        Mostrando{' '}
        <strong className="text-[#303333]">
          {from} – {to}
        </strong>{' '}
        de <strong className="text-[#303333]">{total}</strong> movimientos
      </p>

      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => onPage(Math.max(1, page - 1))}
          disabled={page === 1}
          aria-label="Página anterior"
          className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#faf9f8] text-[#5d605f] hover:bg-[#f3f4f3] disabled:opacity-40 transition-colors"
        >
          <ChevronLeft size={15} />
        </button>

        {pages.map((p, i) =>
          p === '...' ? (
            <span key={`ellipsis-${i}`} className="px-1 text-xs text-[#5d605f]">
              …
            </span>
          ) : (
            <button
              key={p}
              type="button"
              onClick={() => onPage(p)}
              className={`flex h-8 w-8 items-center justify-center rounded-lg text-sm font-medium transition-colors ${
                page === p
                  ? 'bg-[#0060ad] text-white'
                  : 'text-[#5d605f] hover:bg-[#f3f4f3]'
              }`}
            >
              {p}
            </button>
          ),
        )}

        <button
          type="button"
          onClick={() => onPage(Math.min(totalPages, page + 1))}
          disabled={page === totalPages}
          aria-label="Página siguiente"
          className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#faf9f8] text-[#5d605f] hover:bg-[#f3f4f3] disabled:opacity-40 transition-colors"
        >
          <ChevronRight size={15} />
        </button>
      </div>
    </div>
  );
}

export function ActivityTab({ emptySections }: ActivityTabProps) {
  const { sentence } = useAmountText();
  const [page, setPage] = useState(1);
  const { data, isLoading, isError, isPlaceholderData, refetch } =
    useInvestmentActivity(page, PAGE_SIZE);

  if (isLoading) {
    return (
      <div className="space-y-3 rounded-3xl bg-white p-6 shadow-card">
        {Array.from({ length: 6 }, (_, i) => (
          <div key={i} className="h-12 animate-pulse rounded-xl bg-[#f3f4f3]" />
        ))}
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm text-red-600">
          No se pudo cargar el historial de actividad.
        </p>
        <button
          type="button"
          onClick={() => void refetch()}
          className="mt-3 rounded-full bg-[#f3f4f3] px-4 py-2 text-xs font-medium text-[#303333]"
        >
          Reintentar
        </button>
      </div>
    );
  }

  if (data.items.length === 0) {
    const missingSection = ['Trades', 'CashTransactions', 'Transfers'].find(
      (s) => emptySections.includes(s),
    );
    return (
      <div className="rounded-3xl bg-white p-10 text-center shadow-card">
        <p className="text-sm font-medium text-[#303333]">
          No hay movimientos en este periodo.
        </p>
        {missingSection && (
          <p className="mt-2 text-xs text-[#5d605f]">
            Si esperabas verlos, revisa que la sección {sectionLabel(missingSection)} esté marcada en tu consulta de Interactive Brokers.
          </p>
        )}
      </div>
    );
  }

  const baseCurrency = data.base_currency;

  return (
    <div className="rounded-3xl bg-white shadow-card">
      <UpdatingArea updating={isPlaceholderData}>
        {/* Desktop table */}
        <div className="hidden overflow-x-auto md:block">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="bg-[#faf9f8] text-xs font-semibold uppercase tracking-wider text-[#5d605f]">
                <th className="py-3.5 pl-6 pr-4">Fecha</th>
                <th className="px-4 py-3.5">Tipo</th>
                <th className="px-4 py-3.5">Concepto</th>
                <th className="px-4 py-3.5 text-right">Cantidad · Precio</th>
                <th className="py-3.5 pl-4 pr-6 text-right">Importe</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#f3f4f3]">
              {data.items.map((item, idx) => {
                const meta = kindMeta(item);
                const foreign = item.currency !== baseCurrency;
                return (
                  <tr
                    key={`${item.day}-${item.kind}-${item.symbol ?? 'cash'}-${idx}`}
                    className="hover:bg-[#faf9f8] transition-colors"
                  >
                    <td className="whitespace-nowrap py-4 pl-6 pr-4 text-xs font-medium text-[#5d605f] tabular-nums">
                      {formatFullDate(item.day)}
                    </td>
                    <td className="whitespace-nowrap px-4 py-4">
                      <span
                        className={`inline-block rounded-full px-3 py-1 text-xs font-semibold ${meta.badgeClass}`}
                      >
                        {meta.label}
                      </span>
                    </td>
                    <td className="max-w-md px-4 py-4">
                      {item.symbol && (
                        <span className="mr-2 font-bold text-[#303333]">
                          {item.symbol}
                        </span>
                      )}
                      <span className="text-xs text-[#5d605f]">
                        {sentence(item.description ?? '—')}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-4 py-4 text-right text-xs text-[#5d605f] tabular-nums">
                      {item.quantity !== null && item.price !== null ? (
                        <>
                          <Quantity value={item.quantity} /> ×{' '}
                          <Money value={item.price} currency={item.currency} />
                        </>
                      ) : (
                        '—'
                      )}
                    </td>
                    <td className="whitespace-nowrap py-4 pl-4 pr-6 text-right tabular-nums">
                      <p
                        className={`font-bold ${amountClass(item.amount_base)}`}
                      >
                        <Money value={item.amount_base} currency={baseCurrency} signed />
                      </p>
                      {foreign && (
                        <p className="text-xs text-[#5d605f]">
                          <Money value={item.amount} currency={item.currency} signed />
                        </p>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* Mobile list */}
        <div className="divide-y divide-[#f3f4f3] md:hidden">
          {data.items.map((item, idx) => {
            const meta = kindMeta(item);
            const foreign = item.currency !== baseCurrency;
            return (
              <div
                key={`${item.day}-${item.kind}-${item.symbol ?? 'cash'}-${idx}`}
                className="space-y-1.5 px-4 py-4"
              >
                <div className="flex items-center justify-between gap-2">
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${meta.badgeClass}`}
                  >
                    {meta.label}
                  </span>
                  <span className="text-xs text-[#5d605f] tabular-nums">
                    {formatFullDate(item.day)}
                  </span>
                </div>
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    {item.symbol && (
                      <p className="text-sm font-bold text-[#303333]">
                        {item.symbol}
                      </p>
                    )}
                    <p className="truncate text-xs text-[#5d605f]">
                      {sentence(item.description ?? '—')}
                    </p>
                    {item.quantity !== null && item.price !== null && (
                      <p className="mt-0.5 text-xs text-[#5d605f] tabular-nums">
                        <Quantity value={item.quantity} /> ×{' '}
                        <Money value={item.price} currency={item.currency} />
                      </p>
                    )}
                  </div>
                  <div className="shrink-0 text-right tabular-nums">
                    <p className={`text-sm font-bold ${amountClass(item.amount_base)}`}>
                      <Money value={item.amount_base} currency={baseCurrency} signed />
                    </p>
                    {foreign && (
                      <p className="text-xs text-[#5d605f]">
                        <Money value={item.amount} currency={item.currency} signed />
                      </p>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </UpdatingArea>

      {data.total_pages > 1 && (
        <div className="border-t border-[#f3f4f3]">
          <Pagination
            page={page}
            totalPages={data.total_pages}
            total={data.total}
            pageSize={data.page_size}
            onPage={setPage}
          />
        </div>
      )}
    </div>
  );
}
