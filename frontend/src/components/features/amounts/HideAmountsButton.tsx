'use client';

import { useHiddenAmounts } from '@/hooks/useHiddenAmounts';
import { toggleAmounts } from './toggle-amounts';

/**
 * Header button that toggles privacy mode for all monetary amounts in this browser.
 * The accessible name stays fixed; `aria-pressed` communicates the current state.
 */
export function HideAmountsButton() {
  const hidden = useHiddenAmounts();

  return (
    <button
      type="button"
      onClick={() => toggleAmounts()}
      aria-pressed={hidden}
      aria-label="Ocultar importes"
      title="Ocultar importes"
      className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad] focus-visible:ring-offset-2 motion-reduce:transition-none movil:h-11 movil:w-11 movil:rounded-xl movil:[&>svg]:h-[21px] movil:[&>svg]:w-[21px] ${
        hidden
          ? 'bg-[#e8f0f8] text-[#0060ad]'
          : 'text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333]'
      }`}
    >
      <svg
        width="17"
        height="17"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M2.06 12.35a1 1 0 0 1 0-.7 10.75 10.75 0 0 1 19.88 0 1 1 0 0 1 0 .7 10.75 10.75 0 0 1-19.88 0" />
        <circle cx="12" cy="12" r="3" />
        <path
          d="M2 2l20 20"
          style={{
            strokeDasharray: 30,
            strokeDashoffset: hidden ? 0 : 30,
          }}
          className="transition-[stroke-dashoffset] duration-200 ease-out motion-reduce:transition-none"
        />
      </svg>
    </button>
  );
}
