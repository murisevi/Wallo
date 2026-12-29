'use client';

import { flushSync } from 'react-dom';
import { areAmountsHidden, setAmountsHidden } from '@/lib/hidden-amounts';

const WIDTH_DURATION_MS = 260;
const WIDTH_EASING = 'cubic-bezier(0.3, 0.7, 0.3, 1)';
const FADE_DURATION_MS = 200;

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

function clearRechartsMeasurementSpan(): void {
  const measurement = document.getElementById('recharts_measurement_span');
  if (measurement) measurement.textContent = '';
}

/**
 * Toggle privacy mode synchronously so hidden digits disappear in the same paint,
 * then smoothly animate width and opacity only for amounts inside the viewport.
 */
export function toggleAmounts(): boolean {
  const next = !areAmountsHidden();

  if (typeof document === 'undefined' || prefersReducedMotion()) {
    flushSync(() => setAmountsHidden(next));
    if (next && typeof document !== 'undefined') clearRechartsMeasurementSpan();
    return next;
  }

  // 1. Batch-read all widths before any DOM write.
  const before = new Map<HTMLElement, number>();
  for (const el of document.querySelectorAll<HTMLElement>('[data-amount]')) {
    before.set(el, el.getBoundingClientRect().width);
  }

  // 2. Commit synchronously so real digits are removed from the DOM immediately.
  flushSync(() => setAmountsHidden(next));
  if (next) clearRechartsMeasurementSpan();

  // 3. Batch-read new geometries, filtering to elements visible in the viewport.
  const viewHeight = window.innerHeight;
  const viewWidth = window.innerWidth;
  const visible: Array<{ el: HTMLElement; from: number; to: number }> = [];

  for (const el of document.querySelectorAll<HTMLElement>('[data-amount]')) {
    const from = before.get(el);
    if (from === undefined) continue;
    const rect = el.getBoundingClientRect();
    if (
      rect.bottom < 0 ||
      rect.top > viewHeight ||
      rect.right < 0 ||
      rect.left > viewWidth
    ) {
      continue;
    }
    if (rect.width === 0 && from === 0) continue;
    visible.push({ el, from, to: rect.width });
  }

  // 4. Start Web Animations without triggering further layout reads.
  for (const { el, from, to } of visible) {
    if (typeof el.animate !== 'function') continue;
    for (const anim of el.getAnimations?.() ?? []) anim.cancel();
    if (Math.abs(from - to) > 0.5) {
      el.animate([{ width: `${from}px` }, { width: `${to}px` }], {
        duration: WIDTH_DURATION_MS,
        easing: WIDTH_EASING,
      });
    }
    el.animate([{ opacity: 0 }, { opacity: 1 }], {
      duration: FADE_DURATION_MS,
    });
  }

  return next;
}
