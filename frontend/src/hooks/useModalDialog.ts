'use client';

import { useCallback, useEffect, useId, useRef } from 'react';

/** What a dialog says when it is Wallo that closes it, and not the browser by itself. */
export const CLOSED_BY_WALLO = 'closed';

/** Same breakpoint as the `movil:` Tailwind variant in globals.css. */
const PHONE_MEDIA = '(width < 48rem), ((pointer: coarse) and (width < 64rem))';

let lockCount = 0;
let lockedScrollY = 0;
let lockedPath = '';
let lockActive = false;
let touchStartY = 0;
let releaseListeners: (() => void) | null = null;

function findScrollableInDialog(target: EventTarget | null, dialog: Element): HTMLElement | null {
  for (
    let node = target instanceof HTMLElement ? target : null;
    node && node !== dialog.parentElement;
    node = node.parentElement
  ) {
    if (!dialog.contains(node)) return null;
    const { overflowY } = getComputedStyle(node);
    if (/auto|scroll/.test(overflowY) && node.scrollHeight > node.clientHeight + 1) {
      return node;
    }
    if (node === dialog) break;
  }
  return null;
}

/**
 * On iOS Safari, `overflow: hidden` on `<html>` does not prevent touch-dragging the backdrop
 * or keyboard auto-scrolling from moving the page behind an open modal dialog. Cancel
 * background / overscroll touchmove and wheel events, and freeze `scrollY` once the sheet is
 * settled on the current page (without fighting browser/router scroll restoration).
 */
function lockPhoneBackgroundScroll(): () => void {
  if (typeof window === 'undefined' || !window.matchMedia?.(PHONE_MEDIA).matches) {
    return () => {};
  }
  if (lockCount === 0) {
    lockedScrollY = window.scrollY;
    lockedPath = window.location.pathname;
    lockActive = false;
    const freezeNow = () => {
      if (!lockActive) {
        lockedScrollY = window.scrollY;
        lockedPath = window.location.pathname;
        lockActive = true;
      }
    };
    const onScroll = () => {
      if (window.location.pathname !== lockedPath) return;
      if (!lockActive) {
        lockedScrollY = window.scrollY;
        return;
      }
      if (window.scrollY !== lockedScrollY) window.scrollTo(0, lockedScrollY);
    };
    const onTouchStart = (event: TouchEvent) => {
      freezeNow();
      if (event.touches.length === 1) touchStartY = event.touches[0].clientY;
    };
    const onTouchMove = (event: TouchEvent) => {
      if (event.touches.length !== 1) return;
      const openSheets = document.querySelectorAll('dialog.sheet[open]');
      const topSheet = openSheets[openSheets.length - 1];
      if (!topSheet) return;
      const scroller = findScrollableInDialog(event.target, topSheet);
      const currentY = event.touches[0].clientY;
      const deltaY = currentY - touchStartY;
      touchStartY = currentY;
      if (!scroller) {
        event.preventDefault();
        return;
      }
      const atTop = scroller.scrollTop <= 0 && deltaY > 0;
      const atBottom =
        scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && deltaY < 0;
      if (atTop || atBottom) event.preventDefault();
    };
    const onWheel = (event: WheelEvent) => {
      freezeNow();
      const openSheets = document.querySelectorAll('dialog.sheet[open]');
      const topSheet = openSheets[openSheets.length - 1];
      if (!topSheet) return;
      const scroller = findScrollableInDialog(event.target, topSheet);
      if (!scroller) {
        event.preventDefault();
        return;
      }
      const atTop = scroller.scrollTop <= 0 && event.deltaY < 0;
      const atBottom =
        scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 1 && event.deltaY > 0;
      if (atTop || atBottom) event.preventDefault();
    };
    const onFocusIn = (event: FocusEvent) => {
      if (event.target instanceof Element && event.target.matches('input, textarea, [contenteditable]')) {
        freezeNow();
      }
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    document.addEventListener('touchstart', onTouchStart, { passive: true });
    document.addEventListener('touchmove', onTouchMove, { passive: false });
    document.addEventListener('wheel', onWheel, { passive: false });
    document.addEventListener('focusin', onFocusIn, true);
    releaseListeners = () => {
      window.removeEventListener('scroll', onScroll);
      document.removeEventListener('touchstart', onTouchStart);
      document.removeEventListener('touchmove', onTouchMove);
      document.removeEventListener('wheel', onWheel);
      document.removeEventListener('focusin', onFocusIn, true);
    };
  }
  lockCount += 1;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    lockCount -= 1;
    if (lockCount === 0) {
      releaseListeners?.();
      releaseListeners = null;
    }
  };
}

export function closeDialog(dialog: HTMLDialogElement | null): void {
  if (!dialog?.open) return;
  dialog.returnValue = CLOSED_BY_WALLO;
  dialog.close();
}

/**
 * Opens a mounted native `<dialog>`, which keeps the focus inside, and returns the focus to
 * its opener when it is closed or unmounted. `close` closes it whatever it holds, for example
 * once it is saved. What the user does to leave it goes through ModalDialog.
 */
export function useModalDialog() {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    const unlock = dialog.classList.contains('sheet') ? lockPhoneBackgroundScroll() : () => {};

    if (!dialog.open) {
      const active = document.activeElement;
      if (active instanceof HTMLElement && !dialog.contains(active)) {
        openerRef.current = active;
      }
      dialog.showModal();
      // The first control may be far below: start at the beginning all the same.
      dialog.scrollTop = 0;
    }

    const handleClose = () => {
      // Wait a microtask: ModalDialog may immediately re-open the dialog when asking to leave.
      queueMicrotask(() => {
        if (!dialog.open) unlock();
      });
    };
    dialog.addEventListener('close', handleClose);

    return () => {
      dialog.removeEventListener('close', handleClose);
      unlock();
      const opener = openerRef.current;
      const active = document.activeElement;
      if (
        !dialog.isConnected &&
        opener?.isConnected &&
        (!active || active === document.body || active === document.documentElement)
      ) {
        opener.focus();
      }
    };
  }, []);

  const close = useCallback(() => closeDialog(dialogRef.current), []);

  return { dialogRef, titleId, close };
}
