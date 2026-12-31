'use client';

import { useEffect } from 'react';
import { keyboardOver } from '@/lib/keyboard';

/** Tell the sheets (globals.css) what the keyboard leaves free, so that none is behind it. */
export function useKeyboardRoom(): void {
  useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const { style } = document.documentElement;

    function forget() {
      style.removeProperty('--keyboard');
      style.removeProperty('--visible-height');
    }
    function measure() {
      const keyboard = viewport && keyboardOver(window.innerHeight, viewport);
      if (!keyboard) return forget();
      style.setProperty('--keyboard', `${keyboard.hidden}px`);
      style.setProperty('--visible-height', `${keyboard.visible}px`);
    }
    function handleResize() {
      measure();
      // The sheet is shorter now: what the user is writing has to stay in sight.
      const field = document.activeElement;
      if (field?.closest('dialog.sheet')) field.scrollIntoView({ block: 'nearest' });
    }

    viewport.addEventListener('resize', handleResize);
    viewport.addEventListener('scroll', measure);
    return () => {
      viewport.removeEventListener('resize', handleResize);
      viewport.removeEventListener('scroll', measure);
      forget();
    };
  }, []);
}
