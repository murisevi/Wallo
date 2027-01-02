/**
 * Every query of the app: its key, its request and how long its answer stays fresh.
 * Hooks and prefetching share these options, so that both use the same cache entry.
 */
import { keepPreviousData, queryOptions } from '@tanstack/react-query';
import {
  api,
  authApi,
  bankingApi,
  budgetApi,
  categoryApi,
  goalsApi,
  investmentsApi,
  recurringApi,
  transfersApi,
  type RecurringListParams,
} from '@/lib/api';
import { isServerSyncing } from '@/lib/bank-status';
import { isInvestmentSyncRunning } from '@/lib/investment-sync';
import { closuresPollDelay } from '@/lib/bank-closures';
import { filterParams, type TransactionFilters } from '@/lib/transaction-filters';
import type { BankInstitution, ConnectedAccount, Dashboard, TransactionList } from '@/types';
import type { GoalStatus } from '@/types/goals';
import type { InvestmentPeriod } from '@/types/investments';
import type { CashflowResponse, PeriodEnum, ReportsOverviewResponse } from '@/types/reports';
import type { BankConnection, UserProfile } from '@/types/settings';

const MINUTE_MS = 60_000;

function transactionParams(filters: TransactionFilters): string {
  const { page = 1, pageSize = 20 } = filters;
  const params = filterParams(filters);
  params.set('page', String(page));
  params.set('page_size', String(pageSize));
  return params.toString();
}

const BANK_SYNC_POLL_MS = 5_000;
const SYNC_POLL_MS = 3_000;
/** The user has nothing else to look at until the first report arrives. */
const FIRST_SYNC_POLL_MS = 1_500;

export const queries = {
  // ─── Accounts and transactions ─────────────────────────────────────────────

  dashboard: () =>
    queryOptions({
      queryKey: ['dashboard'],
      queryFn: ({ signal }) => api.get<Dashboard>('/dashboard/', { signal }),
    }),

  accounts: () =>
    queryOptions({
      queryKey: ['accounts'],
      queryFn: ({ signal }) => api.get<ConnectedAccount[]>('/banking/accounts', { signal }),
      staleTime: 5 * MINUTE_MS,
    }),

  transactions: (filters: TransactionFilters = {}) => {
    const trimmedSearch = filters.search?.trim() ?? '';
    const params = transactionParams({ ...filters, search: undefined });
    const body = trimmedSearch
      ? {
          page: filters.page ?? 1,
          page_size: filters.pageSize ?? 20,
          account_id: filters.accountId || null,
          search: trimmedSearch,
          date_from: filters.dateFrom || null,
          date_to: filters.dateTo || null,
          category_id: filters.categoryId || null,
          counts_as: filters.countsAs || null,
          merchant_of: filters.merchantOf || null,
        }
      : null;
    const cacheKey = body ? `search:${JSON.stringify(body)}` : params;
    return queryOptions({
      queryKey: ['transactions', cacheKey],
      queryFn: ({ signal }) =>
        body
          ? api.post<TransactionList>('/transactions/search', body, { signal })
          : api.get<TransactionList>(`/transactions/?${params}`, { signal }),
      staleTime: MINUTE_MS,
      placeholderData: keepPreviousData,
    });
  },

  /** Under "transactions", because the same changes make them out of date. */
  transferCandidates: (transactionId: string) =>
    queryOptions({
      queryKey: ['transactions', 'candidates', transactionId],
      queryFn: ({ signal }) => transfersApi.getCandidates(transactionId, { signal }),
    }),

  /** Under "transactions", for the same reason. */
  unconfirmedMerchants: () =>
    queryOptions({
      queryKey: ['transactions', 'unconfirmed'],
      queryFn: ({ signal }) => categoryApi.getUnconfirmed({ signal }),
      staleTime: MINUTE_MS,
    }),

  categories: () =>
    queryOptions({
      queryKey: ['categories'],
      queryFn: ({ signal }) => categoryApi.getCategories({ signal }),
      staleTime: 10 * MINUTE_MS,
    }),

  recurringList: (params: RecurringListParams = {}) =>
    queryOptions({
      queryKey: ['recurring-charges', 'list', params],
      queryFn: ({ signal }) => recurringApi.list(params, { signal }),
    }),

  recurringPayments: (year: number, month: number) =>
    queryOptions({
      queryKey: ['recurring-charges', 'payments', year, month],
      queryFn: ({ signal }) => recurringApi.payments(year, month, { signal }),
    }),

  recurringDetail: (id: string) =>
    queryOptions({
      queryKey: ['recurring-charges', 'detail', id],
      queryFn: ({ signal }) => recurringApi.detail(id, { signal }),
    }),

  recurringColdStartHints: () =>
    queryOptions({
      queryKey: ['recurring-charges', 'cold-start-hints'],
      queryFn: ({ signal }) => recurringApi.coldStartHints({ signal }),
      staleTime: 2 * MINUTE_MS,
    }),

  // ─── Budgets and goals ─────────────────────────────────────────────────────

  budgets: (month: number, year: number) =>
    queryOptions({
      queryKey: ['budgets', month, year],
      queryFn: ({ signal }) => budgetApi.getSummary(month, year, { signal }),
      placeholderData: keepPreviousData,
    }),

  budgetCategories: () =>
    queryOptions({
      queryKey: ['budget-categories'],
      queryFn: ({ signal }) => budgetApi.getCategories({ signal }),
      staleTime: 5 * MINUTE_MS,
    }),

  budgetCopySource: (month: number, year: number) =>
    queryOptions({
      queryKey: ['budget-copy-source', month, year],
      queryFn: ({ signal }) => budgetApi.getCopySource(month, year, { signal }),
    }),

  goals: (status: GoalStatus | 'all' = 'all') =>
    queryOptions({
      queryKey: ['goals', status],
      queryFn: ({ signal }) => goalsApi.list(status, { signal }),
      staleTime: MINUTE_MS,
    }),

  goal: (id: string) =>
    queryOptions({
      queryKey: ['goals', id],
      queryFn: ({ signal }) => goalsApi.get(id, { signal }),
      staleTime: MINUTE_MS,
    }),

  goalContributions: (id: string) =>
    queryOptions({
      queryKey: ['goals', id, 'contributions'],
      queryFn: ({ signal }) => goalsApi.getContributions(id, { signal }),
      staleTime: MINUTE_MS,
    }),

  // ─── Reports ───────────────────────────────────────────────────────────────

  reportsOverview: (period: PeriodEnum, date: string) =>
    queryOptions({
      queryKey: ['reports', 'overview', period, date],
      queryFn: ({ signal }) =>
        api.get<ReportsOverviewResponse>(`/reports/overview?period=${period}&date=${date}`, {
          signal,
        }),
      placeholderData: keepPreviousData,
    }),

  cashflow: (period: PeriodEnum, date: string) =>
    queryOptions({
      queryKey: ['reports', 'cashflow', period, date],
      queryFn: ({ signal }) =>
        api.get<CashflowResponse>(`/reports/cashflow?period=${period}&date=${date}`, { signal }),
      placeholderData: keepPreviousData,
    }),

  // ─── Access ────────────────────────────────────────────────────────────────

  registration: () =>
    queryOptions({
      queryKey: ['registration'],
      queryFn: ({ signal }) => authApi.status({ signal }),
    }),

  // ─── Settings ──────────────────────────────────────────────────────────────

  profile: () =>
    queryOptions({
      queryKey: ['profile'],
      queryFn: ({ signal }) => api.get<UserProfile>('/auth/profile', { signal }),
    }),

  connections: () =>
    queryOptions({
      queryKey: ['connections'],
      queryFn: ({ signal }) => api.get<BankConnection[]>('/banking/connections', { signal }),
    }),

  /** Follow from every page what the server downloads, whoever asked for it. */
  runningBankSync: () =>
    queryOptions({
      ...queries.connections(),
      enabled: ({ state: { data, isInvalidated } }) => isInvalidated || isServerSyncing(data),
      refetchInterval: ({ state: { data } }) => (isServerSyncing(data) ? BANK_SYNC_POLL_MS : false),
    }),

  /** Also the disconnected ones whose history can still be downloaded. */
  allConnections: () =>
    queryOptions({
      queryKey: ['connections', 'with-disconnected'],
      queryFn: ({ signal }) =>
        api.get<BankConnection[]>('/banking/connections?include_disconnected=true', { signal }),
    }),

  closures: () =>
    queryOptions({
      queryKey: ['closures'],
      queryFn: ({ signal }) => bankingApi.listClosures({ signal }),
      refetchInterval: ({ state }) => closuresPollDelay(state.data),
    }),

  sessions: () =>
    queryOptions({
      queryKey: ['sessions'],
      queryFn: ({ signal }) => authApi.listSessions({ signal }),
    }),

  institutions: (country: string) => {
    const normalized = country.trim().toUpperCase() || 'ES';
    return queryOptions({
      queryKey: ['institutions', normalized],
      queryFn: ({ signal }) =>
        api.get<BankInstitution[]>(`/banking/institutions?country=${normalized}`, { signal }),
      staleTime: 5 * MINUTE_MS,
    });
  },

  // ─── Investments ───────────────────────────────────────────────────────────

  investmentConnection: () =>
    queryOptions({
      queryKey: ['investments', 'connection'],
      queryFn: ({ signal }) => investmentsApi.getConnection({ signal }),
    }),

  /**
   * Follow a running update from every page. An explicit invalidation also needs one
   * check: a late answer may have started a job after the user left Investments.
   */
  runningInvestmentSync: () =>
    queryOptions({
      ...queries.investmentConnection(),
      enabled: ({ state: { data, isInvalidated } }) =>
        isInvalidated || isInvestmentSyncRunning(data),
      refetchInterval: ({ state: { data } }) => {
        if (!isInvestmentSyncRunning(data)) return false;
        return data?.last_report_date ? SYNC_POLL_MS : FIRST_SYNC_POLL_MS;
      },
    }),

  investmentOverview: (period: InvestmentPeriod) =>
    queryOptions({
      queryKey: ['investments', 'overview', period],
      queryFn: ({ signal }) => investmentsApi.getOverview(period, { signal }),
      staleTime: MINUTE_MS,
      placeholderData: keepPreviousData,
    }),

  investmentPerformance: (period: InvestmentPeriod) =>
    queryOptions({
      queryKey: ['investments', 'performance', period],
      queryFn: ({ signal }) => investmentsApi.getPerformance(period, { signal }),
      staleTime: MINUTE_MS,
      placeholderData: keepPreviousData,
    }),

  investmentPortfolio: () =>
    queryOptions({
      queryKey: ['investments', 'portfolio'],
      queryFn: ({ signal }) => investmentsApi.getPortfolio({ signal }),
      staleTime: MINUTE_MS,
    }),

  investmentCashflows: () =>
    queryOptions({
      queryKey: ['investments', 'cashflows'],
      queryFn: ({ signal }) => investmentsApi.getCashflows({ signal }),
      staleTime: MINUTE_MS,
    }),

  investmentActivity: (page: number, pageSize: number) =>
    queryOptions({
      queryKey: ['investments', 'activity', page, pageSize],
      queryFn: ({ signal }) => investmentsApi.getActivity(page, pageSize, { signal }),
      staleTime: MINUTE_MS,
      placeholderData: keepPreviousData,
    }),

  investmentInsights: () =>
    queryOptions({
      queryKey: ['investments', 'insights'],
      queryFn: ({ signal }) => investmentsApi.getInsights({ signal }),
      staleTime: MINUTE_MS,
    }),
};
