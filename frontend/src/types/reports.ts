// Report types — match backend reports/schemas.py

/**
 * Full period enum — includes 'week', which is derived when the user drills
 * into a specific week within a month view. Not selectable from PeriodSelector.
 */
export type PeriodEnum = 'month' | 'quarter' | 'year' | 'week';

/**
 * The three user-selectable view periods (what PeriodSelector renders).
 * 'week' is computed internally from a month + week-filter combination.
 */
export type ViewPeriod = 'month' | 'quarter' | 'year';

export interface CategorySpending {
  /** Null for the movements without a category. Two can have the same name. */
  category_id: string | null;
  name: string;
  display_name: string;
  /** Decimal serialised as string */
  amount: string;
  percentage: number;
  color: string;
}

export interface SpendingByCategoryResponse {
  /**
   * Decimal serialised as string: the categories minus `unassigned_refunds`. What was given
   * back is already taken off, so the total and a category may be negative.
   */
  total_spending: string;
  categories: CategorySpending[];
  /** Decimal serialised as string: what was given back of an unknown charge. */
  unassigned_refunds: string;
}

export interface TimeDataPoint {
  label: string;
  /** Decimal serialised as string */
  income: string;
  /** Decimal serialised as string */
  expenses: string;
}

export interface IncomeVsExpensesResponse {
  data_points: TimeDataPoint[];
}

export interface CashflowCategory {
  /** Null for the movements without a category. Two can have the same name. */
  category_id: string | null;
  label: string;
  /** Decimal serialised as string. Negative on an expense category means net refund. */
  amount: string;
  color: string;
}

/** Income and expenses by category, plus investments and cash left in accounts. */
export interface CashflowResponse {
  income: CashflowCategory[];
  expenses: CashflowCategory[];
  /** Decimal serialised as string: what was given back of an unknown charge (>= 0). */
  unassigned_refunds: string;
  /** Decimal serialised as string: outflows minus inflows of investment categories. */
  invested: string;
  /** Decimal serialised as string: income - net_spending - invested (negative = from savings). */
  left_in_accounts: string;
}

export interface BalanceEvolutionPoint {
  date: string;
  label: string;
  /** Decimal serialised as string */
  balance: string;
  change_percent: number;
}

export interface BalanceEvolutionResponse {
  period: string;
  data_points: BalanceEvolutionPoint[];
  /** Decimal serialised as string */
  start_balance: string;
  /** Decimal serialised as string */
  end_balance: string;
  /** Decimal serialised as string */
  total_change: string;
  total_change_percent: number;
}

export interface IncomeByCategoryResponse {
  period: string;
  /** Decimal serialised as string */
  total_income: string;
  categories: CategorySpending[];
}

/** Transfers between accounts of the user, which count neither as spent nor as earned. */
export interface TransfersLeftOut {
  count: number;
  /** Decimal serialised as string, in euros */
  amount: string;
}

/** The reports of one period that share a request. */
export interface ReportsOverviewResponse {
  spending: SpendingByCategoryResponse;
  income: IncomeByCategoryResponse;
  income_vs_expenses: IncomeVsExpensesResponse;
  balance: BalanceEvolutionResponse;
  transfers: TransfersLeftOut;
  /** Left out of the reports: there is no exchange rate for them. */
  unconverted_currencies: string[];
  /** How many movements in the period were left out per currency without a rate. */
  unconverted_counts?: Record<string, number>;
  /** Among what was spent and earned, how many the bank has not confirmed yet. */
  pending_count: number;
}
