// Category domain TypeScript interfaces — mirrors backend app/categories/schemas.py

/**
 * What a correction does with the other movements of the same merchant.
 * - `single_only`: nothing, and it cannot.
 * - `single_default`: nothing, unless the user asks for it.
 * - `merchant_default`: they follow, unless the user says no.
 */
export type CorrectionScope = 'single_only' | 'single_default' | 'merchant_default';

/** What is optional may be missing while a former version of the server is running. */
export interface Category {
  id: string;
  /** The internal one. To show it, see `categoryLabel`. */
  name: string;
  display_name?: string;
  icon: string;
  color: string;
  type: 'expense' | 'income';
  is_custom: boolean;
  /** What goes there, with examples. Empty for the ones of the user. */
  description?: string;
  /** Other words to find it. */
  aliases?: string[];
  /** Its place among the usual ones, or null if it goes with the rest. */
  quick_order?: number | null;
  /** False for the former ones: some movements still have them. */
  selectable?: boolean;
  budgetable?: boolean;
  /** The reason of one purchase, which its shop does not tell. */
  is_one_off?: boolean;
}

/** Mirrors TransactionResponse with categorization fields populated. */
export interface TransactionWithCategory {
  id: string;
  account_id: string;
  entry_reference: string | null;
  /** Decimal serialised as string — signed: positive = CRDT, negative = DBIT */
  amount: string;
  currency: string;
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
  /** Whether a correction can reach others of the same shop or person. */
  has_merchant: boolean;
  // Categorization fields
  category_id: string | null;
  category: Category | null;
  category_name: string | null;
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
  suggested_category_id: string | null;
  suggested_category: Category | null;
  suggested_category_name: string | null;
  suggested_category_icon: string | null;
  suggested_categorization_method: 'keyword_suggested' | 'merchant_suggested' | null;
  suggested_confidence_score: number | null;
}

export interface CategoryCorrectionResponse {
  transaction_id: string;
  old_category_id: string | null;
  new_category_id: string;
  confidence_score: number;
  also_updated: number;
}

/** A shop without a category, by the last of its movements without one. */
export interface UnconfirmedMerchant {
  transaction_id: string;
  /** ISO 8601 date string */
  date?: string;
  /** Decimal serialised as string — signed */
  amount?: string;
  currency?: string;
  name: string;
  /** Those without a category. A correction can also reach some that have one. */
  movements: number;
  correction_scope?: CorrectionScope;
  suggested_category: Category | null;
}

/** Goes with what the user saw: the server skips it if it is no longer the same. */
export interface SeenSuggestion {
  transaction_id: string;
  category_id: string;
}

export interface AcceptSuggestionsResponse {
  accepted: number;
  /** Decided meanwhile, or with another suggestion now. */
  skipped: number;
  also_updated: number;
}
