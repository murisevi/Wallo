/** The filters of the movements, which live in the address of their page. */

export interface TransactionFilters {
  page?: number;
  pageSize?: number;
  accountId?: string;
  search?: string;
  dateFrom?: string;
  dateTo?: string;
  categoryId?: string; // UUID, "uncategorized" or "transfers"
  /** Only the movements of the same shop as this one. Its name never goes in the address. */
  merchantOf?: string;
}

/** What is waiting for a category in the shop of that movement. */
export function unconfirmedOf(transactionId: string): TransactionFilters {
  return { categoryId: 'uncategorized', merchantOf: transactionId };
}

/** The address of the page and the API give each URL-safe filter the same name.
 *  Free-text `search` is intentionally excluded (T3.2) so private queries never
 *  appear in browser URLs, history, or access logs. */
const PARAMS = [
  ['accountId', 'account_id'],
  ['categoryId', 'category_id'],
  ['dateFrom', 'date_from'],
  ['dateTo', 'date_to'],
  ['merchantOf', 'merchant_of'],
] as const;

/** Only the filters in use, without the page. */
export function filterParams(filters: TransactionFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [field, name] of PARAMS) {
    const value = filters[field];
    if (value) params.set(name, value);
  }
  return params;
}

export function readTransactionFilters(
  params: Pick<URLSearchParams, 'get'>,
): TransactionFilters & { page: number } {
  const page = Number(params.get('page'));
  const filters: TransactionFilters & { page: number } = {
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
  for (const [field, name] of PARAMS) {
    const value = params.get(name);
    if (value) filters[field] = value;
  }
  return filters;
}

/** The address of the page of movements with those filters. */
export function transactionsHref(filters: TransactionFilters): string {
  const params = filterParams(filters);
  if (filters.page && filters.page > 1) params.set('page', String(filters.page));
  const query = params.toString();
  return query ? `/transactions?${query}` : '/transactions';
}
