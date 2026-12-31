'use client';

import { createContext, useContext, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ChevronLeft, type LucideIcon } from 'lucide-react';
import { HideAmountsButton } from '@/components/features/amounts';

const ICON_BUTTON =
  'flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-[#5d605f] active:bg-[#30333312] disabled:opacity-40';

const ActionSlot = createContext<HTMLElement | null>(null);

/** Where the header leaves room for the action of each page: see HeaderAction. */
export function ActionSlotProvider({
  slot,
  children,
}: {
  slot: HTMLElement | null;
  children: ReactNode;
}) {
  return <ActionSlot value={slot}>{children}</ActionSlot>;
}

interface MobileHeaderProps {
  title: string;
  /** Inicio: a smaller title, on the green that goes on in the page. */
  isHome: boolean;
  /** In the sections that open from "Más", the way back to it. */
  onBack?: () => void;
  onSlot: (slot: HTMLElement | null) => void;
}

/**
 * The title is not a heading: the h1 of each page is still there, only that a phone does
 * not show it. Its colour is solid because Safari paints the strip of the clock with it.
 */
export function MobileHeader({ title, isHome, onBack, onSlot }: MobileHeaderProps) {
  return (
    <header
      className={`sticky top-0 z-20 hidden translate-y-(--lift-top) pt-(--safe-top) pr-[max(0.375rem,var(--safe-right))] movil:block ${
        onBack ? 'pl-[max(0.25rem,var(--safe-left))]' : 'pl-(--gutter-left)'
      } ${isHome ? 'bg-[#e8f5ee]' : 'bg-[#faf9f8]'}`}
    >
      <div className="flex h-12 items-center">
        {onBack && (
          <button type="button" onClick={onBack} aria-label="Volver a Más" className={ICON_BUTTON}>
            <ChevronLeft size={24} aria-hidden="true" />
          </button>
        )}
        <p
          className={`min-w-0 flex-1 truncate ${
            isHome
              ? 'text-base font-bold text-[#1a3a2a]'
              : 'text-[1.4375rem] font-extrabold tracking-tight text-[#303333]'
          }`}
        >
          {title}
        </p>
        <div ref={onSlot} className="flex" />
        <HideAmountsButton />
      </div>
    </header>
  );
}

interface HeaderActionProps {
  label: string;
  icon: LucideIcon;
  onClick: () => void;
  disabled?: boolean;
  /** A dot on it, for example when there are filters. */
  isOn?: boolean;
}

/** The main action of a page, in the header of a phone. A computer has it in the page. */
export function HeaderAction({ label, icon: Icon, onClick, disabled, isOn }: HeaderActionProps) {
  const slot = useContext(ActionSlot);
  if (!slot) return null;
  return createPortal(
    <button type="button" aria-label={label} onClick={onClick} disabled={disabled} className={`relative ${ICON_BUTTON}`}>
      <Icon size={22} aria-hidden="true" />
      {isOn && (
        <span className="absolute top-2 right-2 h-2.5 w-2.5 rounded-full border-2 border-[#faf9f8] bg-[#0060ad]" />
      )}
    </button>,
    slot,
  );
}
