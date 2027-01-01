'use client';

import Link from 'next/link';
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Info,
  Pencil,
  Repeat,
  TrendingUp,
} from 'lucide-react';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { CategoryBadge } from '@/components/features/CategoryBadge';
import { MovementAmount } from '@/components/features/MovementAmount';
import { TransactionRecurringAction } from '@/components/features/recurring/TransactionRecurringAction';
import { MovementMark } from '@/components/features/refunds/MovementMark';
import { RefundDetails } from '@/components/features/refunds/RefundDetails';
import { TransferBadge } from '@/components/features/transfers/TransferBadge';
import { TransferDetails } from '@/components/features/transfers/TransferDetails';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useTransactions } from '@/hooks/useTransactions';
import { categoryLabel } from '@/lib/categories';
import { accountLabel } from '@/lib/format';
import { movementTitle } from '@/lib/movements';
import { recurringLinkLabel } from '@/lib/recurring';
import { activeRefund, usesCategory } from '@/lib/refunds';
import type { TransactionFilters } from '@/lib/transaction-filters';
import { activeTransfer } from '@/lib/transfers';
import type { Transaction } from '@/types';
import { BankDetails } from './BankDetails';
import { EmptyMovements } from './EmptyMovements';
import { formatDay } from './format-day';
import { LoadError } from './LoadError';

const PAGE_SIZE = 20;

interface TableRowProps {
  txn: Transaction;
  onEdit: (txn: Transaction) => void;
  updating: boolean;
  isExpanded: boolean;
  onToggleExpanded: (txnId: string) => void;
  onDone: (message: string) => void;
}

function TableRow({
  txn,
  onEdit,
  updating,
  isExpanded,
  onToggleExpanded,
  onDone,
}: TableRowProps) {
  const { sentence, name } = useAmountText();
  // A transfer does not use its category, but gets it back if it is undone.
  const transfer = activeTransfer(txn);
  // Neither does what was sent back or cancelled. A refund uses the one of its charge.
  const refund = activeRefund(txn);
  const effectiveCategory = refund ? refund.category : txn.category;
  const isMarked = txn.is_cancelled || refund !== null;
  const canEdit = !transfer && usesCategory(txn);
  const isCredit = txn.credit_debit_indicator === 'CRDT';
  const amountTone = txn.is_cancelled
    ? 'text-[#5d605f] line-through'
    : isCredit
      ? 'text-[#1a6b3c]'
      : 'text-red-500';
  const label = sentence(movementTitle(txn));

  const formattedDate = formatDay(txn.date);

  const accountDisplay = accountLabel({ iban: txn.account_iban, currency: txn.currency });
  const categoryName = txn.category_display_name ?? txn.category_name;
  const suggestedName = txn.suggested_category_display_name ?? txn.suggested_category_name;

  return (
    <>
      <tr
        onClick={() => onToggleExpanded(txn.id)}
        className={`group cursor-pointer border-b border-[#f3f4f3] last:border-0 transition-colors ${
          isExpanded ? 'bg-[#fbfcfb]' : 'hover:bg-[#faf9f8]'
        }`}
      >
        {/* Date */}
        <td className="py-4 pl-6 pr-4 text-sm text-[#5d605f] whitespace-nowrap">
          {formattedDate}
        </td>

        {/* Merchant */}
        <td className="py-4 px-4 max-w-[220px]">
          <div className="flex items-center gap-3 min-w-0">
            {isMarked ? (
              <CategoryIcon category={refund?.category ?? null} />
            ) : isCredit ? (
              <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-emerald-100">
                <TrendingUp size={15} className="text-emerald-600" />
              </div>
            ) : (
              <CategoryIcon category={transfer ? null : txn.category} />
            )}
            <div className="min-w-0">
              <span
                title={label}
                className="block truncate text-sm font-semibold text-[#303333]"
              >
                {label}
              </span>
              {!transfer && txn.recurring_charge_id && (
                <Link
                  href={`/recurring?id=${txn.recurring_charge_id}`}
                  onClick={(event) => event.stopPropagation()}
                  className={`mt-0.5 inline-flex max-w-full items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold transition-colors ${
                    txn.recurring_status === 'suggested'
                      ? 'bg-amber-50 text-amber-800 hover:bg-amber-100'
                      : 'bg-[#e8f5ee] text-[#1a6b3c] hover:bg-[#d8efe2]'
                  }`}
                >
                  <Repeat size={10} className="shrink-0" />
                  <span className="truncate">
                    {name(recurringLinkLabel(txn), 'Recurrente')}
                  </span>
                </Link>
              )}
            </div>
          </div>
        </td>

        {/* Category badge */}
        <td className="py-4 px-4">
          {isMarked ? (
            <span onClick={canEdit ? (event) => event.stopPropagation() : undefined}>
              <MovementMark
                transaction={txn}
                onEdit={updating ? undefined : () => onEdit(txn)}
              />
            </span>
          ) : transfer ? (
            <TransferBadge transfer={transfer} />
          ) : txn.category ? (
            <span onClick={(event) => event.stopPropagation()}>
              <CategoryBadge
                name={categoryLabel(txn.category)}
                color={txn.category.color}
                method={txn.categorization_method}
                onClick={updating ? undefined : () => onEdit(txn)}
              />
            </span>
          ) : categoryName ? (
            // Fallback: name string without color object (shouldn't happen with new backend)
            <span className="inline-block rounded-full bg-[#f3f4f3] px-3 py-1 text-xs font-semibold text-[#5d605f]">
              {sentence(categoryName)}
            </span>
          ) : txn.suggested_category ? (
            <span onClick={(event) => event.stopPropagation()}>
              <CategoryBadge
                name={`Sugerida: ${categoryLabel(txn.suggested_category)}`}
                color={txn.suggested_category.color}
                method={txn.suggested_categorization_method}
                onClick={updating ? undefined : () => onEdit(txn)}
              />
            </span>
          ) : suggestedName ? (
            <button
              type="button"
              disabled={updating}
              onClick={(event) => {
                event.stopPropagation();
                onEdit(txn);
              }}
              className="inline-block rounded-full border border-dashed border-[#0060ad]/40 bg-[#e8f0f8] px-3 py-1 text-xs font-semibold text-[#0060ad] disabled:opacity-60"
            >
              Sugerida: {sentence(suggestedName)}
            </button>
          ) : (
            <button
              type="button"
              disabled={updating}
              onClick={(event) => {
                event.stopPropagation();
                onEdit(txn);
              }}
              className="text-xs text-[#5d605f] hover:text-[#0060ad] transition-colors disabled:opacity-60"
            >
              + Categorizar
            </button>
          )}
        </td>

        {/* Account */}
        <td className="py-4 px-4 text-sm text-[#5d605f] whitespace-nowrap">
          {accountDisplay}
        </td>

        {/* Amount */}
        <td
          className={`whitespace-nowrap py-4 px-4 text-right text-sm font-bold tabular-nums ${amountTone}`}
        >
          <MovementAmount transaction={txn} />
        </td>

        {/* Actions */}
        <td className="py-4 pl-4 pr-6 text-right">
          <div className="flex justify-end gap-2">
            {canEdit && (
              <button
                type="button"
                disabled={updating}
                onClick={(event) => {
                  event.stopPropagation();
                  onEdit(txn);
                }}
                title="Editar categoría"
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#f3f4f3] px-3 py-1.5 text-xs font-medium text-[#5d605f] opacity-0 group-hover:opacity-100 hover:bg-[#edeeed] hover:text-[#303333] transition-all disabled:opacity-40"
              >
                <Pencil size={12} />
                Editar
              </button>
            )}
            <button
              onClick={(event) => {
                event.stopPropagation();
                onToggleExpanded(txn.id);
              }}
              title={isExpanded ? 'Ocultar detalles' : 'Ver detalles'}
              aria-expanded={isExpanded}
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-[#f3f4f3] text-[#5d605f] hover:bg-[#edeeed] hover:text-[#303333] transition-colors"
            >
              {isExpanded ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
            </button>
          </div>
        </td>
      </tr>

      {isExpanded && (
        <tr className="border-b border-[#e8ecea] bg-[#fbfcfb]">
          <td colSpan={6} className="px-6 py-5">
            <div className="flex items-start gap-3">
              <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#e8f0f8] text-[#0060ad]">
                <Info size={15} />
              </div>
              <div className="min-w-0 flex-1">
                <p className="break-words text-base font-bold text-[#303333]">
                  {label}
                </p>
                <div className="mt-3 max-w-lg space-y-3">
                  <RefundDetails transaction={txn} onDone={onDone} />
                  {canEdit && (
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                      <button
                        type="button"
                        disabled={updating}
                        onClick={() => onEdit(txn)}
                        className={
                          effectiveCategory
                            ? 'rounded-lg bg-[#f3f4f3] px-4 py-2 text-xs font-bold text-[#303333] outline-none transition-colors hover:bg-[#edeeed] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60'
                            : 'rounded-lg bg-[#0060ad] px-4 py-2 text-xs font-bold text-white outline-none transition-all hover:opacity-90 focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60'
                        }
                      >
                        {effectiveCategory ? 'Cambiar categoría' : 'Elegir categoría'}
                      </button>
                      {!effectiveCategory && txn.suggested_category && (
                        <span className="text-xs text-[#5d605f]">
                          Sugerida: {sentence(categoryLabel(txn.suggested_category))}
                        </span>
                      )}
                    </div>
                  )}
                  <TransferDetails transaction={txn} onDone={onDone} />
                  <TransactionRecurringAction
                    transaction={txn}
                    onDone={onDone}
                  />
                </div>
                <BankDetails
                  transaction={txn}
                  className="mt-4 sm:grid-cols-2 lg:grid-cols-4"
                />
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function SkeletonRow() {
  return (
    <tr className="border-b border-[#f3f4f3]">
      <td className="py-4 pl-6 pr-4">
        <div className="h-4 w-24 animate-pulse rounded-full bg-[#f3f4f3]" />
      </td>
      <td className="py-4 px-4">
        <div className="flex items-center gap-3">
          <div className="h-9 w-9 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="h-4 w-36 animate-pulse rounded-full bg-[#f3f4f3]" />
        </div>
      </td>
      <td className="py-4 px-4">
        <div className="h-6 w-24 animate-pulse rounded-full bg-[#f3f4f3]" />
      </td>
      <td className="py-4 px-4">
        <div className="h-4 w-16 animate-pulse rounded-full bg-[#f3f4f3]" />
      </td>
      <td className="py-4 px-4">
        <div className="ml-auto h-4 w-20 animate-pulse rounded-full bg-[#f3f4f3]" />
      </td>
      <td className="py-4 pl-4 pr-6" />
    </tr>
  );
}

interface PaginationProps {
  page: number;
  totalPages: number;
  total: number;
  pageSize: number;
  onPage: (p: number) => void;
  /** The user is about to open a page. */
  onIntent: (p: number) => void;
}

function Pagination({ page, totalPages, total, pageSize, onPage, onIntent }: PaginationProps) {
  const intent = (p: number) => ({
    onPointerEnter: () => onIntent(p),
    onFocus: () => onIntent(p),
  });

  const from = (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, total);

  // Build visible page numbers: [1] ... [prev] [cur] [next] ... [last]
  const pages: (number | '...')[] = [];
  if (totalPages <= 7) {
    for (let i = 1; i <= totalPages; i++) pages.push(i);
  } else {
    pages.push(1);
    if (page > 3) pages.push('...');
    for (let i = Math.max(2, page - 1); i <= Math.min(totalPages - 1, page + 1); i++) {
      pages.push(i);
    }
    if (page < totalPages - 2) pages.push('...');
    pages.push(totalPages);
  }

  return (
    <div className="flex flex-col items-center gap-3 border-t border-[#f3f4f3] px-6 py-4 sm:flex-row sm:justify-between">
      <p className="text-xs text-[#5d605f]">
        Mostrando{' '}
        <strong className="text-[#303333]">
          {from} – {to}
        </strong>{' '}
        de <strong className="text-[#303333]">{total}</strong> transacciones
      </p>

      <div className="flex items-center gap-1">
        <button
          onClick={() => onPage(Math.max(1, page - 1))}
          {...intent(Math.max(1, page - 1))}
          disabled={page === 1}
          className="flex h-8 w-8 items-center justify-center rounded-lg border border-[#f3f4f3] text-[#5d605f] hover:bg-[#f3f4f3] disabled:opacity-40 transition-colors"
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
              onClick={() => onPage(p)}
              {...intent(p)}
              className={`flex h-8 w-8 items-center justify-center rounded-lg text-sm font-medium transition-colors ${
                page === p
                  ? 'bg-[#0060ad] text-white shadow-sm'
                  : 'text-[#5d605f] hover:bg-[#f3f4f3]'
              }`}
            >
              {p}
            </button>
          ),
        )}

        <button
          onClick={() => onPage(Math.min(totalPages, page + 1))}
          {...intent(Math.min(totalPages, page + 1))}
          disabled={page === totalPages}
          className="flex h-8 w-8 items-center justify-center rounded-lg border border-[#f3f4f3] text-[#5d605f] hover:bg-[#f3f4f3] disabled:opacity-40 transition-colors"
        >
          <ChevronRight size={15} />
        </button>
      </div>
    </div>
  );
}

interface TransactionTableProps {
  filters: TransactionFilters & { page: number };
  isAccountGone: boolean;
  expandedTxnId: string | null;
  onToggleExpanded: (txnId: string) => void;
  onEdit: (txn: Transaction) => void;
  onDone: (message: string) => void;
  onPage: (page: number) => void;
  /** The user is about to open a page. */
  onPageIntent: (page: number) => void;
  /** Back to the first page, of an account that exists. */
  onReset: () => void;
}

/** The movements on a computer, page by page. A phone has MovementList. */
export function TransactionTable({
  filters,
  isAccountGone,
  expandedTxnId,
  onToggleExpanded,
  onEdit,
  onDone,
  onPage,
  onPageIntent,
  onReset,
}: TransactionTableProps) {
  const { data, isLoading, isError, isPlaceholderData, refetch } = useTransactions({
    ...filters,
    pageSize: PAGE_SIZE,
  });
  const { page } = filters;
  const totalPages = data?.total_pages ?? 1;

  function handleEdit(txn: Transaction) {
    if (!isPlaceholderData) onEdit(txn);
  }

  if (isError) return <LoadError onRetry={() => refetch()} />;

  return (
    <div className="overflow-hidden rounded-2xl bg-white shadow-card-md">
      <UpdatingArea updating={isPlaceholderData} className="overflow-x-auto">
        <table className="w-full min-w-[760px] table-fixed">
          <colgroup>
            <col className="w-[14%]" />
            <col className="w-[28%]" />
            <col className="w-[23%]" />
            <col className="w-[12%]" />
            <col className="w-[13%]" />
            <col className="w-[10%]" />
          </colgroup>
          <thead>
            <tr className="border-b border-[#f3f4f3]">
              <th className="py-3.5 pl-6 pr-4 text-left text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Fecha
              </th>
              <th className="py-3.5 px-4 text-left text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Comercio
              </th>
              <th className="py-3.5 px-4 text-left text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Categoría
              </th>
              <th className="py-3.5 px-4 text-left text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Cuenta
              </th>
              <th className="py-3.5 px-4 text-right text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Importe
              </th>
              <th className="py-3.5 pl-4 pr-6 text-right text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Acciones
              </th>
            </tr>
          </thead>
          <tbody>
            {isLoading ? (
              Array.from({ length: 8 }, (_, i) => <SkeletonRow key={i} />)
            ) : (data?.transactions.length ?? 0) === 0 ? (
              <tr>
                <td colSpan={6}>
                    <EmptyMovements
                      filters={filters}
                      isAccountGone={isAccountGone}
                      isPageGone={page > totalPages}
                      onReset={onReset}
                    />
                  </td>
              </tr>
            ) : (
              data?.transactions.map((txn) => (
                <TableRow
                  key={txn.id}
                  txn={txn}
                  onEdit={handleEdit}
                  updating={isPlaceholderData}
                  isExpanded={expandedTxnId === txn.id}
                  onToggleExpanded={onToggleExpanded}
                  onDone={onDone}
                />
              ))
            )}
          </tbody>
        </table>
      </UpdatingArea>

      {/* Pagination */}
      {!isLoading && data && data.total > 0 && (
        <Pagination
          page={page}
          totalPages={totalPages}
          total={data.total}
          pageSize={PAGE_SIZE}
          onPage={onPage}
          onIntent={onPageIntent}
        />
      )}
    </div>
  );
}
