'use client';

import { useAutomaticBankSync } from '@/hooks/useConnections';

/** Shows nothing. It is a component so that it runs only with the session open. */
export function AutomaticBankSync() {
  useAutomaticBankSync();
  return null;
}
