'use client';

import { useMemo, useSyncExternalStore } from 'react';
import { formatMoney } from '@/components/features/investments/format';
import { formatCurrency } from '@/lib/format';
import {
  areAmountsHidden,
  maskFormattedAmount,
  maskMerchantName,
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
  sentence: (text: string) => string;
  shop: (name: string, fallback?: string) => string;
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
      shop(name, fallback) {
        return hidden ? maskMerchantName(name, fallback) : name;
      },
    }),
    [hidden],
  );
}
