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
  /** Decimal serialised as string */
  total_spending: string;
  categories: CategorySpending[];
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

export interface CashflowItem {
  label: string;
  /** Decimal serialised as string */
  amount: string;
}

export interface CashflowExpense extends CashflowItem {
  /** Null for the movements without a category. Two can have the same name. */
  category_id: string | null;
  color: string;
}

/** Income by payer and expenses by category, each with the largest first. */
export interface CashflowResponse {
  income: CashflowItem[];
  expenses: CashflowExpense[];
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
}
