'use client';

import { useEffect } from 'react';
import { keyboardOver, raisedBy } from '@/lib/keyboard';

const VARIABLES = ['--keyboard', '--visible-height', '--lift-top', '--lift-bottom'] as const;

/** Only a field brings up the keyboard: without one, iOS may still say that it is there. */
function isWriting(): boolean {
  return !!document.activeElement?.matches('input, textarea, [contenteditable]');
}

/**
 * Tell globals.css what the keyboard leaves free, so that no sheet is behind it, and how much
 * iOS has raised by mistake what is fixed, so that it goes back to its place.
 */
export function useKeyboardRoom(): void {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const { style } = document.documentElement;
    const isInstalled = (navigator as { standalone?: boolean }).standalone === true;

    function measure() {
      if (!viewport) return;
      const keyboard = isWriting() ? keyboardOver(window.innerHeight, viewport) : null;
      const raised = raisedBy(viewport);
      // Under the page, a browser has its own bar: there the menu and the sheets stay above
      // it, and only the installed app takes them down to the edge.
      const isAboveBar = raised > 0 && !isInstalled;
      const height = keyboard ? keyboard.visible : isAboveBar ? window.innerHeight - raised : null;
      const values = {
        '--keyboard': keyboard && keyboard.hidden,
        '--visible-height': height,
        '--lift-top': raised || null,
        // With the keyboard, --keyboard already takes it into account.
        '--lift-bottom': isInstalled && !keyboard ? raised || null : null,
      };
      for (const name of VARIABLES) {
        const value = values[name] === null ? '' : `${values[name]}px`;
        if (style.getPropertyValue(name) !== value) style.setProperty(name, value);
      }
    }
    function keepFieldInSight() {
      measure();
      // The sheet may be shorter now: what the user is writing has to stay in sight.
      const field = document.activeElement;
      if (isWriting() && field?.closest('dialog.sheet')) field.scrollIntoView({ block: 'nearest' });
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
    viewport.addEventListener('scroll', measure);
    window.addEventListener('scroll', measure, { passive: true });
    window.addEventListener('pageshow', measure);
    document.addEventListener('visibilitychange', measure);
    document.addEventListener('focusin', handleFocusIn);
    document.addEventListener('focusout', handleFocusOut);
    document.addEventListener('mousedown', handlePress, true);
    document.addEventListener('mouseup', handleRelease, true);
    return () => {
      clearTimeout(settled);
      viewport.removeEventListener('resize', keepFieldInSight);
      viewport.removeEventListener('scroll', measure);
      window.removeEventListener('scroll', measure);
      window.removeEventListener('pageshow', measure);
      document.removeEventListener('visibilitychange', measure);
      document.removeEventListener('focusin', handleFocusIn);
      document.removeEventListener('focusout', handleFocusOut);
      document.removeEventListener('mousedown', handlePress, true);
      document.removeEventListener('mouseup', handleRelease, true);
      for (const name of VARIABLES) style.removeProperty(name);
    };
  }, []);
}
