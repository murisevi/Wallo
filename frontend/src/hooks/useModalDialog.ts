'use client';

import { useCallback, useEffect, useId, useRef } from 'react';

/** What a dialog says when it is Wallo that closes it, and not the browser by itself. */
export const CLOSED_BY_WALLO = 'closed';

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

    if (!dialog.open) {
      const active = document.activeElement;
      if (active instanceof HTMLElement && !dialog.contains(active)) {
        openerRef.current = active;
      }
      dialog.showModal();
      // The first control may be far below: start at the beginning all the same.
      dialog.scrollTop = 0;
    }

    return () => {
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
