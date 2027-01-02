'use client';

import { useMemo, useSyncExternalStore } from 'react';
import { formatMoney } from '@/components/features/investments/format';
import { formatCurrency } from '@/lib/format';
import {
  areAmountsHidden,
  maskFormattedAmount,
  subscribeToHiddenAmounts,
} from '@/lib/hidden-amounts';
import { maskName, maskProblem, maskText } from '@/lib/private-text';

const serverSnapshot = () => true;

/** Whether monetary amounts are currently hidden in this browser. */
export function useHiddenAmounts(): boolean {
  return useSyncExternalStore(subscribeToHiddenAmounts, areAmountsHidden, serverSnapshot);
}

export interface AmountTextHelpers {
  hidden: boolean;
  amount: (
    value: string | number,
    currency: string,
    options?: { decimals?: number },
  ) => string;
  money: (
    value: string | number,
    currency?: string,
    options?: { signed?: boolean; decimals?: number },
  ) => string;
  /** Any free text, like what a bank says or a category: covers its amounts and accounts. */
  sentence: (text: string) => string;
  /** A name: with a digit that may be private, the fallback takes its place. */
  name: (text: string, fallback?: string) => string;
  /** Why something failed: with numbers that Wallo did not write, a neutral message. */
  problem: (text: string) => string;
  /** For a field that holds a name or a note: a class that covers it until it is touched. */
  coverField: (text: string) => string;
}

/**
 * Plain-text formatters that return masked strings when privacy mode is active.
 * Use where a React component does not fit: SVG charts, tooltips, <option>, titles, prose.
 */
export function useAmountText(): AmountTextHelpers {
  const hidden = useHiddenAmounts();
  return useMemo<AmountTextHelpers>(
    () => ({
      hidden,
      amount(value, currency, options) {
        const formatted = formatCurrency(value, currency, options?.decimals);
        return hidden ? maskFormattedAmount(formatted) : formatted;
      },
      money(value, currency = 'EUR', options) {
        const formatted = formatMoney(value, currency, options);
        return hidden ? maskFormattedAmount(formatted) : formatted;
      },
      sentence(text) {
        return hidden ? maskText(text) : text;
      },
      name(text, fallback) {
        return hidden ? maskName(text, fallback) : text;
      },
      problem(text) {
        return hidden ? maskProblem(text) : text;
      },
      coverField(text) {
        return hidden && maskName(text) !== text ? 'not-focus:[-webkit-text-security:disc]' : '';
      },
    }),
    [hidden],
  );
}
