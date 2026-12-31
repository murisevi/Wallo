'use client';

import type { ReactNode } from 'react';
import { X } from 'lucide-react';
import { useModalDialog } from '@/hooks/useModalDialog';

interface PhoneSheetProps {
  title: string;
  /** To move the focus to the title from outside. */
  titleId?: string;
  onClose: () => void;
  children: ReactNode;
  /** Its buttons, always in sight at the bottom. */
  actions?: ReactNode;
  /** A <Toast isInSheet>: the page cannot show it, because the sheet covers it. */
  notice?: ReactNode;
}

/** What comes up from the bottom of a phone, for what a computer shows in the page. */
export function PhoneSheet({ title, titleId, onClose, children, actions, notice }: PhoneSheetProps) {
  const { dialogRef, titleId: ownId, close, backdropProps } = useModalDialog();
  const headingId = titleId ?? ownId;
  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={headingId}
      onClose={(event) => {
        // In React it also comes from a dialog opened inside, such as a new recurring charge.
        if (event.target === event.currentTarget) onClose();
      }}
      {...backdropProps}
      className="sheet m-auto w-full max-w-md rounded-2xl bg-[#faf9f8] p-0 text-left shadow-xl [--sheet-color:#faf9f8] backdrop:bg-black/40"
    >
      <div className="sheet-head flex items-center justify-between">
        <h2
          id={headingId}
          tabIndex={-1}
          className="text-lg font-extrabold text-[#303333] outline-none"
        >
          {title}
        </h2>
        <button type="button" onClick={close} aria-label="Cerrar" className="text-[#5d605f]">
          <X size={22} aria-hidden="true" />
        </button>
      </div>
      <div
        className={`px-(--sheet-x) ${actions ? '' : 'pb-[calc(1.25rem+var(--sheet-bottom))]'}`}
      >
        {children}
        {actions && <div className="sheet-actions">{actions}</div>}
        {notice && (
          <div className="sticky bottom-[calc(var(--sheet-bottom)+0.75rem)] z-20 h-0">
            <div className="absolute inset-x-0 bottom-0">{notice}</div>
          </div>
        )}
      </div>
    </dialog>
  );
}
