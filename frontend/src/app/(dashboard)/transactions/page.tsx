'use client';

import { useState, useEffect, useRef, useCallback } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Calendar, ChevronLeft, Repeat, Search, SlidersHorizontal } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { useCategories } from '@/hooks/useCategories';
import { useAccounts } from '@/hooks/useAccounts';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useSheetSteps } from '@/hooks/useSheetSteps';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { whenUnguarded } from '@/lib/back-guard';
import { categoryLabel, NO_CATEGORY_LABEL, UNCATEGORIZED } from '@/lib/categories';
import { queries } from '@/lib/queries';
import { categorySavedLabel } from '@/lib/suggestions';
import {
  countsAsLabel,
  rangeLabel,
  readTransactionFilters,
  transactionsHref,
  unconfirmedOf,
  type TransactionFilters,
} from '@/lib/transaction-filters';
import {
  applyTransactionFilters,
  restoreReturnFocus,
  transactionsViewHistory as viewHistory,
  type FilterDraft,
  type ViewMemory,
} from '@/lib/transactions-view';
import { TRANSFERS_FILTER } from '@/lib/transfers';
import { useAuth } from '@/providers/auth-provider';
import { AccountBalance, AccountHeader } from '@/components/features/AccountHeader';
import { AccountTabs } from '@/components/features/AccountTabs';
import { CategoryDialog, type CategoryTarget } from '@/components/features/categories/CategoryDialog';
import { CategoryOptions } from '@/components/features/categories/CategoryOptions';
import { HeaderAction } from '@/components/features/mobile/MobileHeader';
import { FilterSheet } from '@/components/features/transactions/FilterSheet';
import { MovementList } from '@/components/features/transactions/MovementList';
import { TransactionTable } from '@/components/features/transactions/TransactionTable';
import { MovementSearch } from '@/components/features/transactions/MovementSearch';
import { MovementSheet } from '@/components/features/transactions/MovementSheet';
import { targetOf, targetOfShop } from '@/components/features/transactions/category-target';
import { UnconfirmedMerchants } from '@/components/features/UnconfirmedMerchants';
import { Toast } from '@/components/features/Toast';
import type { UnconfirmedMerchant } from '@/types/categories';

// ─── Toast ───────────────────────────────────────────────────────────────────

interface ToastState {
  message: string;
  type: 'success' | 'error';
}

// ─── Page ─────────────────────────────────────────────────────────────────────

/** What the user has written in the filter bar, applied or not. */
function draftOf(filters: TransactionFilters) {
  return {
    search: filters.search ?? '',
    categoryId: filters.categoryId ?? '',
    countsAs: filters.countsAs ?? '',
    dateFrom: filters.dateFrom ?? '',
    dateTo: filters.dateTo ?? '',
  };
}

export default function TransactionsPage() {
  const { user } = useAuth();
  const { name, sentence } = useAmountText();
  const isPhone = useIsPhone();
  const searchParams = useSearchParams();

  // URL-safe filters come from the address; free-text search and per-entry selection
  // stay in JS memory (T3.2) keyed by an opaque per-load id in history.state.
  const urlFilters = readTransactionFilters(searchParams);
  const { page, accountId, merchantOf } = urlFilters;
  const urlKey = searchParams.toString();
  const { entry, openSheet, closeSheet } = useSheetSteps('/transactions', urlKey, merchantOf);
  const navKey = `${entry.key ?? ''}|${urlKey}`;

  const openMovement = useCallback((movement: string) => openSheet({ movement }), [openSheet]);
  const sheet = isPhone ? entry.sheet : undefined;
  // The step before this shop is the list of shops, open.
  const sheetBefore = isPhone && entry.cameFromSheet;

  // ── Editing modal ──────────────────────────────────────────────────────────
  const [editing, setEditing] = useState<CategoryTarget | null>(null);

  const [lastNavKey, setLastNavKey] = useState(navKey);
  const [appliedSearch, setAppliedSearch] = useState(entry.search);
  const [expandedTxnId, setExpandedTxnId] = useState<string | null>(entry.expandedTxnId);
  if (lastNavKey !== navKey) {
    setLastNavKey(navKey);
    setAppliedSearch(entry.search);
    setExpandedTxnId(entry.expandedTxnId);
    // Going back closes the sheet, and with it what was open over it.
    if (isPhone) setEditing(null);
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
    whenUnguarded(() => {
      viewHistory.navigate(
        window,
        unconfirmedOf(merchant.transaction_id),
        {
          expandedTxnId: merchant.transaction_id,
          shopName: merchant.name,
          returnScrollY: y,
          returnShopId: merchant.transaction_id,
          cameFromSheet: sheet === 'unconfirmed',
        },
        {
          scrollY: y,
          focusShopId: merchant.transaction_id,
          expandedTxnId,
        },
      );
    });
  }

  // ── Toast ──────────────────────────────────────────────────────────────────
  const [toast, setToast] = useState<ToastState | null>(null);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 3000);
    return () => clearTimeout(timer);
  }, [toast]);

  // ── Data ───────────────────────────────────────────────────────────────────
  const queryClient = useQueryClient();

  function prefetchView(view: TransactionFilters) {
    void queryClient.prefetchQuery(queries.transactions(view));
  }

  const { data: categories } = useCategories();
  const { data: accounts, isError: accountsFailed, refetch: refetchAccounts } = useAccounts();
  const account = accounts?.find((candidate) => candidate.id === accountId);
  const accountsLoading = !accounts && !accountsFailed;

  const isAccountGone = Boolean(accountId && accounts && !account);

  // ── Handlers ───────────────────────────────────────────────────────────────

  function handleApply(e: React.FormEvent) {
    e.preventDefault();
    apply(draft);
  }

  function apply(changed: FilterDraft) {
    const next = applyTransactionFilters(urlFilters, changed);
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

  /** From the sheet of filters, whose place in the history they take. */
  function applyFromSheet(next: TransactionFilters) {
    if (transactionsHref(next) === transactionsHref({ ...urlFilters, page: 1 })) {
      closeSheet({ force: true });
      return;
    }
    whenUnguarded(
      () => {
        viewHistory.replace(window, next);
        window.scrollTo({ top: 0 });
      },
      { force: true },
    );
  }

  /** Neither the account nor the shop nor the text: each has its own way to leave it. */
  const withoutFilters: TransactionFilters = merchantOf
    ? { accountId, merchantOf, categoryId: urlFilters.categoryId }
    : { accountId };

  function handleBackToAll() {
    if (sheetBefore) {
      window.history.back();
      return;
    }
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
  // What a phone says of the filters, which are not in sight.
  const categoryId = merchantOf ? undefined : urlFilters.categoryId;
  const chosen = categories?.find(({ id }) => id === categoryId);
  const categoryName =
    categoryId === UNCATEGORIZED
      ? NO_CATEGORY_LABEL
      : categoryId === TRANSFERS_FILTER
        ? 'Traspasos'
        : chosen
          ? sentence(categoryLabel(chosen))
          : categoryId && 'Una categoría';
  const countsAsText = urlFilters.countsAs ? countsAsLabel(urlFilters.countsAs) : undefined;
  const filterSummary = [categoryName, countsAsText, rangeLabel(urlFilters)]
    .filter(Boolean)
    .join(' · ');
  const openedShopLabel = entry.shopName
    ? name(entry.shopName, 'este comercio')
    : 'este comercio';

  function handleCategorySaved(changed: number) {
    setToast({ message: categorySavedLabel(changed), type: 'success' });
  }

  function handleToggleExpanded(txnId: string) {
    const next = expandedTxnId === txnId ? null : txnId;
    setExpandedTxnId(next);
    viewHistory.patchCurrent(window, { expandedTxnId: next });
  }

  /** More of the same list: going back leaves it, and not only its last page. */
  function handleMore(next: number) {
    viewHistory.replace(window, { ...urlFilters, page: next });
  }

  function handleReset() {
    navigateKeepingShop({ ...filters, accountId: account?.id, page: 1 });
  }

  function handleDone(message: string) {
    setToast({ message, type: 'success' });
  }

  function renderNotice(isInSheet: boolean) {
    return (
      toast && (
        <Toast
          message={toast.message}
          type={toast.type}
          onClose={() => setToast(null)}
          look="movements"
          isInSheet={isInSheet}
        />
      )
    );
  }

  // ── Render ─────────────────────────────────────────────────────────────────

  return (
    <>
      {!sheet && renderNotice(false)}

      {editing && categories && (
        <CategoryDialog
          target={editing}
          categories={categories}
          onClose={() => setEditing(null)}
          onSaved={handleCategorySaved}
        />
      )}

      {isPhone && (
        <HeaderAction
          label={filterSummary ? 'Filtros, hay alguno puesto' : 'Filtros'}
          icon={SlidersHorizontal}
          isOn={Boolean(filterSummary)}
          onClick={() => openSheet('filters')}
        />
      )}
      {sheet === 'filters' && (
        <FilterSheet
          applied={applied}
          categories={categories ?? []}
          onApply={(changed) =>
            applyFromSheet(applyTransactionFilters(urlFilters, { ...changed, search: '' }))
          }
          onClear={() => applyFromSheet(withoutFilters)}
          onClose={closeSheet}
        />
      )}

      <div className="space-y-6 movil:space-y-3.5">
        {/* Page header */}
        {isPhone ? (
          <>
            <h1 ref={pageHeading} tabIndex={-1} className="sr-only">
              Movimientos
            </h1>
            <MovementSearch
              applied={appliedSearch}
              onApply={(search) => apply({ ...applied, search })}
            />
          </>
        ) : (
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0 flex-1">
              {account ? (
                <AccountHeader account={account} mainCurrency={user?.currency ?? 'EUR'} />
              ) : accountId && accountsLoading ? (
                <div className="h-[4.25rem] w-64 animate-pulse rounded-2xl bg-[#f3f4f3]" />
              ) : (
                <div>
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
              className="inline-flex items-center gap-1.5 rounded-xl bg-white px-3.5 py-2 text-xs font-bold text-[#0060ad] shadow-card transition-colors hover:bg-[#e8f0f8]"
            >
              <Repeat size={14} />
              Recurrentes
            </Link>
          </div>
        )}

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

        {isPhone && account && (
          <AccountBalance account={account} mainCurrency={user?.currency ?? 'EUR'} />
        )}

        {isPhone && filterSummary && (
          <div className="flex items-center gap-3 rounded-2xl bg-[#e8f0f8] pl-3.5 text-[13px] text-[#303333]">
            <p className="min-w-0 flex-1 py-2 font-semibold break-words">{filterSummary}</p>
            <button
              type="button"
              aria-label="Quitar los filtros"
              onClick={() => navigateKeepingShop(withoutFilters)}
              className="min-h-11 shrink-0 px-3.5 text-sm font-bold text-[#0060ad]"
            >
              Quitar
            </button>
          </div>
        )}

        {/* ── To confirm ─────────────────────────────────────────────────── */}
        {/* About every account, so only in the first view of all of them. */}
        <UnconfirmedMerchants
          visible={!accountId && (isPhone || page === 1) && !hasActiveFilters && !merchantOf}
          onOpen={handleOpenShop}
          onChoose={(merchant) => setEditing(targetOfShop(merchant))}
          onDone={handleDone}
          onFailed={(message) => setToast({ message, type: 'error' })}
          sheet={
            isPhone
              ? {
                  isOpen: sheet === 'unconfirmed',
                  onOpen: () => openSheet('unconfirmed'),
                  onClose: closeSheet,
                  notice: renderNotice(true),
                }
              : undefined
          }
          onListReady={handleUnconfirmedReady}
        />

        {/* ── Filter bar ─────────────────────────────────────────────────── */}
        {!isPhone && (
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
                <label
                  htmlFor="filter-category"
                  className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]"
                >
                  Categoría
                </label>
                <select
                  id="filter-category"
                  value={draft.categoryId}
                  onChange={(e) => {
                    const categoryId = e.target.value;
                    setDraft({
                      ...draft,
                      categoryId,
                      ...(categoryId === TRANSFERS_FILTER ||
                      (categoryId && draft.countsAs === 'unassigned_refund')
                        ? { countsAs: '' }
                        : {}),
                    });
                  }}
                  className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-3 pr-8 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all appearance-none"
                >
                  <option value="">Todas</option>
                  <option value={UNCATEGORIZED}>{NO_CATEGORY_LABEL}</option>
                  <option value={TRANSFERS_FILTER}>Traspasos</option>
                  <CategoryOptions categories={categories ?? []} />
                </select>
              </div>

              {/* Counts as */}
              <div className="min-w-[160px]">
                <label
                  htmlFor="filter-counts-as"
                  className="mb-1.5 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]"
                >
                  Cuenta como
                </label>
                <select
                  id="filter-counts-as"
                  value={draft.countsAs}
                  onChange={(e) => {
                    const countsAs = e.target.value;
                    setDraft({
                      ...draft,
                      countsAs,
                      ...(countsAs === 'unassigned_refund' ? { categoryId: '' } : {}),
                    });
                  }}
                  className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-3 pr-8 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all appearance-none"
                >
                  <option value="">Todos</option>
                  <option value="expense">Solo gastos y devoluciones</option>
                  <option value="income">Solo ingresos</option>
                  <option value="unassigned_refund">Devoluciones sin asignar</option>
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
        )}

        {/* ── Active counts_as banner on computer ─────────────────────────── */}
        {!isPhone && urlFilters.countsAs && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[#e8f0f8] px-5 py-2.5 text-sm text-[#303333]">
            <span>
              Mostrando:{' '}
              <strong className="font-semibold">{countsAsLabel(urlFilters.countsAs)}</strong>
            </span>
            <button
              type="button"
              onClick={() => navigateKeepingShop({ ...filters, countsAs: undefined, page: 1 })}
              className="text-xs font-semibold text-[#0060ad] hover:underline"
            >
              Quitar filtro
            </button>
          </div>
        )}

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
              className="inline-flex items-center gap-1 whitespace-nowrap text-xs font-semibold text-[#0060ad] hover:underline movil:min-h-11 movil:text-sm"
            >
              <ChevronLeft size={14} />
              Volver a todos
            </button>
          </div>
        )}

        {/* ── Movements ───────────────────────────────────────────────────── */}
        {isPhone ? (
          <MovementList
            filters={filters}
            isAccountGone={isAccountGone}
            onOpen={openMovement}
            onMore={handleMore}
            openedId={typeof sheet === 'object' ? sheet.movement : undefined}
            onOpenedGone={closeSheet}
            renderOpened={(txn) => (
              <MovementSheet
                transaction={txn}
                bankName={accounts?.find(({ id }) => id === txn.account_id)?.bank_name}
                onEdit={() => setEditing(targetOf(txn))}
                onCategorySaved={handleCategorySaved}
                onDone={handleDone}
                onClose={closeSheet}
                notice={renderNotice(true)}
              />
            )}
            onReset={handleReset}
          />
        ) : (
          <TransactionTable
            filters={filters}
            isAccountGone={isAccountGone}
            expandedTxnId={expandedTxnId}
            onToggleExpanded={handleToggleExpanded}
            onEdit={(txn) => setEditing(targetOf(txn))}
            onDone={handleDone}
            onPage={(next) =>
              navigateKeepingShop(
                { ...filters, page: next },
                next === 1 ? (merchantOf ?? null) : null,
              )
            }
            onPageIntent={(next) => prefetchView({ ...filters, page: next })}
            onReset={handleReset}
          />
        )}

        {/* ── Footer ──────────────────────────────────────────────────────── */}
        <footer className="border-t border-[#f3f4f3] pt-6 pb-2 movil:hidden">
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
