'use client';

import { useEffect } from 'react';

/** Far enough not to be the end of an ordinary scroll. */
const PULL_PX = 70;
/** The first pixels of a finger have no direction yet. */
const SLOP_PX = 10;
/** They show their figures under the finger, so dragging there is looking at them. */
const INTERACTIVE_CHARTS = '.recharts-wrapper, [data-chart]';

interface Point {
  clientX: number;
  clientY: number;
}

/** Down, and clearly more down than sideways in the whole way from the first point. */
export function isPull([start, ...way]: Point[]): boolean {
  const end = way.at(-1);
  if (!end) return false;
  const down = end.clientY - start.clientY;
  return (
    down > PULL_PX &&
    way.every(({ clientX, clientY }) => {
      const aside = Math.abs(clientX - start.clientX);
      return aside < down / 2 && (aside <= SLOP_PX || aside < Math.abs(clientY - start.clientY));
    })
  );
}

/** The page is at its top, and the finger is on something that scrolls with it. */
function startsOnPage(target: EventTarget | null): boolean {
  if (window.scrollY > 0) return false;
  if (target instanceof Element && target.closest(INTERACTIVE_CHARTS)) return false;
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
  /** Where the finger has been. Empty when the gesture does not count. */
  let way: Point[] = [];
  function follow([touch]: TouchList) {
    // A copy: some versions of Safari move the same object.
    way.push({ clientX: touch.clientX, clientY: touch.clientY });
  }
  function handleStart({ touches, target }: TouchEvent) {
    way = [];
    // A second finger ends the gesture, whichever is lifted first.
    if (touches.length === 1 && startsOnPage(target)) follow(touches);
  }
  function handleMove({ touches }: TouchEvent) {
    if (way.length > 0) follow(touches);
  }
  function handleEnd({ changedTouches }: TouchEvent) {
    if (way.length > 0) follow(changedTouches);
    const isPulled = window.scrollY <= 0 && isPull(way);
    way = [];
    if (isPulled) onPull();
  }
  function handleCancel() {
    way = [];
  }
  // They only watch: the page moves as always.
  const options = { passive: true };
  document.addEventListener('touchstart', handleStart, options);
  document.addEventListener('touchmove', handleMove, options);
  document.addEventListener('touchend', handleEnd, options);
  document.addEventListener('touchcancel', handleCancel, options);
  return () => {
    document.removeEventListener('touchstart', handleStart);
    document.removeEventListener('touchmove', handleMove);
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
