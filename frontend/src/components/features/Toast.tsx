'use client';

import { Check, RotateCcw, X } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';

/** On a computer each page keeps the look that it had. On a phone they are the same. */
const LOOKS = {
  standard: {
    box: 'rounded-2xl px-5 py-3.5 font-medium',
    icon: '',
    success: 'bg-[#1a3a1a]',
    error: 'bg-red-600',
  },
  movements: {
    box: 'rounded-xl px-5 py-3 font-semibold',
    icon: 'hidden movil:block',
    success: 'bg-[#1a6b3c]',
    error: 'bg-red-600',
  },
  recurring: {
    box: 'left-6 rounded-2xl px-5 py-3.5 font-medium sm:left-auto',
    icon: 'hidden movil:block',
    success: 'bg-[#1a3a1a]',
    error: 'bg-red-700',
  },
};

export interface ToastProps {
  message: string;
  type: 'success' | 'error';
  /** Why it failed, apart from what did. */
  reason?: string;
  onClose: () => void;
  onUndo?: () => void;
  look?: keyof typeof LOOKS;
  /** In a PhoneSheet, which covers the page and its notices: it says where. */
  isInSheet?: boolean;
}

const ON_PAGE =
  'fixed right-6 bottom-6 z-50 movil:right-(--gutter-right) movil:bottom-[calc(var(--tab-bar)+var(--safe-bottom)+0.75rem)] movil:left-(--gutter-left) movil:mx-auto movil:translate-y-(--lift-bottom) movil:max-w-lg';

/** On a phone, above the menu and from side to side. */
export function Toast({ message, type, reason, onClose, onUndo, look = 'standard', isInSheet = false }: ToastProps) {
  const { sentence, problem } = useAmountText();
  const { box, icon, ...colors } = LOOKS[look];
  const Icon = type === 'success' ? Check : X;
  return (
    <div
      role={type === 'error' ? 'alert' : 'status'}
      className={`${isInSheet ? '' : ON_PAGE} flex items-center gap-3 text-sm text-white shadow-lg transition-all ${box} ${colors[type]} movil:rounded-2xl movil:py-1 movil:pr-1 movil:pl-4 movil:font-medium`}
    >
      <Icon size={15} aria-hidden="true" className={`shrink-0 ${icon}`} />
      <span className="movil:min-w-0 movil:flex-1 movil:py-2.5">
        {type === 'error' ? problem(message) : sentence(message)}
        {reason && ` ${problem(reason)}`}
      </span>
      {onUndo && (
        <button
          type="button"
          onClick={onUndo}
          className="inline-flex items-center gap-1 rounded-lg bg-white/15 px-2.5 py-1 text-xs font-bold text-white hover:bg-white/25 movil:min-h-11 movil:px-3"
        >
          <RotateCcw size={12} />
          Deshacer
        </button>
      )}
      <button
        type="button"
        onClick={onClose}
        aria-label="Cerrar aviso"
        className={`opacity-70 hover:opacity-100 movil:ml-0 movil:flex movil:h-11 movil:w-11 movil:shrink-0 movil:items-center movil:justify-center ${look === 'standard' ? 'ml-1' : ''}`}
      >
        <X size={look === 'standard' ? 13 : 14} />
      </button>
    </div>
  );
}
