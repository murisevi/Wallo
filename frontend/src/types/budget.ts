// Budget domain TypeScript interfaces — mirrors backend Pydantic schemas.

// Category is defined in categories.ts (canonical) — re-exported here for
// backward compatibility with existing budget-related imports.
export type { Category } from '@/types/categories';

export interface Budget {
  id: string;
  category_id: string;
  /** The internal name. What the user reads is `category_display_name`. */
  category_name: string;
  category_display_name?: string;
  category_icon: string;
  category_color?: string;
  /** Decimal serialised as string by FastAPI */
  amount_limit: string;
  /** Decimal serialised as string by FastAPI */
  amount_spent: string;
  percentage: number;
  month: number;
  year: number;
}

export interface BudgetSummary {
  month: number;
  year: number;
  /** Decimal serialised as string */
  total_limit: string;
  /** Decimal serialised as string */
  total_spent: string;
  /** Decimal serialised as string */
  total_available: string;
  percentage: number;
  status: 'DENTRO DEL LÍMITE' | 'CERCA DEL LÍMITE' | 'SUPERADO';
  budgets: Budget[];
  comparison_message: string;
  /** Left out of the spending: there is no exchange rate for them. */
  unconverted_currencies: string[];
  /** Among what was spent, how many the bank has not confirmed yet. */
  pending_count: number;
}

export interface BudgetCreate {
  category_id: string;
  amount_limit: number;
  month: number;
  year: number;
}

export interface BudgetUpdate {
  amount_limit: number;
}

export interface CopySource {
  month: number;
  year: number;
  budget_count: number;
  /** Decimal serialised as string */
  total_limit: string;
  /** Those of that month that are not copied: they can no longer have a new budget. */
  omitted_categories?: string[];
}
