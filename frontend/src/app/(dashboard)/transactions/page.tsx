'use client';

import { useState, useEffect, useRef, useCallback } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import {
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronUp,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Pencil,
  X,
  Repeat,
  TrendingUp,
  Calendar,
  Info,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { useTransactions } from '@/hooks/useTransactions';
import { useCategories } from '@/hooks/useCategories';
import { useAccounts } from '@/hooks/useAccounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { categoryLabel, NO_CATEGORY_LABEL, UNCATEGORIZED } from '@/lib/categories';
import { scopeOf } from '@/lib/category-scope';
import { queries } from '@/lib/queries';
import { accountLabel, formatDate as formatWith, maskIban } from '@/lib/format';
import {
  readTransactionFilters,
  unconfirmedOf,
  type TransactionFilters,
} from '@/lib/transaction-filters';
import { activeRefund, refundLabel, usesCategory } from '@/lib/refunds';
import {
  applyTransactionFilters,
  emptyTransactionsMessage,
  restoreReturnFocus,
  transactionsViewHistory as viewHistory,
  type ViewMemory,
} from '@/lib/transactions-view';
import { activeTransfer, TRANSFERS_FILTER } from '@/lib/transfers';
import { useAuth } from '@/providers/auth-provider';
import { AccountHeader } from '@/components/features/AccountHeader';
import { AccountTabs } from '@/components/features/AccountTabs';
import { ConvertedAmount } from '@/components/features/amounts';
import { CategoryDialog, type CategoryTarget } from '@/components/features/categories/CategoryDialog';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { CategoryOptions } from '@/components/features/categories/CategoryOptions';
import { MovementAmount } from '@/components/features/MovementAmount';
import { CategoryBadge } from '@/components/features/CategoryBadge';
import { MovementMark } from '@/components/features/refunds/MovementMark';
import { RefundDetails } from '@/components/features/refunds/RefundDetails';
import { TransferBadge } from '@/components/features/transfers/TransferBadge';
import { TransferDetails } from '@/components/features/transfers/TransferDetails';
import { TransactionRecurringAction } from '@/components/features/recurring/TransactionRecurringAction';
import { recurringLinkLabel } from '@/lib/recurring';
import { UnconfirmedMerchants } from '@/components/features/UnconfirmedMerchants';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import type { Transaction } from '@/types';
import type { UnconfirmedMerchant } from '@/types/categories';

const PAGE_SIZE = 20;

function formatDate(value: string | null): string {
  if (!value) return '—';
  return formatWith(new Date(value + 'T00:00:00'), {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
}

function formatTransactionStatus({ status, is_cancelled }: Transaction): string {
  if (is_cancelled) return 'Cancelada';
  if (status === 'BOOK') return 'Contabilizada';
  if (status === 'PDNG') return 'Pendiente';
  return status;
}

function formatCategorizationMethod(method: Transaction['categorization_method']): string {
  if (method === 'rule_based') return 'Regla directa';
  if (method === 'merchant_map') return 'Mapa de comercio';
  if (method === 'mcc') return 'Código comercio';
  if (method === 'global_dict') return 'Diccionario';
  if (method === 'keyword_rule') return 'Regla semántica';
  if (method === 'merchant_profile') return 'Ficha del comercio';
  if (method === 'manual') return 'Manual';
  return 'Sin método';
}

function formatSuggestionMethod(method: Transaction['suggested_categorization_method']): string {
  if (method === 'keyword_suggested') return 'Sugerencia semántica';
  if (method === 'merchant_suggested') return 'Sugerencia por la ficha del comercio';
  return 'Sin sugerencia';
}

// ─── Toast ───────────────────────────────────────────────────────────────────

interface ToastState {
  message: string;
  type: 'success' | 'error';
}

function Toast({ toast, onDismiss }: { toast: ToastState; onDismiss: () => void }) {
  useEffect(() => {
    const t = setTimeout(onDismiss, 3000);
    return () => clearTimeout(t);
  }, [onDismiss]);

  return (
    <div
      className={`fixed bottom-6 right-6 z-50 flex items-center gap-3 rounded-xl px-5 py-3 shadow-lg text-sm font-semibold text-white transition-all ${
        toast.type === 'success' ? 'bg-[#1a6b3c]' : 'bg-red-600'
      }`}
    >
      {toast.message}
      <button onClick={onDismiss} className="opacity-70 hover:opacity-100">
        <X size={14} />
      </button>
    </div>
  );
}

// ─── Category ────────────────────────────────────────────────────────────────

function targetOf(txn: Transaction): CategoryTarget {
  return {
    transactionId: txn.id,
    title: txn.description ?? txn.creditor_name ?? txn.debtor_name ?? 'Transacción',
    isIncome: txn.credit_debit_indicator === 'CRDT',
    scope: scopeOf(txn),
    categoryId: txn.category_id,
    suggestedId: txn.category_id ? null : txn.suggested_category_id,
    movement: { date: txn.date, amount: txn.amount, currency: txn.currency },
  };
}

function targetOfShop(merchant: UnconfirmedMerchant): CategoryTarget {
  const { date, amount, currency } = merchant;
  return {
    transactionId: merchant.transaction_id,
    title: merchant.name,
    isIncome: false,
    scope: merchant.correction_scope ?? 'merchant_default',
    categoryId: null,
    suggestedId: merchant.suggested_category?.id ?? null,
    movement: date && amount && currency ? { date, amount, currency } : undefined,
    isShop: true,
  };
}

// ─── Table row ───────────────────────────────────────────────────────────────

interface TableRowProps {
  txn: Transaction;
  onEdit: (txn: Transaction) => void;
  updating: boolean;
  isExpanded: boolean;
  onToggleExpanded: (txnId: string) => void;
  onTransferChanged: (message: string) => void;
}

function DetailItem({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div>
      <dt className="text-[10px] font-bold uppercase tracking-widest text-[#9ca3af]">
        {label}
      </dt>
      <dd className="mt-1 break-words text-sm font-medium text-[#303333]">
        {value || '—'}
      </dd>
    </div>
  );
}

function TableRow({
  txn,
  onEdit,
  updating,
  isExpanded,
  onToggleExpanded,
  onTransferChanged,
}: TableRowProps) {
  const { hidden, sentence } = useAmountText();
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
  const label = sentence(
    txn.description ?? txn.creditor_name ?? txn.debtor_name ?? 'Transacción',
  );

  const formattedDate = formatDate(txn.date);

  const accountDisplay = accountLabel({ iban: txn.account_iban, currency: txn.currency });
  const hasEuroAmount = txn.currency !== 'EUR' && txn.amount_eur !== null;
  const confidenceLabel =
    txn.confidence_score != null ? `${Math.round(txn.confidence_score * 100)}%` : '—';
  const categoryName = txn.category_display_name ?? txn.category_name;
  const shownCategory = txn.is_cancelled
    ? 'Cancelado'
    : refund
      ? refundLabel(refund)
      : transfer
        ? 'Traspaso'
        : (categoryName ?? NO_CATEGORY_LABEL);
  const suggestedName = txn.suggested_category_display_name ?? txn.suggested_category_name;
  const suggestionLabel = suggestedName
    ? `${suggestedName}${
        txn.suggested_confidence_score != null
          ? ` (${Math.round(txn.suggested_confidence_score * 100)}%)`
          : ''
      }`
    : '—';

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
                    {recurringLinkLabel(txn)}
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
              {categoryName}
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
              Sugerida: {suggestedName}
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
                {/* On a phone, the column of the amount is out of sight. */}
                <div
                  className={`mt-1 text-sm font-bold tabular-nums md:hidden ${amountTone}`}
                >
                  <MovementAmount transaction={txn} />
                </div>
                {/* The table is wider than a phone: this part fits in what is seen. */}
                <div className="mt-3 max-w-[min(32rem,calc(100vw-8.5rem))] space-y-3">
                  <RefundDetails transaction={txn} onDone={onTransferChanged} />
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
                      {effectiveCategory ? (
                        !refund && (
                          <span className="text-xs text-[#5d605f] md:hidden">
                            {categoryLabel(effectiveCategory)}
                          </span>
                        )
                      ) : txn.suggested_category ? (
                        <span className="text-xs text-[#5d605f]">
                          Sugerida: {categoryLabel(txn.suggested_category)}
                        </span>
                      ) : null}
                    </div>
                  )}
                  <TransferDetails transaction={txn} onDone={onTransferChanged} />
                  <TransactionRecurringAction
                    transaction={txn}
                    onDone={onTransferChanged}
                  />
                </div>
                <dl className="mt-4 grid gap-x-8 gap-y-4 sm:grid-cols-2 lg:grid-cols-4">
                  <DetailItem
                    label="Descripción completa"
                    value={txn.description ? sentence(txn.description) : null}
                  />
                  <DetailItem
                    label="Acreedor"
                    value={txn.creditor_name ? sentence(txn.creditor_name) : null}
                  />
                  <DetailItem
                    label="Deudor"
                    value={txn.debtor_name ? sentence(txn.debtor_name) : null}
                  />
                  <DetailItem
                    label="IBAN"
                    value={hidden ? maskIban(txn.account_iban) : txn.account_iban}
                  />
                  <DetailItem label="Fecha operación" value={formatDate(txn.date)} />
                  <DetailItem label="Fecha valor" value={formatDate(txn.value_date)} />
                  <DetailItem label="Estado" value={formatTransactionStatus(txn)} />
                  <DetailItem
                    label="Tipo"
                    value={isCredit ? 'Ingreso (CRDT)' : 'Cargo (DBIT)'}
                  />
                  <DetailItem label="Categoría" value={shownCategory} />
                  <DetailItem label="Sugerencia" value={suggestionLabel} />
                  <DetailItem
                    label="Método sugerencia"
                    value={formatSuggestionMethod(txn.suggested_categorization_method)}
                  />
                  <DetailItem
                    label="Categorización"
                    value={formatCategorizationMethod(txn.categorization_method)}
                  />
                  <DetailItem label="Confianza" value={confidenceLabel} />
                  <DetailItem label="Referencia banco" value={txn.entry_reference} />
                  <DetailItem label="Código banco" value={txn.bank_transaction_code} />
                  <DetailItem label="Moneda" value={txn.currency} />
                  {hasEuroAmount && (
                    <DetailItem
                      label="Importe en euros"
                      value={
                        <ConvertedAmount
                          held={txn.currency}
                          converted={txn.amount_eur}
                          currency="EUR"
                        />
                      }
                    />
                  )}
                </dl>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
// ─── Skeleton row ─────────────────────────────────────────────────────────────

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

// ─── Pagination ───────────────────────────────────────────────────────────────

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

// ─── Page ─────────────────────────────────────────────────────────────────────

/** What the user has written in the filter bar, applied or not. */
function draftOf(filters: TransactionFilters) {
  return {
    search: filters.search ?? '',
    categoryId: filters.categoryId ?? '',
    dateFrom: filters.dateFrom ?? '',
    dateTo: filters.dateTo ?? '',
  };
}

export default function TransactionsPage() {
  const { user } = useAuth();
  const { shop } = useAmountText();
  const searchParams = useSearchParams();

  // URL-safe filters come from the address; free-text search and per-entry selection
  // stay in JS memory (T3.2) keyed by an opaque per-load id in history.state.
  const urlFilters = readTransactionFilters(searchParams);
  const { page, accountId, merchantOf } = urlFilters;
  const urlKey = searchParams.toString();
  const historyState = typeof window !== 'undefined' ? window.history.state : null;
  const entry = viewHistory.resolve(historyState, merchantOf);
  const navKey = `${entry.key ?? ''}|${urlKey}`;

  const [lastNavKey, setLastNavKey] = useState(navKey);
  const [appliedSearch, setAppliedSearch] = useState(entry.search);
  const [expandedTxnId, setExpandedTxnId] = useState<string | null>(entry.expandedTxnId);
  if (lastNavKey !== navKey) {
    setLastNavKey(navKey);
    setAppliedSearch(entry.search);
    setExpandedTxnId(entry.expandedTxnId);
  }

  const filters: TransactionFilters & { page: number } = appliedSearch
    ? { ...urlFilters, search: appliedSearch }
    : urlFilters;

  // The filter bar follows them, and keeps what is not applied yet when only the
  // account or the page changes.
  const applied = draftOf(filters);
  const appliedKey = JSON.stringify(applied);
  const [draft, setDraft] = useState(applied);
  const [draftKey, setDraftKey] = useState(appliedKey);
  if (draftKey !== appliedKey) {
    setDraftKey(appliedKey);
    setDraft(applied);
  }

  // ── Editing modal ──────────────────────────────────────────────────────────
  const [editing, setEditing] = useState<CategoryTarget | null>(null);

  // ── Scroll & focus across shop views ───────────────────────────────────────
  const pageHeading = useRef<HTMLHeadingElement>(null);
  const shopBar = useRef<HTMLDivElement>(null);
  const shopHeading = useRef<HTMLHeadingElement>(null);
  const shownNav = useRef({ navKey, merchantOf });
  const pendingReturnFocus = useRef<string | undefined>(undefined);

  const handleUnconfirmedReady = useCallback(() => {
    if (pendingReturnFocus.current === undefined) return;
    const active = document.activeElement;
    if (active && active !== document.body && active !== pageHeading.current) {
      pendingReturnFocus.current = undefined;
      return;
    }
    restoreReturnFocus({
      root: document,
      shopId: pendingReturnFocus.current || undefined,
      fallbackHeading: pageHeading.current,
    });
    pendingReturnFocus.current = undefined;
  }, []);

  // Opening a shop scrolls to its bar and focuses its heading; returning restores
  // the scroll position and focuses the origin shop (or the section heading).
  useEffect(() => {
    const prev = shownNav.current;
    if (prev.navKey === navKey) return;
    shownNav.current = { navKey, merchantOf };

    if (merchantOf && prev.merchantOf !== merchantOf) {
      pendingReturnFocus.current = undefined;
      shopBar.current?.scrollIntoView({ block: 'start' });
      shopHeading.current?.focus({ preventScroll: true });
    } else if (!merchantOf && prev.merchantOf) {
      if (entry.scrollY !== undefined) window.scrollTo({ top: entry.scrollY });
      const focusShopId = entry.focusShopId ?? prev.merchantOf;
      const focused = restoreReturnFocus({
        root: document,
        shopId: focusShopId,
        fallbackHeading: pageHeading.current,
      });
      pendingReturnFocus.current =
        focused === 'shop' || focused === 'page' ? focusShopId : undefined;
    }
  }, [navKey, merchantOf, entry.scrollY, entry.focusShopId]);

  function navigateKeepingShop(
    nextFilters: TransactionFilters,
    nextExpanded: string | null = expandedTxnId,
  ) {
    const keepShop = Boolean(nextFilters.merchantOf);
    viewHistory.navigate(window, { ...nextFilters, search: undefined }, {
      search: appliedSearch || undefined,
      expandedTxnId: keepShop ? nextExpanded : null,
      ...(keepShop
        ? {
            shopName: entry.shopName,
            returnScrollY: entry.returnScrollY,
            returnShopId: entry.returnShopId,
          }
        : {}),
    });
  }

  function handleOpenShop(merchant: UnconfirmedMerchant) {
    const y = window.scrollY;
    viewHistory.navigate(
      window,
      unconfirmedOf(merchant.transaction_id),
      {
        expandedTxnId: merchant.transaction_id,
        shopName: merchant.name,
        returnScrollY: y,
        returnShopId: merchant.transaction_id,
      },
      {
        scrollY: y,
        focusShopId: merchant.transaction_id,
        expandedTxnId,
      },
    );
  }

  // ── Toast ──────────────────────────────────────────────────────────────────
  const [toast, setToast] = useState<ToastState | null>(null);

  // ── Data ───────────────────────────────────────────────────────────────────
  const { data, isLoading, isError, isPlaceholderData, refetch } = useTransactions({
    ...filters,
    pageSize: PAGE_SIZE,
  });
  const queryClient = useQueryClient();

  function prefetchView(view: TransactionFilters) {
    void queryClient.prefetchQuery(queries.transactions({ ...view, pageSize: PAGE_SIZE }));
  }

  const { data: categories } = useCategories();
  const { data: accounts, isError: accountsFailed, refetch: refetchAccounts } = useAccounts();
  const account = accounts?.find((candidate) => candidate.id === accountId);
  const accountsLoading = !accounts && !accountsFailed;

  const totalPages = data?.total_pages ?? 1;

  // An old address may lead to an account or a page that no longer exist.
  const accountGone = Boolean(accountId && accounts && !account);
  const pageGone = page > totalPages;

  // ── Handlers ───────────────────────────────────────────────────────────────

  function handleApply(e: React.FormEvent) {
    e.preventDefault();
    const next = applyTransactionFilters(urlFilters, draft);
    const nextSearch = next.search ?? '';
    const keepShop = Boolean(next.merchantOf);
    const nextMemory: ViewMemory = {
      search: nextSearch || undefined,
      expandedTxnId: keepShop ? expandedTxnId : null,
      ...(keepShop
        ? {
            shopName: entry.shopName,
            returnScrollY: entry.returnScrollY,
            returnShopId: entry.returnShopId,
          }
        : {}),
    };
    const { pushed } = viewHistory.navigate(window, { ...next, search: undefined }, nextMemory);
    if (!pushed) setAppliedSearch(nextSearch);
  }

  function handleClearFilters() {
    setDraft(draftOf({}));
    const { pushed } = viewHistory.navigate(window, { accountId }, { expandedTxnId: null });
    if (!pushed) {
      setAppliedSearch('');
      setExpandedTxnId(null);
    }
  }

  function handleBackToAll() {
    setDraft(draftOf({}));
    const { pushed } = viewHistory.navigate(
      window,
      {},
      {
        expandedTxnId: null,
        scrollY: entry.returnScrollY,
        focusShopId: entry.returnShopId ?? merchantOf,
      },
    );
    if (!pushed) {
      setAppliedSearch('');
      setExpandedTxnId(null);
    }
  }

  const hasActiveFilters = Object.values(applied).some(Boolean);
  const openedShopLabel = entry.shopName
    ? shop(entry.shopName, 'este comercio')
    : 'este comercio';

  function handleCategorySaved(changed: number) {
    setToast({
      message:
        changed > 1 ? `Categoría actualizada en ${changed} movimientos` : 'Categoría actualizada',
      type: 'success',
    });
  }

  function handleToggleExpanded(txnId: string) {
    const next = expandedTxnId === txnId ? null : txnId;
    setExpandedTxnId(next);
    viewHistory.patchCurrent(window, { expandedTxnId: next });
  }

  function handleEditTransaction(txn: Transaction) {
    if (isPlaceholderData) return;
    setEditing(targetOf(txn));
  }

  // ── Render ─────────────────────────────────────────────────────────────────

  return (
    <>
      {/* Toast notification */}
      {toast && <Toast toast={toast} onDismiss={() => setToast(null)} />}

      {editing && categories && (
        <CategoryDialog
          target={editing}
          categories={categories}
          onClose={() => setEditing(null)}
          onSaved={handleCategorySaved}
        />
      )}

      <div className="space-y-6">
        {/* Page header */}
        <div
          className={`flex flex-wrap items-start justify-between gap-4 ${accountId ? '' : 'movil:contents'}`}
        >
          <div className="min-w-0 flex-1">
            {account ? (
              <AccountHeader account={account} mainCurrency={user?.currency ?? 'EUR'} />
            ) : accountId && accountsLoading ? (
              <div className="h-[4.25rem] w-64 animate-pulse rounded-2xl bg-[#f3f4f3]" />
            ) : (
              <div className="movil:sr-only">
                <h1
                  ref={pageHeading}
                  tabIndex={-1}
                  className="rounded text-3xl font-extrabold tracking-tight text-[#303333] outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/40"
                >
                  Movimientos
                </h1>
                <p className="mt-1 text-sm text-[#5d605f]">
                  Gestiona y revisa todos tus movimientos financieros en un solo lugar.
                </p>
              </div>
            )}
          </div>
          <Link
            href="/recurring"
            className="inline-flex items-center gap-1.5 rounded-xl bg-white px-3.5 py-2 text-xs font-bold text-[#0060ad] shadow-card transition-colors hover:bg-[#e8f0f8] movil:hidden"
          >
            <Repeat size={14} />
            Recurrentes
          </Link>
        </div>

        {/* ── Accounts ───────────────────────────────────────────────────── */}
        {accounts && accounts.length > 1 && (
          <AccountTabs
            accounts={accounts}
            selectedId={accountId}
            onSelect={(id) => navigateKeepingShop({ ...filters, accountId: id, page: 1 })}
            onIntent={(id) => prefetchView({ ...filters, accountId: id, page: 1 })}
          />
        )}
        {accountsLoading && (
          <div className="h-16 animate-pulse rounded-2xl bg-[#f3f4f3]" />
        )}
        {!accounts && accountsFailed && (
          <p className="text-xs text-red-600">
            No se pudieron cargar tus cuentas.{' '}
            <button
              type="button"
              onClick={() => refetchAccounts()}
              className="font-semibold text-[#0060ad] hover:underline"
            >
              Reintentar
            </button>
          </p>
        )}

        {/* ── To confirm ─────────────────────────────────────────────────── */}
        {/* About every account, so only in the first view of all of them. */}
        <UnconfirmedMerchants
          visible={!accountId && page === 1 && !hasActiveFilters && !merchantOf}
          onOpen={handleOpenShop}
          onChoose={(merchant) => setEditing(targetOfShop(merchant))}
          onDone={(message) => setToast({ message, type: 'success' })}
          onFailed={(message) => setToast({ message, type: 'error' })}
          onListReady={handleUnconfirmedReady}
        />

        {/* ── Filter bar ─────────────────────────────────────────────────── */}
        <form
          onSubmit={handleApply}
          className="rounded-2xl bg-white p-5 shadow-card"
        >
          <div className="flex flex-wrap gap-3">
            {/* Search */}
            <div className="min-w-[180px] flex-1">
              <label className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Buscador
              </label>
              <div className="relative">
                <Search
                  size={14}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
                />
                <input
                  type="text"
                  placeholder="Comercio o concepto…"
                  value={draft.search}
                  onChange={(e) => setDraft({ ...draft, search: e.target.value })}
                  className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-9 pr-3 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
                />
              </div>
            </div>

            {/* Category */}
            <div className="min-w-[160px] flex-1">
              <label className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Categoría
              </label>
              <select
                value={draft.categoryId}
                onChange={(e) => setDraft({ ...draft, categoryId: e.target.value })}
                className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-3 pr-8 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all appearance-none"
              >
                <option value="">Todas</option>
                <option value={UNCATEGORIZED}>{NO_CATEGORY_LABEL}</option>
                <option value={TRANSFERS_FILTER}>Traspasos</option>
                <CategoryOptions categories={categories ?? []} />
              </select>
            </div>

            {/* Date from */}
            <div className="min-w-[140px]">
              <label className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Desde
              </label>
              <div className="relative">
                <Calendar
                  size={14}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
                />
                <input
                  type="date"
                  value={draft.dateFrom}
                  onChange={(e) => setDraft({ ...draft, dateFrom: e.target.value })}
                  className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-9 pr-3 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
                />
              </div>
            </div>

            {/* Date to */}
            <div className="min-w-[140px]">
              <label className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                Hasta
              </label>
              <div className="relative">
                <Calendar
                  size={14}
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
                />
                <input
                  type="date"
                  value={draft.dateTo}
                  onChange={(e) => setDraft({ ...draft, dateTo: e.target.value })}
                  className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-9 pr-3 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
                />
              </div>
            </div>

            {/* Actions */}
            <div className="flex items-end gap-2">
              <button
                type="submit"
                className="flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all whitespace-nowrap"
              >
                <SlidersHorizontal size={14} />
                Aplicar
              </button>
              {hasActiveFilters && (
                <button
                  type="button"
                  onClick={handleClearFilters}
                  className="rounded-xl bg-[#f3f4f3] px-4 py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors whitespace-nowrap"
                >
                  Limpiar
                </button>
              )}
            </div>
          </div>
        </form>

        {/* ── Shop opened from "Por confirmar" ────────────────────────────── */}
        {merchantOf && (
          <div
            ref={shopBar}
            role="region"
            aria-labelledby="opened-shop-title"
            className="flex scroll-mt-24 flex-wrap items-center justify-between gap-3 rounded-2xl bg-[#e8f0f8] px-5 py-3"
          >
            <h2
              id="opened-shop-title"
              ref={shopHeading}
              tabIndex={-1}
              className="min-w-0 break-words rounded text-sm font-normal text-[#303333] outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/40"
            >
              Movimientos sin categoría de{' '}
              <strong className="font-bold">{openedShopLabel}</strong>
            </h2>
            <button
              type="button"
              onClick={handleBackToAll}
              className="inline-flex items-center gap-1 whitespace-nowrap text-xs font-semibold text-[#0060ad] hover:underline"
            >
              <ChevronLeft size={14} />
              Volver a todos
            </button>
          </div>
        )}

        {/* ── Error state ─────────────────────────────────────────────────── */}
        {isError && (
          <div className="rounded-2xl bg-white px-6 py-8 text-center shadow-card-md">
            <p className="text-sm font-medium text-red-600">
              No se pudieron cargar las transacciones.
            </p>
            <button
              onClick={() => refetch()}
              className="mt-3 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all"
            >
              <RefreshCw size={13} />
              Reintentar
            </button>
          </div>
        )}

        {/* ── Transaction table ────────────────────────────────────────────── */}
        {!isError && (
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
                      <td colSpan={6} className="py-14 text-center">
                        <p className="text-sm text-[#5d605f]">
                          {emptyTransactionsMessage({ accountGone, pageGone, filters })}
                        </p>
                        {(accountGone || pageGone) && (
                          <button
                            type="button"
                            onClick={() =>
                              navigateKeepingShop({ ...filters, accountId: account?.id, page: 1 })
                            }
                            className="mt-3 text-sm font-semibold text-[#0060ad] hover:underline"
                          >
                            {accountGone ? 'Ver todas las cuentas' : 'Ir a la primera página'}
                          </button>
                        )}
                      </td>
                    </tr>
                  ) : (
                    data?.transactions.map((txn) => (
                      <TableRow
                        key={txn.id}
                        txn={txn}
                        onEdit={handleEditTransaction}
                        updating={isPlaceholderData}
                        isExpanded={expandedTxnId === txn.id}
                        onToggleExpanded={handleToggleExpanded}
                        onTransferChanged={(message) => setToast({ message, type: 'success' })}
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
                onPage={(next) =>
                  navigateKeepingShop(
                    { ...filters, page: next },
                    next === 1 ? (merchantOf ?? null) : null,
                  )
                }
                onIntent={(next) => prefetchView({ ...filters, page: next })}
              />
            )}
          </div>
        )}

        {/* ── Footer ──────────────────────────────────────────────────────── */}
        <footer className="border-t border-[#f3f4f3] pt-6 pb-2">
          <div className="flex flex-col items-center gap-2 text-center sm:flex-row sm:justify-between">
            <p className="text-xs text-[#5d605f]">
              © 2024 Wallo Personal Finance.{' '}
              <span className="italic">The Digital Sanctuary.</span>
            </p>
            <div className="flex gap-4 text-xs text-[#5d605f]">
              <a href="#" className="hover:text-[#303333] transition-colors">Privacidad</a>
              <a href="#" className="hover:text-[#303333] transition-colors">Términos</a>
              <a href="#" className="hover:text-[#303333] transition-colors">Soporte</a>
              <a href="#" className="hover:text-[#303333] transition-colors">Contacto</a>
            </div>
          </div>
        </footer>
      </div>
    </>
  );
}
