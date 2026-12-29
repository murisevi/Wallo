// TypeScript interfaces matching backend recurring_charges Pydantic v2 schemas.

export type RecurringDirection = 'DBIT' | 'CRDT';
export type RecurringSource = 'auto' | 'manual';
export type RecurringAmountType = 'fixed' | 'fx_variable' | 'variable';
export type RecurringPeriodicity =
  | 'WEEKLY'
  | 'BIWEEKLY'
  | 'SEMI_MONTHLY'
  | 'MONTHLY'
  | 'BIMONTHLY'
  | 'QUARTERLY'
  | 'SEMIANNUAL'
  | 'ANNUAL';
export type RecurringAnchorType =
  | 'FIXED_DOW'
  | 'FIXED_DOM'
  | 'END_OF_MONTH'
  | 'LAST_BUSINESS_DAY'
  | 'SEMI_MONTHLY'
  | 'FIXED_MONTH_DAY';
export type RecurringWeekendMode = 'none' | 'before' | 'after' | 'in_month';
export type RecurringStatus =
  | 'suggested'
  | 'active'
  | 'overdue'
  | 'paused'
  | 'ended'
  | 'rejected'
  | 'suspended';

export interface RecurringCharge {
  id: string;
  display_name: string;
  merchant_key: string;
  direction: RecurringDirection;
  source: RecurringSource;
  /** Decimal serialised as string */
  amount: string;
  amount_min: string | null;
  amount_max: string | null;
  amount_type: RecurringAmountType;
  currency: string;
  /** Converted to user's main currency, or null without exchange rate */
  converted_amount: string | null;
  /** Monthly equivalent in user's main currency, or null without rate */
  monthly_equivalent: string | null;
  periodicity: RecurringPeriodicity;
  anchor_type: RecurringAnchorType;
  anchor_value: number;
  weekend_mode: RecurringWeekendMode;
  status: RecurringStatus;
  end_reason: string | null;
  user_confirmed: boolean;
  confidence: number;
  occurrence_count: number;
  first_seen_date: string | null;
  last_seen_date: string;
  /** ISO date string */
  next_predicted_date: string;
  previous_amount: string | null;
  price_changed_at: string | null;
  paused_at: string | null;
  ended_at: string | null;
  is_user_modified: boolean;
  match_merchant_pattern: string | null;
  match_amount_min: string | null;
  match_amount_max: string | null;
  is_installment: boolean;
  installment_total: number | null;
  installment_paid: number | null;
  installment_start_date: string | null;
  contract_end_date: string | null;
  category_id: string | null;
  category_name: string | null;
  category_icon: string | null;
  account_id: string | null;
  notes: string | null;
  signals: string[] | null;
}

export interface RecurringOccurrence {
  id: string;
  transaction_id: string;
  date: string;
  amount: string;
  currency: string;
  converted_amount: string | null;
  description: string | null;
  bank_name: string;
  account_iban: string | null;
  match_method: 'auto' | 'manual';
  expected_date: string | null;
  expected_amount: string | null;
}

/** A movement of the bank linked to a series, as the calendar needs it. */
export interface RecurringPayment {
  charge_id: string;
  transaction_id: string;
  date: string;
  amount: string;
  currency: string;
  converted_amount: string | null;
}

export interface RecurringDetail extends RecurringCharge {
  occurrences: RecurringOccurrence[];
}

export interface RecurringSummary {
  monthly_expenses: string;
  monthly_income: string;
  monthly_net: string;
  annual_expenses: string;
  annual_income: string;
  remaining_this_month_expenses: string;
  remaining_this_month_income: string;
  currency: string;
  unconverted_currencies: string[];
  active_count: number;
  suggested_count: number;
  overdue_count: number;
}

export interface RecurringListResponse {
  items: RecurringCharge[];
  summary: RecurringSummary;
}

export interface UpcomingRecurringResponse {
  items: RecurringCharge[];
  suggested_count: number;
  remaining_this_month_expenses: string;
  remaining_this_month_income: string;
  currency: string;
  unconverted_currencies: string[];
}

export interface RecurringCreatePayload {
  display_name: string;
  amount: string;
  currency: string;
  direction: RecurringDirection;
  periodicity: RecurringPeriodicity;
  next_predicted_date: string;
  anchor_type?: RecurringAnchorType | null;
  anchor_value?: number | null;
  weekend_mode?: RecurringWeekendMode;
  amount_min?: string | null;
  amount_max?: string | null;
  amount_type?: RecurringAmountType;
  category_id?: string | null;
  account_id?: string | null;
  is_installment?: boolean;
  installment_total?: number | null;
  installment_start_date?: string | null;
  contract_end_date?: string | null;
  notes?: string | null;
  match_merchant_pattern?: string | null;
  match_amount_min?: string | null;
  match_amount_max?: string | null;
  seed_transaction_id?: string | null;
}

export interface RecurringUpdatePayload {
  display_name?: string;
  amount?: string;
  amount_min?: string | null;
  amount_max?: string | null;
  amount_type?: RecurringAmountType;
  currency?: string;
  direction?: RecurringDirection;
  periodicity?: RecurringPeriodicity;
  next_predicted_date?: string;
  anchor_type?: RecurringAnchorType;
  anchor_value?: number;
  weekend_mode?: RecurringWeekendMode;
  category_id?: string | null;
  account_id?: string | null;
  is_installment?: boolean;
  installment_total?: number | null;
  installment_start_date?: string | null;
  contract_end_date?: string | null;
  notes?: string | null;
  match_merchant_pattern?: string | null;
  match_amount_min?: string | null;
  match_amount_max?: string | null;
}

export interface RecurringMergePayload {
  source_id: string;
  target_id: string;
}

export interface ColdStartHint {
  txn_id: string;
  date: string;
  merchant_key: string;
  display_name: string;
  direction: RecurringDirection;
  amount: string;
  currency: string;
  reason: 'standing_order' | 'salary_or_grant' | 'direct_debit' | 'bank_plan_fee';
  account_id: string;
  bank_name: string;
}
