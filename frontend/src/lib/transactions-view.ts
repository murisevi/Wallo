/**
 * Filter transitions, empty-state copy, per-entry history memory and focus helpers
 * for the Transactions page.
 *
 * Only an opaque per-load string key (`walloView`) goes into `history.state`, and whether
 * the entry is the one of a sheet (`walloSheet`);
 * private search text and shop names stay strictly in JS memory for the current
 * session and page load (T3.2).
 */
import { isCountsAs, transactionsHref, type TransactionFilters } from '@/lib/transaction-filters';

export interface FilterDraft {
  search: string;
  categoryId: string;
  countsAs?: string;
  dateFrom: string;
  dateTo: string;
}

/**
 * Apply the filter bar to the current view.
 * Keeps `merchantOf` while the category stays unchanged; picking another category
 * exits the shop view.
 */
export function applyTransactionFilters(
  current: TransactionFilters,
  draft: FilterDraft,
): TransactionFilters {
  const nextCountsAs = isCountsAs(draft.countsAs) ? draft.countsAs : undefined;
  const keepMerchant =
    current.merchantOf &&
    draft.categoryId === (current.categoryId ?? '') &&
    nextCountsAs === current.countsAs
      ? current.merchantOf
      : undefined;
  return {
    accountId: current.accountId,
    categoryId: draft.categoryId || undefined,
    countsAs: nextCountsAs,
    dateFrom: draft.dateFrom || undefined,
    dateTo: draft.dateTo || undefined,
    merchantOf: keepMerchant,
    search: draft.search.trim() || undefined,
    page: 1,
  };
}

/** Empty-list message, distinguishing a settled shop from narrowing filters. */
export function emptyTransactionsMessage({
  accountGone,
  pageGone,
  filters,
}: {
  accountGone: boolean;
  pageGone: boolean;
  filters: TransactionFilters;
}): string {
  if (accountGone) return 'Esta cuenta ya no está conectada.';
  if (pageGone) return 'Esta página ya no tiene movimientos.';
  const narrowed = Boolean(
    filters.accountId || filters.search || filters.countsAs || filters.dateFrom || filters.dateTo,
  );
  if (filters.merchantOf && filters.categoryId === 'uncategorized' && !narrowed) {
    return 'Este comercio ya no tiene movimientos sin categoría.';
  }
  if (
    filters.search ||
    filters.categoryId ||
    filters.countsAs ||
    filters.dateFrom ||
    filters.dateTo
  ) {
    return 'No se encontraron transacciones con los filtros actuales.';
  }
  if (filters.accountId) return 'Esta cuenta aún no tiene movimientos.';
  return 'Aún no hay transacciones. Conecta un banco para empezar.';
}

/** What is open over the page on a phone. */
export type Sheet =
  | 'filters'
  | 'unconfirmed'
  | 'new-budget'
  | 'edit-budgets'
  | { movement: string };

export interface ViewMemory {
  /** On a phone, this entry is only for that sheet: going back closes it. */
  sheet?: Sheet;
  /** The entry before this shop is the sheet that it was opened from. */
  cameFromSheet?: boolean;
  /** Private free-text search (memory only, T3.2). */
  search?: string;
  /** Row expanded in this entry (`undefined` means default: `merchantOf ?? null`). */
  expandedTxnId?: string | null;
  /** Scroll position to restore when returning to this entry. */
  scrollY?: number;
  /** Shop button in "Por confirmar" to focus when returning to this entry. */
  focusShopId?: string;
  /** Opened shop's name (memory only, never in URL or history.state). */
  shopName?: string;
  /** Scroll position of the full list where the shop was opened from. */
  returnScrollY?: number;
  /** Shop button id to focus when leaving this shop via "Volver a todos". */
  returnShopId?: string;
}

export interface HistoryLikeWindow {
  location: { pathname: string; search: string };
  history: {
    state: unknown;
    pushState: (data: unknown, unused: string, url?: string | URL | null) => void;
    replaceState: (data: unknown, unused: string, url?: string | URL | null) => void;
    back?: () => void;
  };
}

/** Opaque per-load token that works over plain HTTP as well as HTTPS (no randomUUID). */
function randomLoadId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function readViewKey(state: unknown): string | undefined {
  if (typeof state !== 'object' || state === null) return undefined;
  const key = (state as { walloView?: unknown }).walloView;
  return typeof key === 'string' && key.length > 0 ? key : undefined;
}

/** Whether the entry is the one of a sheet, also when what it showed is forgotten. */
function isOfSheet(state: unknown): boolean {
  return typeof state === 'object' && state !== null && 'walloSheet' in state;
}

export function createViewHistory() {
  let prefix = `${randomLoadId()}:`;
  let nextId = 1;
  const entries = new Map<string, ViewMemory>();

  function ownKey(state: unknown): string | undefined {
    const key = readViewKey(state);
    return key && key.startsWith(prefix) ? key : undefined;
  }

  function ensureKey(win: HistoryLikeWindow): string {
    const existing = ownKey(win.history.state);
    if (existing !== undefined) return existing;
    const key = `${prefix}${nextId++}`;
    const currentHref = win.location.pathname + win.location.search;
    win.history.replaceState({ walloView: key }, '', currentHref);
    return key;
  }

  return {
    readKey: ownKey,

    get(key: string | undefined): ViewMemory | undefined {
      return key !== undefined && key.startsWith(prefix) ? entries.get(key) : undefined;
    },

    /** Drop every saved search, shop name and scroll position (on session change or logout). */
    clear(): void {
      entries.clear();
      prefix = `${randomLoadId()}:`;
      nextId = 1;
    },

    patchCurrent(win: HistoryLikeWindow, partial: Partial<ViewMemory>): string {
      const key = ensureKey(win);
      entries.set(key, { ...entries.get(key), ...partial });
      return key;
    },

    /**
     * Open a sheet as one more step, with the address of the list, so that going back closes
     * it. Next does not draw the page again for that: whoever calls it has to.
     */
    openSheet(win: HistoryLikeWindow, sheet: Sheet): void {
      const currentKey = ensureKey(win);
      const current = entries.get(currentKey);
      // The one that is closing is still there until the browser has gone back.
      if (current?.sheet) return;
      const key = `${prefix}${nextId++}`;
      const expandedTxnId = typeof sheet === 'object' ? sheet.movement : null;
      entries.set(key, { ...current, sheet, expandedTxnId, cameFromSheet: false });
      win.history.pushState(
        { walloView: key, walloSheet: true },
        '',
        win.location.pathname + win.location.search,
      );
    },

    /** Close it from the page, as going back does. */
    closeSheet(win: HistoryLikeWindow): void {
      if (this.get(ownKey(win.history.state))?.sheet) win.history.back?.();
    },

    /** After a reload, what the sheet showed is forgotten: leave its step, which is empty. */
    leaveForgottenSheet(win: HistoryLikeWindow): void {
      const { state } = win.history;
      if (!isOfSheet(state) || this.get(ownKey(state))) return;
      win.history.replaceState({}, '', win.location.pathname + win.location.search);
      win.history.back?.();
    },

    /**
     * Take the place of the current entry, which keeps what it remembers but its sheet. For
     * what is not worth a step back: more of the same list, or the filters of a sheet.
     */
    replace(win: HistoryLikeWindow, filters: TransactionFilters): void {
      const key = ensureKey(win);
      entries.set(key, { ...entries.get(key), sheet: undefined });
      win.history.replaceState({ walloView: key }, '', transactionsHref(filters));
    },

    /**
     * Navigate to `filters` and associate `nextMemory` with the destination entry.
     * Stamps the departing entry first so Back/Forward can restore it.
     */
    navigate(
      win: HistoryLikeWindow,
      filters: TransactionFilters,
      nextMemory: ViewMemory,
      departingPatch?: Partial<ViewMemory>,
    ): { pushed: boolean; key: string } {
      const currentKey = ensureKey(win);
      if (departingPatch) {
        entries.set(currentKey, { ...entries.get(currentKey), ...departingPatch });
      }
      const href = transactionsHref(filters);
      const currentHref = win.location.pathname + win.location.search;
      if (href === currentHref) {
        entries.set(currentKey, { ...entries.get(currentKey), ...nextMemory });
        return { pushed: false, key: currentKey };
      }
      const nextKey = `${prefix}${nextId++}`;
      entries.set(nextKey, nextMemory);
      win.history.pushState({ walloView: nextKey }, '', href);
      return { pushed: true, key: nextKey };
    },

    resolve(state: unknown, merchantOf: string | undefined) {
      const key = ownKey(state);
      const saved = key !== undefined ? entries.get(key) : undefined;
      return {
        key,
        search: saved?.search ?? '',
        expandedTxnId:
          saved?.expandedTxnId !== undefined ? saved.expandedTxnId : (merchantOf ?? null),
        shopName: saved?.shopName,
        scrollY: saved?.scrollY,
        focusShopId: saved?.focusShopId,
        returnScrollY: saved?.returnScrollY,
        returnShopId: saved?.returnShopId,
        sheet: saved?.sheet,
        cameFromSheet: saved?.cameFromSheet ?? false,
      };
    },
  };
}

/** Shared per-tab history memory for Transactions, cleared whenever the session changes. */
export const transactionsViewHistory = createViewHistory();

export function clearTransactionViewHistory(): void {
  transactionsViewHistory.clear();
}

export interface FocusableElement {
  focus: (options?: { preventScroll?: boolean }) => void;
  dataset?: { unconfirmedShop?: string };
}

export interface FocusRoot {
  querySelector: (selector: string) => FocusableElement | null;
  querySelectorAll: (selector: string) => Iterable<FocusableElement>;
}

/**
 * Restore focus after leaving a shop view: first to the origin shop button,
 * then to the "Por confirmar" heading if the shop was already settled, and
 * finally to the page heading if the whole section is gone.
 */
export function restoreReturnFocus({
  root,
  shopId,
  fallbackHeading,
}: {
  root: FocusRoot;
  shopId: string | undefined;
  fallbackHeading: FocusableElement | null;
}): 'shop' | 'section' | 'page' | null {
  if (shopId) {
    for (const candidate of root.querySelectorAll('[data-unconfirmed-shop]')) {
      if (candidate.dataset?.unconfirmedShop === shopId) {
        candidate.focus({ preventScroll: true });
        return 'shop';
      }
    }
  }
  const sectionHeading = root.querySelector('#unconfirmed-title');
  if (sectionHeading) {
    sectionHeading.focus({ preventScroll: true });
    return 'section';
  }
  if (fallbackHeading) {
    fallbackHeading.focus({ preventScroll: true });
    return 'page';
  }
  return null;
}
