'use client';

import { useAutomaticInvestmentSync } from '@/hooks/useInvestments';

/** Shows nothing. It is a component so that it runs only with the session open. */
export function AutomaticInvestmentSync() {
  useAutomaticInvestmentSync();
  return null;
}
