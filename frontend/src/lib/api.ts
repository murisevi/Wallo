import type { Budget, BudgetCreate, BudgetSummary, BudgetUpdate, CopySource } from '@/types/budget';
import type {
  AcceptSuggestionsResponse,
  Category,
  CategoryCorrectionResponse,
  SeenSuggestion,
  UnconfirmedMerchant,
} from '@/types/categories';
import type {
  ContributionCreate,
  GoalContribution,
  GoalCreate,
  GoalStatus,
  GoalSummary,
  GoalUpdate,
  SavingsGoal,
} from '@/types/goals';
import type {
  ActivityPage,
  CashflowsResponse,
  Insight,
  InvestmentConnectionCreate,
  InvestmentConnectionResponse,
  InvestmentConnectionUpdate,
  InvestmentPeriod,
  OverviewResponse,
  PerformanceResponse,
  PortfolioResponse,
} from '@/types/investments';
import type {
  ColdStartHint,
  ConnectBankResponse,
  RecurringCharge,
  RecurringCreatePayload,
  RecurringDetail,
  RecurringDirection,
  RecurringListResponse,
  RecurringMergePayload,
  RecurringPayment,
  RecurringUpdatePayload,
  RegisterResponse,
  SavingsProduct,
  TokenResponse,
  Transfer,
  TransferHalf,
  User,
} from '@/types';
import type {
  BankConnection,
  BankSessionClosure,
  DisconnectBankResponse,
  UserSessionInfo,
} from '@/types/settings';
import { clearToken, getToken } from '@/lib/auth';

const BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000/api/v1';
const REVOKE_TIMEOUT_MS = 10_000;

/** Dispatched on `window` when the server rejects the token of the current session. */
export const UNAUTHORIZED_EVENT = 'wallo:unauthorized';

/** The server answered with an error. */
class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

/** The server did not answer: it says nothing about the session. */
class NetworkError extends Error {
  constructor(
    message = 'No se pudo conectar con el servidor. Comprueba tu conexión e inténtalo de nuevo.',
  ) {
    super(message);
    this.name = 'NetworkError';
  }
}

/** A change that was never sent, because there was no connection. */
class OfflineError extends NetworkError {
  constructor() {
    super('No hay conexión, así que no se ha enviado nada. Inténtalo de nuevo cuando vuelva.');
    this.name = 'OfflineError';
  }
}

/** The answer arrived after logging out or changing user, so it must not be used. */
class SessionChangedError extends Error {
  constructor() {
    super('La sesión ha cambiado.');
    this.name = 'SessionChangedError';
  }
}

/** The change may have been made although the browser has not been told so. */
export function mayHaveHappened(error: unknown): boolean {
  if (error instanceof OfflineError) return false;
  return error instanceof NetworkError || (error instanceof ApiError && error.status >= 500);
}

interface RequestOptions {
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  signal?: AbortSignal;
  /** Login and register: they send no token, and their 401 does not end a session. */
  anonymous?: boolean;
}

function errorMessage(body: unknown, fallback: string): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const msg = (detail[0] as { msg?: unknown } | undefined)?.msg;
    if (typeof msg === 'string') return msg;
  }
  return fallback;
}

async function request<T>(
  path: string,
  { method, body, signal, anonymous = false }: RequestOptions,
  read: (res: Response) => Promise<T>,
): Promise<T> {
  // Anonymous requests still belong to the session that initiated them.
  const token = getToken();
  const headers: Record<string, string> = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (!anonymous && token) headers['Authorization'] = `Bearer ${token}`;

  const assertSameSession = () => {
    if (getToken() !== token) throw new SessionChangedError();
  };

  // Known beforehand: it is not the same as a request that left and got no answer.
  if (method !== 'GET' && navigator.onLine === false) throw new OfflineError();

  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    assertSameSession();
    throw new NetworkError();
  }
  assertSameSession();

  if (!res.ok) {
    if (res.status === 401 && !anonymous) {
      // Only the first of several 401 answers gets here: the token is already gone
      // for the rest, so the session ends once.
      clearToken();
      window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT));
      throw new ApiError(401, 'Unauthorized');
    }
    const errorBody = await res.json().catch(() => null);
    assertSameSession();
    throw new ApiError(res.status, errorMessage(errorBody, res.statusText));
  }

  try {
    return await read(res);
  } finally {
    assertSameSession();
  }
}

function readJson<T>(res: Response): Promise<T> {
  return res.status === 204 ? Promise.resolve(undefined as T) : res.json();
}

/** `signal` cancels the request when the query that asked for it is no longer needed. */
interface GetOptions {
  signal?: AbortSignal;
}

export const api = {
  get<T>(path: string, { signal }: GetOptions = {}): Promise<T> {
    return request<T>(path, { method: 'GET', signal }, readJson);
  },

  post<T>(path: string, body?: unknown, { signal }: GetOptions = {}): Promise<T> {
    return request<T>(path, { method: 'POST', body, signal }, readJson);
  },

  put<T>(path: string, body?: unknown): Promise<T> {
    return request<T>(path, { method: 'PUT', body }, readJson);
  },

  patch<T>(path: string, body?: unknown): Promise<T> {
    return request<T>(path, { method: 'PATCH', body }, readJson);
  },

  delete<T>(path: string): Promise<T> {
    return request<T>(path, { method: 'DELETE' }, readJson);
  },

  getBlob(path: string): Promise<Blob> {
    return request(path, { method: 'GET' }, (res) => res.blob());
  },
};

// ─── Auth endpoints ──────────────────────────────────────────────────────────

export const authApi = {
  status({ signal }: GetOptions = {}): Promise<{ registration_open: boolean }> {
    return request<{ registration_open: boolean }>(
      '/auth/status',
      { method: 'GET', anonymous: true, signal },
      readJson,
    );
  },

  login(email: string, password: string): Promise<TokenResponse> {
    return request<TokenResponse>(
      '/auth/login',
      { method: 'POST', body: { email, password }, anonymous: true },
      readJson,
    );
  },

  register(data: { email: string; name: string; password: string }): Promise<RegisterResponse> {
    return request<RegisterResponse>(
      '/auth/register',
      { method: 'POST', body: data, anonymous: true },
      readJson,
    );
  },

  me(): Promise<User> {
    return api.get<User>('/auth/me');
  },

  /**
   * Revoke the session of `token`, which the browser has already forgotten. Says whether
   * the server confirmed it. It is asked only once: trying later would mean keeping a
   * credential that the user believes is gone.
   */
  async revoke(token: string): Promise<boolean> {
    try {
      const res = await fetch(`${BASE_URL}/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        // It has to arrive even if the user closes the tab next.
        keepalive: true,
        signal: AbortSignal.timeout(REVOKE_TIMEOUT_MS),
      });
      // 401: the server no longer accepted it.
      return res.ok || res.status === 401;
    } catch {
      return false;
    }
  },

  listSessions(options?: GetOptions): Promise<UserSessionInfo[]> {
    return api.get<UserSessionInfo[]>('/auth/sessions', options);
  },

  revokeSession(sessionId: string): Promise<void> {
    return api.delete<void>(`/auth/sessions/${sessionId}`);
  },

  revokeAllSessions(): Promise<{ revoked_count: number }> {
    return api.post<{ revoked_count: number }>('/auth/sessions/revoke-all');
  },

  changePassword(currentPassword: string, newPassword: string): Promise<TokenResponse> {
    return api.post<TokenResponse>('/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    });
  },
};

// ─── Banking endpoints ───────────────────────────────────────────────────────

export const bankingApi = {
  /** Start the authorisation of a new bank. The user goes to `url` and comes back with `state`. */
  connect(bankName: string, bankCountry: string): Promise<ConnectBankResponse> {
    return api.post<ConnectBankResponse>('/banking/connect', {
      bank_name: bankName,
      bank_country: bankCountry,
      operation: 'connect',
    });
  },

  /** Start the authorisation that extends the consent of one connection. */
  renew(
    connection: Pick<BankConnection, 'id' | 'bank_name' | 'bank_country'>,
  ): Promise<ConnectBankResponse> {
    return api.post<ConnectBankResponse>('/banking/connect', {
      bank_name: connection.bank_name,
      bank_country: connection.bank_country,
      operation: 'renew',
      source_connection_id: connection.id,
    });
  },

  /** Disconnect locally, request external session closure, and keep preserved history. */
  disconnect(connectionId: string, deleteHistory = false): Promise<DisconnectBankResponse> {
    return api.post<DisconnectBankResponse>(`/banking/connections/${connectionId}/disconnect`, {
      delete_history: deleteHistory,
    });
  },

  /** Non-blocking list of external provider session closure statuses (T3.5). */
  listClosures(options?: GetOptions): Promise<BankSessionClosure[]> {
    return api.get<BankSessionClosure[]>('/banking/connections/closures', options);
  },

  /** Private CSV export of a connection's preserved transaction history (T3.5). */
  exportConnectionCsv(connectionId: string): Promise<Blob> {
    return api.getBlob(`/banking/connections/${connectionId}/export-csv`);
  },

  /** Only for when the user asks for it: the bank is told that they are present. */
  sync(): Promise<void> {
    return api.post<void>('/banking/sync');
  },

  /** Only right after signing in: the bank is told that they are present here too. */
  syncOnLogin(): Promise<{ updated: boolean }> {
    return api.post<{ updated: boolean }>('/banking/sync/login');
  },

  /** Only when the user has asked for it by reloading: see lib/reload.ts. */
  syncOnReload(): Promise<{ updated: boolean }> {
    return api.post<{ updated: boolean }>('/banking/sync/reload');
  },

  /** Ask the banks for new data if it is time to. The server decides. */
  syncAutomatically(): Promise<{ updated: boolean }> {
    return api.post<{ updated: boolean }>('/banking/sync/automatic');
  },
};

// ─── Budget endpoints ────────────────────────────────────────────────────────

export const budgetApi = {
  getCategories(options?: GetOptions): Promise<Category[]> {
    return api.get<Category[]>('/budgets/categories', options);
  },

  getSummary(month: number, year: number, options?: GetOptions): Promise<BudgetSummary> {
    return api.get<BudgetSummary>(`/budgets/?month=${month}&year=${year}`, options);
  },

  createBudget(data: BudgetCreate): Promise<Budget> {
    return api.post<Budget>('/budgets/', data);
  },

  updateBudget(id: string, data: BudgetUpdate): Promise<Budget> {
    return api.put<Budget>(`/budgets/${id}`, data);
  },

  deleteBudget(id: string): Promise<void> {
    return api.delete<void>(`/budgets/${id}`);
  },

  getCopySource(month: number, year: number, options?: GetOptions): Promise<CopySource> {
    return api.get<CopySource>(`/budgets/copy-source?month=${month}&year=${year}`, options);
  },

  copyPrevious(month: number, year: number): Promise<BudgetSummary> {
    return api.post<BudgetSummary>(`/budgets/copy-previous?month=${month}&year=${year}`);
  },
};

// ─── Category endpoints ──────────────────────────────────────────────────────

export const categoryApi = {
  /** List all system categories + the authenticated user's custom ones. */
  getCategories(options?: GetOptions): Promise<Category[]> {
    return api.get<Category[]>('/categories/', options);
  },

  /** Create a custom category owned by the current user. */
  createCategory(data: {
    name: string;
    icon: string;
    color: string;
    type: 'expense' | 'income';
  }): Promise<Category> {
    return api.post<Category>('/categories/', data);
  },

  /** Correct a movement and all those of the same merchant, because the user says so. */
  correctMerchantCategory(
    transactionId: string,
    categoryId: string,
  ): Promise<CategoryCorrectionResponse> {
    return api.patch<CategoryCorrectionResponse>(
      `/categories/transactions/${transactionId}/category`,
      { category_id: categoryId, apply_to_similar: true },
    );
  },

  /** Shops whose category only the user can tell, the most repeated first. */
  getUnconfirmed(options?: GetOptions): Promise<UnconfirmedMerchant[]> {
    return api.get<UnconfirmedMerchant[]>('/categories/unconfirmed', options);
  },

  /** Accept the suggestions that the user saw, as if each were a correction. */
  acceptSuggestions(suggestions: SeenSuggestion[]): Promise<AcceptSuggestionsResponse> {
    return api.post('/categories/suggestions/accept', { suggestions });
  },
};

// ─── Transfers endpoints ─────────────────────────────────────────────────────

export const transfersApi = {
  /** Link two movements or, if the other account is not in Wallo, mark only one. */
  link(transactionId: string, otherId: string | null): Promise<Transfer> {
    return api.post<Transfer>('/transfers', { transaction_id: transactionId, other_id: otherId });
  },

  /** Say that it is not a transfer. Wallo will not link its movements again. */
  reject(transferId: string): Promise<void> {
    return api.post<void>(`/transfers/${transferId}/reject`);
  },

  /** Set the balance that Revolut shows today for a savings product. */
  correctSavings(accountId: string, product: SavingsProduct, balance: string): Promise<void> {
    return api.put<void>(`/transfers/savings/${accountId}/${product}`, { balance });
  },

  getCandidates(transactionId: string, options?: GetOptions): Promise<TransferHalf[]> {
    return api.get<TransferHalf[]>(`/transfers/candidates/${transactionId}`, options);
  },
};

// ─── Refunds endpoints ───────────────────────────────────────────────────────

export const refundsApi = {
  /** Say that a movement is not a refund, or take it back. */
  setRejected(transactionId: string, rejected: boolean): Promise<void> {
    return api.patch<void>(`/refunds/${transactionId}`, { rejected });
  },
};

// ─── Recurring charges endpoints ─────────────────────────────────────────────

export interface RecurringListParams {
  status?: string;
  direction?: RecurringDirection;
  include_ended?: boolean;
}

export const recurringApi = {
  list(params: RecurringListParams = {}, options?: GetOptions): Promise<RecurringListResponse> {
    const qs = new URLSearchParams();
    if (params.status) qs.set('status', params.status);
    if (params.direction) qs.set('direction', params.direction);
    if (params.include_ended) qs.set('include_ended', 'true');
    const query = qs.toString();
    return api.get<RecurringListResponse>(
      `/recurring-charges/${query ? `?${query}` : ''}`,
      options,
    );
  },

  /** Movements of the series in a month (1 to 12). */
  payments(year: number, month: number, options?: GetOptions): Promise<RecurringPayment[]> {
    return api.get<RecurringPayment[]>(
      `/recurring-charges/payments?year=${year}&month=${month}`,
      options,
    );
  },

  detail(id: string, options?: GetOptions): Promise<RecurringDetail> {
    return api.get<RecurringDetail>(`/recurring-charges/${id}`, options);
  },

  create(data: RecurringCreatePayload): Promise<RecurringDetail> {
    return api.post<RecurringDetail>('/recurring-charges/', data);
  },

  update(id: string, data: RecurringUpdatePayload): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}`, data);
  },

  confirm(id: string): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}/confirm`);
  },

  reject(id: string): Promise<void> {
    return api.patch<void>(`/recurring-charges/${id}/reject`);
  },

  end(id: string): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}/end`);
  },

  pause(id: string): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}/pause`);
  },

  resume(id: string): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}/resume`);
  },

  setInstallment(
    id: string,
    installment_total: number,
    installment_start_date?: string | null,
  ): Promise<RecurringCharge> {
    return api.patch<RecurringCharge>(`/recurring-charges/${id}/installment`, {
      installment_total,
      ...(installment_start_date ? { installment_start_date } : {}),
    });
  },

  linkOccurrence(chargeId: string, transactionId: string): Promise<RecurringDetail> {
    return api.post<RecurringDetail>(`/recurring-charges/${chargeId}/occurrences`, {
      transaction_id: transactionId,
    });
  },

  unlinkOccurrence(chargeId: string, transactionId: string): Promise<void> {
    return api.delete<void>(`/recurring-charges/${chargeId}/occurrences/${transactionId}`);
  },

  merge(data: RecurringMergePayload): Promise<RecurringDetail> {
    return api.post<RecurringDetail>('/recurring-charges/merge', data);
  },

  delete(id: string): Promise<void> {
    return api.delete<void>(`/recurring-charges/${id}`);
  },

  coldStartHints(options?: GetOptions): Promise<ColdStartHint[]> {
    return api.get<ColdStartHint[]>('/recurring-charges/cold-start-hints', options);
  },

  dismissColdStartHint(txnId: string): Promise<void> {
    return api.post<void>(`/recurring-charges/cold-start-hints/${txnId}/dismiss`);
  },
};

// ─── Goals endpoints ─────────────────────────────────────────────────────────

export const goalsApi = {
  list(status?: GoalStatus | 'all', options?: GetOptions): Promise<GoalSummary> {
    const qs = status && status !== 'all' ? `?status=${status}` : '';
    return api.get<GoalSummary>(`/goals/${qs}`, options);
  },

  get(id: string, options?: GetOptions): Promise<SavingsGoal> {
    return api.get<SavingsGoal>(`/goals/${id}`, options);
  },

  create(data: GoalCreate): Promise<SavingsGoal> {
    return api.post<SavingsGoal>('/goals/', data);
  },

  update(id: string, data: GoalUpdate): Promise<SavingsGoal> {
    return api.patch<SavingsGoal>(`/goals/${id}`, data);
  },

  delete(id: string): Promise<void> {
    return api.delete<void>(`/goals/${id}`);
  },

  addContribution(id: string, data: ContributionCreate): Promise<SavingsGoal> {
    return api.post<SavingsGoal>(`/goals/${id}/contributions`, data);
  },

  getContributions(id: string, options?: GetOptions): Promise<GoalContribution[]> {
    return api.get<GoalContribution[]>(`/goals/${id}/contributions`, options);
  },
};

// ─── Investments endpoints ───────────────────────────────────────────────────

export const investmentsApi = {
  getConnection(options?: GetOptions): Promise<InvestmentConnectionResponse | null> {
    return api.get<InvestmentConnectionResponse | null>('/investments/connection', options);
  },

  connect(data: InvestmentConnectionCreate): Promise<InvestmentConnectionResponse> {
    return api.post<InvestmentConnectionResponse>('/investments/connection', data);
  },

  updateConnection(
    data: InvestmentConnectionUpdate,
  ): Promise<InvestmentConnectionResponse> {
    return api.patch<InvestmentConnectionResponse>('/investments/connection', data);
  },

  disconnect(): Promise<void> {
    return api.delete<void>('/investments/connection');
  },

  sync(): Promise<InvestmentConnectionResponse> {
    return api.post<InvestmentConnectionResponse>('/investments/sync');
  },

  /** Start an update if it is time to. The server decides. Null without a broker. */
  syncAutomatically(): Promise<InvestmentConnectionResponse | null> {
    return api.post<InvestmentConnectionResponse | null>('/investments/sync/automatic');
  },

  getOverview(period: InvestmentPeriod = '1y', options?: GetOptions): Promise<OverviewResponse> {
    return api.get<OverviewResponse>(`/investments/overview?period=${period}`, options);
  },

  getPerformance(period: InvestmentPeriod = '1y', options?: GetOptions): Promise<PerformanceResponse> {
    return api.get<PerformanceResponse>(`/investments/performance?period=${period}`, options);
  },

  getPortfolio(options?: GetOptions): Promise<PortfolioResponse> {
    return api.get<PortfolioResponse>('/investments/portfolio', options);
  },

  getCashflows(options?: GetOptions): Promise<CashflowsResponse> {
    return api.get<CashflowsResponse>('/investments/cashflows', options);
  },

  getActivity(page = 1, pageSize = 20, options?: GetOptions): Promise<ActivityPage> {
    return api.get<ActivityPage>(
      `/investments/activity?page=${page}&page_size=${pageSize}`,
      options,
    );
  },

  getInsights(options?: GetOptions): Promise<Insight[]> {
    return api.get<Insight[]>('/investments/insights', options);
  },
};

export { ApiError, NetworkError, OfflineError, SessionChangedError };
