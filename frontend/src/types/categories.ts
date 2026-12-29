// Category domain TypeScript interfaces — mirrors backend app/categories/schemas.py

export interface Category {
  id: string;
  name: string;
  icon: string;
  color: string;
  type: 'expense' | 'income';
  is_custom: boolean;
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

/** A shop without a category. Correcting its movement settles all the others. */
export interface UnconfirmedMerchant {
  transaction_id: string;
  name: string;
  movements: number;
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
