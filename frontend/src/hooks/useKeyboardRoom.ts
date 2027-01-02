'use client';

import { useEffect } from 'react';
import { bottomBarOver, keyboardOver, raisedBy } from '@/lib/keyboard';

const VARIABLES = ['--keyboard', '--visible-height', '--lift-top', '--lift-bottom'] as const;
/** Below this visible height (e.g. portrait iPhone with keyboard), shrink margins and grabber. */
const COMPACT_HEIGHT_PX = 420;
/** Below this (phone on its side with keyboard), scroll the whole sheet so the field still fits. */
const CRAMPED_HEIGHT_PX = 180;

/** Only a field brings up the keyboard: without one, iOS may still say that it is there. */
function isWriting(): boolean {
  return !!document.activeElement?.matches('input, textarea, [contenteditable]');
}

/**
 * Scroll only the sheet's own scroll container (never the background page) so that the focused
 * field stays completely visible between the header and the bottom actions.
 */
function scrollFieldIntoSheet(field: Element): void {
  const dialog = field.closest('dialog.sheet');
  if (!dialog) return;
  const body = dialog.querySelector<HTMLElement>('.sheet-body');
  const scroller =
    body && /auto|scroll/.test(getComputedStyle(body).overflowY) && body.scrollHeight > body.clientHeight
      ? body
      : dialog;
  const box = field.getBoundingClientRect();
  const area = scroller.getBoundingClientRect();
  const pad = Math.min(12, Math.max(0, (area.height - box.height) / 2));
  if (box.top < area.top + pad) {
    scroller.scrollTop -= Math.ceil(area.top + pad - box.top);
  } else if (box.bottom > area.bottom - pad) {
    scroller.scrollTop += Math.ceil(box.bottom - (area.bottom - pad));
  }
}

function setFlag(root: HTMLElement, attr: string, on: boolean): void {
  if (on) {
    if (root.getAttribute(attr) !== 'true') root.setAttribute(attr, 'true');
  } else if (root.hasAttribute(attr)) {
    root.removeAttribute(attr);
  }
}

/**
 * Tell globals.css what the keyboard or a floating browser bar leaves free, so that no sheet is
 * behind either, and how much iOS has raised by mistake what is fixed, so that it goes back.
 */
export function useKeyboardRoom(): void {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    const { style } = root;
    const isInstalled = (navigator as { standalone?: boolean }).standalone === true;

    // Measures the exact containing-block height of position:fixed (<dialog>) and 100dvh,
    // which can differ from window.innerHeight in iOS Safari / SFSafariViewController.
    const fixedProbe = document.createElement('div');
    fixedProbe.setAttribute('aria-hidden', 'true');
    fixedProbe.style.cssText =
      'position:fixed;top:0;bottom:0;left:0;width:0;visibility:hidden;pointer-events:none';
    const dvhProbe = document.createElement('div');
    dvhProbe.setAttribute('aria-hidden', 'true');
    dvhProbe.style.cssText =
      'position:fixed;top:0;left:0;width:0;height:100dvh;visibility:hidden;pointer-events:none';
    document.body.append(fixedProbe, dvhProbe);

    function measure() {
      if (!viewport) return;
      const fixedHeight = Math.round(fixedProbe.getBoundingClientRect().height) || window.innerHeight;
      const dvhHeight = Math.round(dvhProbe.getBoundingClientRect().height) || window.innerHeight;
      const effectiveViewport = {
        height: Math.min(viewport.height, dvhHeight),
        offsetTop: viewport.offsetTop,
        scale: viewport.scale,
      };
      const keyboard = isWriting() ? keyboardOver(fixedHeight, viewport) : null;
      const floatingBar = !keyboard && !isInstalled ? bottomBarOver(fixedHeight, effectiveViewport) : null;
      const bottomCover = keyboard ?? floatingBar;
      const raised = raisedBy(viewport);
      // Under the page, a browser has its own bar: there the menu and the sheets stay above
      // it, and only the installed app takes them down to the edge.
      const isAboveBar = raised > 0 && !isInstalled;
      const height = bottomCover
        ? bottomCover.visible
        : isAboveBar
          ? fixedHeight - raised
          : null;
      const values = {
        '--keyboard': bottomCover && bottomCover.hidden,
        '--visible-height': height,
        '--lift-top': raised || null,
        // With the keyboard or floating bar, --keyboard already accounts for the bottom edge.
        '--lift-bottom': isInstalled && !bottomCover ? raised || null : null,
      };
      for (const name of VARIABLES) {
        const value = values[name] === null ? '' : `${values[name]}px`;
        if (style.getPropertyValue(name) !== value) style.setProperty(name, value);
      }
      const visible = height ?? Math.round(viewport.height);
      setFlag(root, 'data-sheet-keyboard', Boolean(keyboard));
      setFlag(root, 'data-sheet-compact', Boolean(keyboard && visible < COMPACT_HEIGHT_PX));
      setFlag(root, 'data-sheet-cramped', Boolean(keyboard && visible < CRAMPED_HEIGHT_PX));
    }
    function keepFieldInSight() {
      measure();
      // The sheet may be shorter now: what the user is writing has to stay in sight.
      const field = document.activeElement;
      if (isWriting() && field) scrollFieldIntoSheet(field);
    }
    // From one field to the next the focus goes through the page, with the keyboard still up.
    let settled: ReturnType<typeof setTimeout> | undefined;
    // A finger on a button takes the focus from the field before the click. If the sheet moved
    // in between, the click would be on something else: it waits until the finger is done.
    let isPressing = false;
    let afterPress: (() => void) | null = null;
    function handlePress() {
      isPressing = true;
      afterPress = null;
    }
    function handleRelease() {
      isPressing = false;
      if (!afterPress) return;
      clearTimeout(settled);
      settled = setTimeout(afterPress);
    }
    function handleFocusIn() {
      if (isPressing) afterPress = keepFieldInSight;
      else keepFieldInSight();
    }
    function handleFocusOut() {
      if (isPressing) {
        afterPress = measure;
        return;
      }
      clearTimeout(settled);
      settled = setTimeout(measure);
    }

    // The keyboard of the login page may have left it raised before this page existed.
    measure();
    viewport.addEventListener('resize', keepFieldInSight);
    viewport.addEventListener('scroll', keepFieldInSight);
    window.addEventListener('scroll', measure, { passive: true });
    window.addEventListener('resize', measure, { passive: true });
    window.addEventListener('pageshow', measure);
    document.addEventListener('visibilitychange', measure);
    document.addEventListener('focusin', handleFocusIn);
    document.addEventListener('focusout', handleFocusOut);
    document.addEventListener('mousedown', handlePress, true);
    document.addEventListener('mouseup', handleRelease, true);
    return () => {
      clearTimeout(settled);
      viewport.removeEventListener('resize', keepFieldInSight);
      viewport.removeEventListener('scroll', keepFieldInSight);
      window.removeEventListener('scroll', measure);
      window.removeEventListener('resize', measure);
      window.removeEventListener('pageshow', measure);
      document.removeEventListener('visibilitychange', measure);
      document.removeEventListener('focusin', handleFocusIn);
      document.removeEventListener('focusout', handleFocusOut);
      document.removeEventListener('mousedown', handlePress, true);
      document.removeEventListener('mouseup', handleRelease, true);
      fixedProbe.remove();
      dvhProbe.remove();
      for (const name of VARIABLES) style.removeProperty(name);
      root.removeAttribute('data-sheet-keyboard');
      root.removeAttribute('data-sheet-compact');
      root.removeAttribute('data-sheet-cramped');
    };
  }, []);
}
