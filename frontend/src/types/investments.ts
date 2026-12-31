// frontend/src/types/investments.ts
// Mirrors Backend/app/investments/schemas.py field-by-field.
// Monetary values and Decimal fields arrive as strings; percentages and ratios are fractions (0.05 = 5 %).

export type InvestmentPeriod = '1m' | '3m' | 'ytd' | '1y' | 'all';

export type ConnectionStatus = 'active' | 'error';
export type SyncStatus = 'idle' | 'running';
export type InsightLevel = 'warning' | 'info' | 'positive';

// ── Connection ───────────────────────────────────────────────────────────────

export interface InvestmentConnectionCreate {
  token: string;
  query_id: string;
  token_expires_at?: string | null;
}

export interface InvestmentConnectionUpdate {
  token?: string | null;
  query_id?: string | null;
  token_expires_at?: string | null;
}

export interface InvestmentConnectionResponse {
  id: string;
  broker: string;
  query_id: string;
  status: ConnectionStatus;
  sync_status: SyncStatus;
  last_synced_at: string | null;
  last_report_date: string | null;
  history_from: string | null;
  history_complete: boolean;
  last_error_code: number | null;
  last_error_message: string | null;
  token_expires_at: string | null;
  empty_sections: string[];
  needs_sync: boolean;
  is_demo: boolean;
}

// ── Shared metric structures ─────────────────────────────────────────────────

export interface DailyReturn {
  day: string;
  value: number;
}

export interface Drawdown {
  depth: number;
  peak: string;
  trough: string;
  recovered: string | null;
  current: number;
}

export interface Concentration {
  top5: number;
  hhi: number;
  effective_positions: number;
}

export interface MonthlyReturn {
  year: number;
  month: number;
  value: number;
}

// ── Overview ─────────────────────────────────────────────────────────────────

export interface NavSeriesPoint {
  day: string;
  value: string;
  contributed: string;
}

export interface OverviewResponse {
  report_date: string;
  base_currency: string;
  nav: string;
  day_change: string | null;
  day_change_pct: number | null;
  cash: string;
  net_contributions: string;
  period_gain: string | null;
  period_twr: number | null;
  dividends_12m: string;
  costs_12m_pct: number | null;
  unrealized_pnl: string;
  series: NavSeriesPoint[];
}

// ── Performance ──────────────────────────────────────────────────────────────

export interface PerformancePoint {
  day: string;
  portfolio: number;
  benchmark: number | null;
  drawdown: number;
}

export interface BrokerCheck {
  period_from: string;
  period_to: string;
  computed: number;
  reported: number;
  difference: number;
  matches: boolean;
}

export interface BenchmarkComparison {
  symbol: string;
  name: string;
  twr: number;
  difference: number;
  equivalent_value: string | null;
  beta: number | null;
  alpha: number | null;
  correlation: number | null;
  tracking_error: number | null;
  information_ratio: number | null;
}

export interface PerformanceResponse {
  base_currency: string;
  period_from: string;
  period_to: string;
  twr: number | null;
  twr_annualised: number | null;
  mwr: number | null;
  mwr_annualised: number | null;
  volatility: number | null;
  sharpe: number | null;
  sortino: number | null;
  calmar: number | null;
  value_at_risk_95: number | null;
  risk_free_rate: number;
  max_drawdown: Drawdown | null;
  best_day: DailyReturn | null;
  worst_day: DailyReturn | null;
  positive_months_pct: number | null;
  series: PerformancePoint[];
  monthly: MonthlyReturn[];
  benchmark: BenchmarkComparison | null;
  broker_check: BrokerCheck | null;
}

// ── Positions & Allocation ───────────────────────────────────────────────────

export interface PositionResponse {
  conid: string;
  symbol: string;
  description: string;
  asset_class: string;
  sub_category: string | null;
  currency: string;
  issuer_country: string | null;
  quantity: string;
  mark_price: string;
  value_base: string;
  cost_base: string;
  unrealized_pnl_base: string;
  unrealized_pnl_pct: number | null;
  realized_pnl_base: string;
  dividends_base: string;
  total_return_base: string;
  weight: number;
}

export interface AllocationSlice {
  key: string;
  label: string;
  value: string;
  weight: number;
}

export interface AllocationResponse {
  by_asset: AllocationSlice[];
  by_currency: AllocationSlice[];
  by_country: AllocationSlice[];
  concentration: Concentration | null;
  borrowed_cash: string;
}

export interface PortfolioResponse {
  base_currency: string;
  positions: PositionResponse[];
  allocation: AllocationResponse;
}

// ── Income, Costs & Activity ─────────────────────────────────────────────────

export interface MonthlyIncome {
  month: string;
  gross: string;
  withheld: string;
  net: string;
}

export interface InstrumentIncome {
  conid: string;
  symbol: string;
  gross: string;
  withheld: string;
  net: string;
}

export interface CountryWithholding {
  country: string | null;
  gross: string;
  withheld: string;
  rate: number | null;
}

export interface UpcomingDividend {
  symbol: string;
  description: string;
  ex_date: string | null;
  pay_date: string | null;
  gross: string;
  tax: string;
  net: string;
}

export interface IncomeResponse {
  gross_12m: string;
  withheld_12m: string;
  net_12m: string;
  previous_gross_12m: string;
  yield_on_value: number | null;
  yield_on_cost: number | null;
  monthly: MonthlyIncome[];
  by_instrument: InstrumentIncome[];
  withholding_by_country: CountryWithholding[];
  upcoming: UpcomingDividend[];
}

export interface MonthlyCost {
  month: string;
  missing_commission_rates: number;
  commissions: string;
  taxes: string;
  fees: string;
  interest_paid: string;
  total: string;
}

export interface CostsResponse {
  total_12m: string;
  missing_commission_rates: number;
  pct_of_average_value: number | null;
  commissions: string;
  taxes: string;
  fees: string;
  interest_paid: string;
  interest_received: string;
  monthly: MonthlyCost[];
}

export interface CashflowsResponse {
  base_currency: string;
  income: IncomeResponse;
  costs: CostsResponse;
}

export interface ActivityItem {
  kind: string;
  day: string;
  symbol: string | null;
  description: string | null;
  quantity: string | null;
  price: string | null;
  amount: string;
  currency: string;
  amount_base: string;
}

export interface ActivityPage {
  base_currency: string;
  items: ActivityItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

// ── Insights ─────────────────────────────────────────────────────────────────

export interface Insight {
  rule: string;
  level: InsightLevel;
  title: string;
  body: string;
}
