'use client';

import { useEffect, useState } from 'react';
import type { Transaction } from '@/types';

interface OpenedMovement {
  /** Those of the list, where the one that is open may no longer be. */
  movements: Transaction[];
  openedId: string | undefined;
  /** The list is the last one: nothing is on its way, and nothing failed. */
  isSettled: boolean;
  onGone: () => void;
}

/**
 * The movement whose sheet is open. While the list is read again it may be missing for a
 * moment. And if it is no longer there, its sheet stays until it closes: something may be
 * written in it.
 */
export function useOpenedMovement({
  movements,
  openedId,
  isSettled,
  onGone,
}: OpenedMovement): Transaction | null {
  const found = openedId ? movements.find(({ id }) => id === openedId) : undefined;
  const [lastFound, setLastFound] = useState<Transaction | null>(null);
  if (found && found !== lastFound) setLastFound(found);
  // For example, it now has a category and the list is of those without one.
  const isGone = Boolean(openedId) && !found && isSettled;
  useEffect(() => {
    if (isGone) onGone();
  }, [isGone, onGone]);
  return found ?? (lastFound?.id === openedId ? lastFound : null);
}
