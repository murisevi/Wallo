'use client';

import { useIsMutating } from '@tanstack/react-query';

/** The key of every mutation that corrects a movement: its category, or what it is. */
export const MOVEMENT_CHANGE = ['movement-change'];

/**
 * Whether one of them has not ended, also if what asked for it is no longer on screen. Until
 * then no other can start: what is learned for a shop is the last thing that arrives, and two
 * at once may arrive in any order.
 */
export function useIsChangingMovement(): boolean {
  return useIsMutating({ mutationKey: MOVEMENT_CHANGE }) > 0;
}
