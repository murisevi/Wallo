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
    function handleResize() {
      measure();
      // The sheet is shorter now: what the user is writing has to stay in sight.
      const field = document.activeElement;
      if (field?.closest('dialog.sheet')) field.scrollIntoView({ block: 'nearest' });
    }

    // The keyboard of the login page may have left it raised before this page existed.
    measure();
    viewport.addEventListener('resize', handleResize);
    viewport.addEventListener('scroll', measure);
    window.addEventListener('scroll', measure, { passive: true });
    window.addEventListener('pageshow', measure);
    document.addEventListener('visibilitychange', measure);
    document.addEventListener('focusout', measure);
    return () => {
      viewport.removeEventListener('resize', handleResize);
      viewport.removeEventListener('scroll', measure);
      window.removeEventListener('scroll', measure);
      window.removeEventListener('pageshow', measure);
      document.removeEventListener('visibilitychange', measure);
      document.removeEventListener('focusout', measure);
      for (const name of VARIABLES) style.removeProperty(name);
    };
  }, []);
}
