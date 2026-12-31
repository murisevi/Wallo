// Shared TypeScript interfaces matching backend Pydantic schemas.

import type { Category, CorrectionScope } from '@/types/categories';
import type { SavingsGoal } from '@/types/goals';
import type { RecurringCharge, RecurringStatus } from '@/types/recurring';

export type { Category } from '@/types/categories';
export type { SavingsGoal } from '@/types/goals';
export type {
  ColdStartHint,
  RecurringAmountType,
  RecurringAnchorType,
  RecurringCharge,
  RecurringCreatePayload,
  RecurringDetail,
  RecurringDirection,
  RecurringListResponse,
  RecurringMergePayload,
  RecurringOccurrence,
  RecurringPayment,
  RecurringPeriodicity,
  RecurringSource,
  RecurringStatus,
  RecurringSummary,
  RecurringUpdatePayload,
  RecurringWeekendMode,
} from '@/types/recurring';

export interface User {
  id: string;
  email: string;
  name: string;
  currency: string;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user: User;
}

/** The new account, already logged in. */
export interface RegisterResponse extends User {
  access_token: string;
  token_type: string;
}

export interface AccountSummary {
  id: string;
  iban: string | null;
  name: string | null;
  bank_name: string;
  bank_logo: string | null;
  /** Decimal serialised as string by FastAPI */
  balance: string | null;
  currency: string;
  /** Decimal as string, in the dashboard's currency. Null without an exchange rate. */
  converted_balance: string | null;
}

/** Matches SavingsSummary from backend dashboard/schemas.py */
export interface SavingsSummary {
  /** The account that the money comes from. */
  account_id: string;
  product: SavingsProduct;
  bank_name: string;
  bank_logo: string | null;
  /** Decimal as string. Wallo works it out from the movements. */
  balance: string;
  currency: string;
  /** Decimal as string, in the dashboard's currency. Null without an exchange rate. */
  converted_balance: string | null;
  /** ISO date string of the day when the user set the balance, if they did. */
  corrected_on: string | null;
}

/** Matches BankAccountResponse from backend banking/schemas.py */
export interface BankAccount {
  id: string;
  iban: string | null;
  name: string | null;
  account_type: string | null;
  currency: string;
  /** Decimal serialised as string */
  balance_amount: string | null;
  balance_type: string | null;
  last_synced_at: string | null;
}

/** Matches ConnectedAccountResponse from backend banking/schemas.py */
export interface ConnectedAccount extends BankAccount {
  bank_name: string;
  /** Decimal as string, in the user's currency. Null without an exchange rate. */
  converted_balance: string | null;
}

/** One of the two movements of a transfer. */
export interface TransferHalf {
  transaction_id: string;
  bank_name: string;
  currency: string;
  /** Decimal serialised as string — signed */
  amount: string;
  /** ISO 8601 date string */
  date: string;
  description: string | null;
}

/** Matches RefundResponse from backend refunds/schemas.py */
export interface Refund {
  /** Rejected: the user said that it is not a refund. */
  kind: 'returned' | 'refund' | 'rejected';
  /** The movement that comes in, which is the one to reject or restore. */
  refund_id: string;
  /** Not if it is a refund only because it is in the category of an expense. */
  can_reject: boolean;
  /** Where it is taken off. Null if its charge has no category, or is unknown. */
  category: Category | null;
  is_unassigned: boolean;
  /** Matched as a bank bonus (e.g. renting cashback): reduces spending, not a refund. */
  is_bonus?: boolean;
  /** The charge or, for a charge that was sent back, its money. */
  other: { transaction_id: string; amount: string; currency: string; date: string } | null;
}

/** Where Revolut keeps the savings. Matches Product from backend transfers/matching.py */
export type SavingsProduct = 'savings_account' | 'money_market_fund';

/** Matches TransferResponse from backend transfers/schemas.py */
export interface Transfer {
  id: string;
  /** Rejected: the user said that it is not a transfer. */
  status: 'active' | 'rejected';
  reason: string;
  /** One of them may be missing: its account may not be in Wallo. */
  outflow: TransferHalf | null;
  inflow: TransferHalf | null;
  /** Where the money is, if the missing half is in savings. */
  product: SavingsProduct | null;
}

export interface Transaction {
  id: string;
  account_id: string;
  entry_reference: string | null;
  /** Decimal serialised as string — signed: positive = CRDT, negative = DBIT */
  amount: string;
  currency: string;
  /** The amount in euros at the rate of its day. Null without an exchange rate. */
  amount_eur: string | null;
  /** ISO 8601 date string */
  date: string;
  value_date: string | null;
  description: string | null;
  debtor_name: string | null;
  creditor_name: string | null;
  credit_debit_indicator: 'CRDT' | 'DBIT';
  bank_transaction_code: string | null;
  merchant_category_code: string | null;
  status: string;
  account_iban: string | null;
  // Categorization fields
  category_id: string | null;
  category: Category | null;
  /** The internal name. What the user reads is `category_display_name`. */
  category_name: string | null;
  category_display_name?: string | null;
  category_icon: string | null;
  categorization_method:
    | 'rule_based'
    | 'merchant_map'
    | 'mcc'
    | 'global_dict'
    | 'merchant_profile'
    | 'keyword_rule'
    | 'manual'
    | null;
  confidence_score: number | null;
  is_manually_corrected: boolean;
  /** Whether a correction can reach others of the same shop or person. */
  has_merchant: boolean;
  correction_scope?: CorrectionScope;
  suggested_category_id: string | null;
  suggested_category: Category | null;
  suggested_category_name: string | null;
  suggested_category_display_name?: string | null;
  suggested_category_icon: string | null;
  suggested_categorization_method: 'keyword_suggested' | 'merchant_suggested' | null;
  suggested_confidence_score: number | null;
  transfer: Transfer | null;
  /** The bank did not carry it out, so it does not count. */
  is_cancelled: boolean;
  refund: Refund | null;
  recurring_charge_id?: string | null;
  recurring_display_name?: string | null;
  /** A suggested series is only a guess until the user confirms it */
  recurring_status?: RecurringStatus | null;
}

export interface TransactionList {
  transactions: Transaction[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface InvestmentSummary {
  /** Decimal serialised as string */
  value: string;
  currency: string;
  /** Decimal serialised as string */
  day_change: string | null;
  day_change_pct: number | null;
  /** ISO date string */
  report_date: string;
}

export interface Dashboard {
  /** Decimal serialised as string */
  total_balance: string;
  /** Decimal serialised as string */
  reserved_for_goals: string;
  /** Decimal serialised as string */
  available_balance: string;
  currency: string;
  accounts: AccountSummary[];
  savings: SavingsSummary[];
  recent_transactions: Transaction[];
  last_synced_at: string | null;
  upcoming_charges: RecurringCharge[];
  recurring_suggested_count?: number;
  recurring_remaining_expenses?: string;
  recurring_remaining_income?: string;
  active_goal: SavingsGoal | null;
  investments: InvestmentSummary | null;
  /** Decimal serialised as string */
  net_worth: string;
  /** Left out of the totals: there is no exchange rate for them. */
  unconverted_currencies: string[];
}

export interface BankInstitution {
  name: string;
  country: string;
  logo: string | null;
}

export interface ConnectBankResponse {
  url: string;
  authorization_id: string;
  state: string;
}
