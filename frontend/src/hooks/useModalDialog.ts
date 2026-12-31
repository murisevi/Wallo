'use client';

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  type MouseEvent,
  type PointerEvent,
} from 'react';

/**
 * Manages a mounted native `<dialog>`: owns focus while open, closes with Escape,
 * returns focus to its opener when closed or unmounted, and ignores backdrop
 * clicks that started inside the dialog (e.g. dragging to select text).
 */
export function useModalDialog() {
  const titleId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const pointerDownOnBackdrop = useRef(false);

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

  const close = useCallback(() => {
    const dialog = dialogRef.current;
    if (dialog?.open) dialog.close();
  }, []);

  const onPointerDown = useCallback((event: PointerEvent<HTMLDialogElement>) => {
    pointerDownOnBackdrop.current = event.target === dialogRef.current;
  }, []);

  const onClick = useCallback(
    (event: MouseEvent<HTMLDialogElement>) => {
      const startedOnBackdrop = pointerDownOnBackdrop.current;
      pointerDownOnBackdrop.current = false;
      if (startedOnBackdrop && event.target === dialogRef.current) {
        close();
      }
    },
    [close],
  );

  return { dialogRef, titleId, close, backdropProps: { onPointerDown, onClick } };
}
