'use client';

import { useState, useRef, useEffect } from 'react';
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
  ShoppingCart,
  Utensils,
  Car,
  Home,
  Heart,
  Shirt,
  BookOpen,
  Repeat,
  TrendingUp,
  CreditCard,
  Calendar,
  Info,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import {
  useAcceptSuggestions,
  useSetTransactionCategory,
  useTransactions,
} from '@/hooks/useTransactions';
import { useCategories } from '@/hooks/useCategories';
import { useAccounts } from '@/hooks/useAccounts';
import { queries } from '@/lib/queries';
import { accountLabel, convertedLabel, formatDate as formatWith } from '@/lib/format';
import {
  readTransactionFilters,
  transactionsHref,
  type TransactionFilters,
} from '@/lib/transaction-filters';
import { activeTransfer, TRANSFERS_FILTER } from '@/lib/transfers';
import { useAuth } from '@/providers/auth-provider';
import { AccountHeader } from '@/components/features/AccountHeader';
import { AccountTabs } from '@/components/features/AccountTabs';
import { MovementAmount } from '@/components/features/MovementAmount';
import { CategoryBadge } from '@/components/features/CategoryBadge';
import { TransferBadge } from '@/components/features/transfers/TransferBadge';
import { TransferDetails } from '@/components/features/transfers/TransferDetails';
import { TransactionRecurringAction } from '@/components/features/recurring/TransactionRecurringAction';
import { recurringLinkLabel } from '@/lib/recurring';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import type { Transaction } from '@/types';
import type { Category } from '@/types/categories';

const PAGE_SIZE = 20;

// ─── Category icon map (lucide icon name → component) ───────────────────────

const ICON_MAP: Record<string, React.ElementType> = {
  'shopping-cart': ShoppingCart,
  utensils: Utensils,
  car: Car,
  home: Home,
  heart: Heart,
  shirt: Shirt,
  book: BookOpen,
  repeat: Repeat,
  'trending-up': TrendingUp,
};

// ─── Category colour map (by name slug) ──────────────────────────────────────

const CATEGORY_COLOURS: Record<string, { bg: string; text: string; iconBg: string; iconColor: string }> = {
  'alimentación': {
    bg: 'bg-green-50', text: 'text-green-800',
    iconBg: 'bg-green-100', iconColor: 'text-green-600',
  },
  'ocio y cenas': {
    bg: 'bg-blue-50', text: 'text-blue-800',
    iconBg: 'bg-blue-100', iconColor: 'text-blue-600',
  },
  'transporte': {
    bg: 'bg-orange-50', text: 'text-orange-800',
    iconBg: 'bg-orange-100', iconColor: 'text-orange-500',
  },
  'hogar y servicios': {
    bg: 'bg-teal-50', text: 'text-teal-800',
    iconBg: 'bg-teal-100', iconColor: 'text-teal-600',
  },
  'salud': {
    bg: 'bg-rose-50', text: 'text-rose-800',
    iconBg: 'bg-rose-100', iconColor: 'text-rose-500',
  },
  'ropa': {
    bg: 'bg-purple-50', text: 'text-purple-800',
    iconBg: 'bg-purple-100', iconColor: 'text-purple-500',
  },
  'educación': {
    bg: 'bg-indigo-50', text: 'text-indigo-800',
    iconBg: 'bg-indigo-100', iconColor: 'text-indigo-500',
  },
  'suscripciones': {
    bg: 'bg-amber-50', text: 'text-amber-800',
    iconBg: 'bg-amber-100', iconColor: 'text-amber-500',
  },
};

const DEFAULT_EXPENSE_COLOURS = {
  bg: 'bg-[#f3f4f3]', text: 'text-[#5d605f]',
  iconBg: 'bg-[#f3f4f3]', iconColor: 'text-[#5d605f]',
};

const INCOME_COLOURS = {
  bg: 'bg-emerald-50', text: 'text-emerald-800',
  iconBg: 'bg-emerald-100', iconColor: 'text-emerald-600',
};

function getCategoryColours(name: string | null, isCredit: boolean) {
  if (!name) return isCredit ? INCOME_COLOURS : DEFAULT_EXPENSE_COLOURS;
  return CATEGORY_COLOURS[name.toLowerCase()] ?? DEFAULT_EXPENSE_COLOURS;
}

function getCategoryIcon(icon: string | null): React.ElementType {
  if (!icon) return CreditCard;
  return ICON_MAP[icon.toLowerCase()] ?? CreditCard;
}

function renderCategoryIcon(icon: string | null, className: string) {
  const iconName = icon?.toLowerCase();
  if (iconName === 'shopping-cart') return <ShoppingCart size={15} className={className} />;
  if (iconName === 'utensils') return <Utensils size={15} className={className} />;
  if (iconName === 'car') return <Car size={15} className={className} />;
  if (iconName === 'home') return <Home size={15} className={className} />;
  if (iconName === 'heart') return <Heart size={15} className={className} />;
  if (iconName === 'shirt') return <Shirt size={15} className={className} />;
  if (iconName === 'book') return <BookOpen size={15} className={className} />;
  if (iconName === 'repeat') return <Repeat size={15} className={className} />;
  if (iconName === 'trending-up') return <TrendingUp size={15} className={className} />;
  return <CreditCard size={15} className={className} />;
}

function formatDate(value: string | null): string {
  if (!value) return '—';
  return formatWith(new Date(value + 'T00:00:00'), {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
}

function formatTransactionStatus(status: string): string {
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
  if (method === 'ml_auto') return 'Automática';
  if (method === 'manual') return 'Manual';
  return 'Sin método';
}

function formatSuggestionMethod(method: Transaction['suggested_categorization_method']): string {
  if (method === 'keyword_suggested') return 'Sugerencia semántica';
  if (method === 'ml_suggested') return 'Sugerencia ML';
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

// ─── Category edit modal ─────────────────────────────────────────────────────

interface CategoryModalProps {
  transaction: Transaction;
  categories: Category[];
  onClose: () => void;
  onSaved: () => void;
}

function CategoryModal({ transaction, categories, onClose, onSaved }: CategoryModalProps) {
  const [selected, setSelected] = useState<string | null>(
    transaction.category_id ?? transaction.suggested_category_id ?? null,
  );
  const overlayRef = useRef<HTMLDivElement>(null);

  const mutation = useSetTransactionCategory();

  function handleSave() {
    mutation.mutate(
      { transactionId: transaction.id, categoryId: selected },
      {
        onSuccess: () => {
          onSaved();
          onClose();
        },
      },
    );
  }

  function handleOverlayClick(e: React.MouseEvent) {
    if (e.target === overlayRef.current) onClose();
  }

  const isCredit = transaction.credit_debit_indicator === 'CRDT';

  return (
    <div
      ref={overlayRef}
      onClick={handleOverlayClick}
      className="fixed inset-0 z-40 flex items-center justify-center bg-black/30 p-4 backdrop-blur-sm"
    >
      <div className="max-h-full w-full max-w-sm overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl">
        {/* Header */}
        <div className="mb-4 flex items-start justify-between">
          <div>
            <p className="text-xs font-bold uppercase tracking-widest text-[#5d605f]">
              Editar categoría
            </p>
            <p className="mt-0.5 text-sm font-semibold text-[#303333] truncate max-w-[240px]">
              {transaction.description ?? transaction.creditor_name ?? transaction.debtor_name ?? 'Transacción'}
            </p>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-1 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] transition-colors"
          >
            <X size={16} />
          </button>
        </div>

        {/* Category list */}
        <div className="max-h-72 space-y-1.5 overflow-y-auto">
          {/* "Sin categoría" option */}
          <button
            onClick={() => setSelected(null)}
            className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm transition-colors ${
              selected === null
                ? 'bg-[#0060ad]/10 text-[#0060ad] font-semibold ring-1 ring-[#0060ad]/20'
                : 'hover:bg-[#f3f4f3] text-[#5d605f]'
            }`}
          >
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[#f3f4f3]">
              <CreditCard size={14} className="text-[#5d605f]" />
            </div>
            Sin categoría
          </button>

          {categories
            .filter((c) => (isCredit ? c.type === 'income' : c.type === 'expense'))
            .concat(categories.filter((c) => (isCredit ? c.type === 'expense' : c.type === 'income')))
            .map((cat) => {
              const Icon = getCategoryIcon(cat.icon);
              const colours = getCategoryColours(cat.name, false);
              const isActive = selected === cat.id;
              return (
                <button
                  key={cat.id}
                  onClick={() => setSelected(cat.id)}
                  className={`flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm transition-colors ${
                    isActive
                      ? 'bg-[#0060ad]/10 text-[#0060ad] font-semibold ring-1 ring-[#0060ad]/20'
                      : 'hover:bg-[#f3f4f3] text-[#303333]'
                  }`}
                >
                  <div
                    className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${colours.iconBg}`}
                  >
                    <Icon size={14} className={colours.iconColor} />
                  </div>
                  <span className="flex-1">{cat.name}</span>
                  {cat.is_custom && (
                    <span className="text-[10px] font-medium text-[#5d605f] opacity-60">custom</span>
                  )}
                </button>
              );
            })}
        </div>

        {/* Actions */}
        <div className="mt-5 flex gap-2">
          <button
            onClick={onClose}
            className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors"
          >
            Cancelar
          </button>
          <button
            onClick={handleSave}
            disabled={mutation.isPending}
            className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white hover:opacity-90 disabled:opacity-60 transition-all"
          >
            {mutation.isPending ? 'Guardando…' : 'Guardar'}
          </button>
        </div>
        {mutation.isError && (
          <p className="mt-2 text-center text-xs text-red-600">
            Error al guardar. Inténtalo de nuevo.
          </p>
        )}
      </div>
    </div>
  );
}

// ─── Table row ───────────────────────────────────────────────────────────────

interface TableRowProps {
  txn: Transaction;
  onEdit: (txn: Transaction) => void;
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
  isExpanded,
  onToggleExpanded,
  onTransferChanged,
}: TableRowProps) {
  // A transfer does not use its category, but gets it back if it is undone.
  const transfer = activeTransfer(txn);
  const isCredit = txn.credit_debit_indicator === 'CRDT';
  const label =
    txn.description ?? txn.creditor_name ?? txn.debtor_name ?? 'Transacción';

  const formattedDate = formatDate(txn.date);

  const colours = getCategoryColours(transfer ? null : txn.category_name, isCredit);
  const accountDisplay = accountLabel({ iban: txn.account_iban, currency: txn.currency });
  const inEuros = convertedLabel(txn.currency, txn.amount_eur, 'EUR');
  const confidenceLabel =
    txn.confidence_score != null ? `${Math.round(txn.confidence_score * 100)}%` : '—';
  const suggestionLabel = txn.suggested_category_name
    ? `${txn.suggested_category_name}${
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
            <div
              className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${
                isCredit ? INCOME_COLOURS.iconBg : colours.iconBg
              }`}
            >
              {isCredit
                ? <TrendingUp size={15} className={INCOME_COLOURS.iconColor} />
                : renderCategoryIcon(transfer ? null : txn.category_icon, colours.iconColor)}
            </div>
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
          {transfer ? (
            <TransferBadge transfer={transfer} />
          ) : txn.category ? (
            <span onClick={(event) => event.stopPropagation()}>
              <CategoryBadge
                name={txn.category.name}
                color={txn.category.color}
                confidence={txn.confidence_score}
                method={txn.categorization_method}
                onClick={() => onEdit(txn)}
              />
            </span>
          ) : txn.category_name ? (
            // Fallback: name string without color object (shouldn't happen with new backend)
            <span className="inline-block rounded-full bg-[#f3f4f3] px-3 py-1 text-xs font-semibold text-[#5d605f]">
              {txn.category_name}
            </span>
          ) : txn.suggested_category ? (
            <span onClick={(event) => event.stopPropagation()}>
              <CategoryBadge
                name={`Sugerida: ${txn.suggested_category.name}`}
                color={txn.suggested_category.color}
                confidence={txn.suggested_confidence_score}
                method={txn.suggested_categorization_method}
                onClick={() => onEdit(txn)}
              />
            </span>
          ) : txn.suggested_category_name ? (
            <button
              onClick={(event) => {
                event.stopPropagation();
                onEdit(txn);
              }}
              className="inline-block rounded-full border border-dashed border-[#0060ad]/40 bg-[#e8f0f8] px-3 py-1 text-xs font-semibold text-[#0060ad]"
            >
              Sugerida: {txn.suggested_category_name}
            </button>
          ) : (
            <button
              onClick={(event) => {
                event.stopPropagation();
                onEdit(txn);
              }}
              className="text-xs text-[#5d605f] hover:text-[#0060ad] transition-colors"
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
          className={`whitespace-nowrap py-4 px-4 text-right text-sm font-bold tabular-nums ${
            isCredit ? 'text-[#1a6b3c]' : 'text-red-500'
          }`}
        >
          <MovementAmount transaction={txn} />
        </td>

        {/* Actions */}
        <td className="py-4 pl-4 pr-6 text-right">
          <div className="flex justify-end gap-2">
            {!transfer && (
              <button
                onClick={(event) => {
                  event.stopPropagation();
                  onEdit(txn);
                }}
                title="Editar categoría"
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#f3f4f3] px-3 py-1.5 text-xs font-medium text-[#5d605f] opacity-0 group-hover:opacity-100 hover:bg-[#edeeed] hover:text-[#303333] transition-all"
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
                {/* The table is wider than a phone: this part fits in what is seen. */}
                <div className="mt-3 max-w-[min(32rem,calc(100vw-8.5rem))] space-y-3">
                  <TransferDetails transaction={txn} onDone={onTransferChanged} />
                  <TransactionRecurringAction
                    transaction={txn}
                    onDone={onTransferChanged}
                  />
                </div>
                <dl className="mt-4 grid gap-x-8 gap-y-4 sm:grid-cols-2 lg:grid-cols-4">
                  <DetailItem label="Descripción completa" value={txn.description} />
                  <DetailItem label="Acreedor" value={txn.creditor_name} />
                  <DetailItem label="Deudor" value={txn.debtor_name} />
                  <DetailItem label="IBAN" value={txn.account_iban} />
                  <DetailItem label="Fecha operación" value={formatDate(txn.date)} />
                  <DetailItem label="Fecha valor" value={formatDate(txn.value_date)} />
                  <DetailItem label="Estado" value={formatTransactionStatus(txn.status)} />
                  <DetailItem
                    label="Tipo"
                    value={isCredit ? 'Ingreso (CRDT)' : 'Cargo (DBIT)'}
                  />
                  <DetailItem label="Categoría" value={transfer ? 'Traspaso' : (txn.category_name ?? 'Sin categoría')} />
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
                  {inEuros && <DetailItem label="Importe en euros" value={inEuros} />}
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

/**
 * Opens a view of the movements. Every one has its own address, so that going back,
 * reloading and links from other pages work. Unlike router.push, it asks the server
 * for nothing.
 */
function openView(filters: TransactionFilters) {
  const href = transactionsHref(filters);
  const { pathname, search } = window.location;
  if (href !== pathname + search) window.history.pushState(null, '', href);
}

export default function TransactionsPage() {
  const { user } = useAuth();
  const searchParams = useSearchParams();

  // URL-safe filters come from the address; free-text search stays in memory (T3.2)
  // so private queries never appear in browser history or server access logs.
  const urlFilters = readTransactionFilters(searchParams);
  const { page, accountId } = urlFilters;
  const [appliedSearch, setAppliedSearch] = useState('');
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
  const [editingTxn, setEditingTxn] = useState<Transaction | null>(null);
  const [expandedTxnId, setExpandedTxnId] = useState<string | null>(null);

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

  const visibleSuggestionIds =
    data?.transactions
      .filter(
        (txn) => !txn.category_id && txn.suggested_category_id && !activeTransfer(txn),
      )
      .map((txn) => txn.id) ?? [];

  const acceptSuggestionsMutation = useAcceptSuggestions();

  // ── Handlers ───────────────────────────────────────────────────────────────

  function handleApply(e: React.FormEvent) {
    e.preventDefault();
    setAppliedSearch(draft.search.trim());
    openView({ ...draft, search: undefined, accountId, page: 1 });
  }

  function handleClearFilters() {
    setAppliedSearch('');
    setDraft(draftOf({}));
    openView({ accountId });
  }

  const hasActiveFilters = Object.values(applied).some(Boolean);

  function emptyMessage(): string {
    if (accountGone) return 'Esta cuenta ya no está conectada.';
    if (pageGone) return 'Esta página ya no tiene movimientos.';
    if (hasActiveFilters) return 'No se encontraron transacciones con los filtros actuales.';
    if (accountId) return 'Esta cuenta aún no tiene movimientos.';
    return 'Aún no hay transacciones. Conecta un banco para empezar.';
  }

  function handleCategorySaved() {
    setToast({ message: 'Categoría actualizada', type: 'success' });
  }

  function handleAcceptSuggestions() {
    acceptSuggestionsMutation.mutate(visibleSuggestionIds, {
      onSuccess: (summary) => {
        setToast({
          message: `${summary.accepted} sugerencias aceptadas`,
          type: 'success',
        });
      },
      onError: () => {
        setToast({
          message: 'No se pudieron aceptar las sugerencias',
          type: 'error',
        });
      },
    });
  }

  function handleToggleExpanded(txnId: string) {
    setExpandedTxnId((current) => (current === txnId ? null : txnId));
  }

  // ── Render ─────────────────────────────────────────────────────────────────

  return (
    <>
      {/* Toast notification */}
      {toast && <Toast toast={toast} onDismiss={() => setToast(null)} />}

      {/* Category edit modal */}
      {editingTxn && categories && (
        <CategoryModal
          transaction={editingTxn}
          categories={categories}
          onClose={() => setEditingTxn(null)}
          onSaved={handleCategorySaved}
        />
      )}

      <div className="space-y-6">
        {/* Page header */}
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1">
            {account ? (
              <AccountHeader account={account} mainCurrency={user?.currency ?? 'EUR'} />
            ) : accountId && accountsLoading ? (
              <div className="h-[4.25rem] w-64 animate-pulse rounded-2xl bg-[#f3f4f3]" />
            ) : (
              <div>
                <h1 className="text-3xl font-extrabold tracking-tight text-[#303333]">
                  Historial de Transacciones
                </h1>
                <p className="mt-1 text-sm text-[#5d605f]">
                  Gestiona y revisa todos tus movimientos financieros en un solo lugar.
                </p>
              </div>
            )}
          </div>
          <Link
            href="/recurring"
            className="inline-flex items-center gap-1.5 rounded-xl bg-white px-3.5 py-2 text-xs font-bold text-[#0060ad] shadow-card transition-colors hover:bg-[#e8f0f8]"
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
            onSelect={(id) => openView({ ...filters, accountId: id, page: 1 })}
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
                <option value="uncategorized">Sin categoría</option>
                <option value={TRANSFERS_FILTER}>Traspasos</option>
                {(categories ?? []).map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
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

        {!isError && !isPlaceholderData && visibleSuggestionIds.length > 0 && (
          <div className="flex flex-col gap-3 rounded-2xl border border-dashed border-[#0060ad]/25 bg-[#e8f0f8] p-4 shadow-sm sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-sm font-bold text-[#303333]">
                Hay {visibleSuggestionIds.length} sugerencias visibles listas para revisar
              </p>
              <p className="mt-0.5 text-xs text-[#5d605f]">
                Al aceptarlas se guardan como correcciones y aprenden para próximos movimientos.
              </p>
            </div>
            <button
              type="button"
              onClick={handleAcceptSuggestions}
              disabled={acceptSuggestionsMutation.isPending}
              className="rounded-xl bg-[#0060ad] px-4 py-2.5 text-sm font-bold text-white transition-all hover:opacity-90 disabled:opacity-60"
            >
              {acceptSuggestionsMutation.isPending
                ? 'Aceptando...'
                : 'Aceptar sugerencias visibles'}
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
                          {emptyMessage()}
                        </p>
                        {(accountGone || pageGone) && (
                          <button
                            type="button"
                            onClick={() => openView({ ...filters, accountId: account?.id, page: 1 })}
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
                        onEdit={setEditingTxn}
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
                onPage={(next) => openView({ ...filters, page: next })}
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
