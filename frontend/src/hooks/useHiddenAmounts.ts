'use client';

import { useMemo, useSyncExternalStore } from 'react';
import { formatMoney } from '@/components/features/investments/format';
import { formatCurrency } from '@/lib/format';
import {
  areAmountsHidden,
  maskFormattedAmount,
  maskName,
  maskSentence,
  subscribeToHiddenAmounts,
} from '@/lib/hidden-amounts';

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
  /** Prose, and what a bank says of a movement: only its amounts and IBANs are covered. */
  sentence: (text: string) => string;
  /** A name: with a digit that may be private, the fallback takes its place. */
  name: (text: string, fallback?: string) => string;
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
        return hidden ? maskSentence(text) : text;
      },
      name(text, fallback) {
        return hidden ? maskName(text, fallback) : text;
      },
      coverField(text) {
        return hidden && maskName(text) !== text ? 'not-focus:[-webkit-text-security:disc]' : '';
      },
    }),
    [hidden],
  );
}
