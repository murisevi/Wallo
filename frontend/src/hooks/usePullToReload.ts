'use client';

import { useEffect } from 'react';

/** Far enough not to be the end of an ordinary scroll. */
const PULL_PX = 70;

interface Point {
  clientX: number;
  clientY: number;
}

/** Down, and clearly more down than sideways. */
export function isPull(start: Point, end: Point): boolean {
  const down = end.clientY - start.clientY;
  return down > PULL_PX && Math.abs(end.clientX - start.clientX) < down / 2;
}

/** The page is at its top, and the finger is on something that scrolls with it. */
function startsOnPage(target: EventTarget | null): boolean {
  if (window.scrollY > 0) return false;
  for (let node = target instanceof Element ? target : null; node; node = node.parentElement) {
    if (node === document.body || node === document.documentElement) break;
    const { overflowY, position } = getComputedStyle(node);
    if (position === 'fixed') return false; // Every dialog, and what covers the page behind
    const scrolls = /auto|scroll/.test(overflowY);
    // A row that only scrolls sideways may be a pixel off because of the rounding.
    if (scrolls && node.scrollHeight > node.clientHeight + 1) return false;
  }
  return true;
}

/** Call `onPull` each time that the user pulls the page down and lets go. Returns how to stop. */
export function watchPulls(onPull: () => void): () => void {
  let start: Point | null = null;
  function handleStart({ touches, target }: TouchEvent) {
    // A second finger ends the gesture, whichever is lifted first.
    const isAlone = touches.length === 1 && startsOnPage(target);
    // A copy: some versions of Safari move the same object.
    start = isAlone ? { clientX: touches[0].clientX, clientY: touches[0].clientY } : null;
  }
  function handleEnd({ changedTouches }: TouchEvent) {
    const from = start;
    start = null;
    if (from && window.scrollY <= 0 && isPull(from, changedTouches[0])) onPull();
  }
  function handleCancel() {
    start = null;
  }
  // They only watch: the page moves as always.
  const options = { passive: true };
  document.addEventListener('touchstart', handleStart, options);
  document.addEventListener('touchend', handleEnd, options);
  document.addEventListener('touchcancel', handleCancel, options);
  return () => {
    document.removeEventListener('touchstart', handleStart);
    document.removeEventListener('touchend', handleEnd);
    document.removeEventListener('touchcancel', handleCancel);
  };
}

/**
 * Only for the app installed on an iPhone or iPad, the one place without a gesture to reload.
 * Safari and Chrome have their own, which really reloads the page.
 */
export function usePullToReload(onPull: () => void): void {
  useEffect(() => {
    if ((navigator as { standalone?: boolean }).standalone !== true) return;
    return watchPulls(onPull);
  }, [onPull]);
}
