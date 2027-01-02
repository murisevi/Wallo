'use client';

import { useSyncExternalStore } from 'react';

/** The same as the "movil:" variant in globals.css. */
export const PHONE = '(width < 48rem), ((pointer: coarse) and (width < 64rem))';

function subscribe(onChange: () => void): () => void {
  const query = window.matchMedia(PHONE);
  query.addEventListener('change', onChange);
  return () => query.removeEventListener('change', onChange);
}

const isPhone = () => window.matchMedia(PHONE).matches;

/**
 * Whether to show what is made for a phone or a tablet. Only where the page has other
 * contents there, and not only another look: for that, "movil:".
 */
export function useIsPhone(): boolean {
  return useSyncExternalStore(subscribe, isPhone, () => false);
}
