import type { ReactNode } from 'react';

interface UpdatingAreaProps {
  /** True while the content still belongs to the previous page or period. */
  updating: boolean;
  className?: string;
  children: ReactNode;
}

/**
 * Keeps the previous content in place while the new one arrives, so that the page does
 * not jump, but dimmed and labelled: its figures are not those of the new selection.
 */
export function UpdatingArea({ updating, className = '', children }: UpdatingAreaProps) {
  return (
    <div className={`relative ${className}`} aria-busy={updating}>
      {updating && (
        <span
          role="status"
          className="absolute left-1/2 top-3 z-10 -translate-x-1/2 rounded-full bg-[#303333] px-3 py-1 text-xs font-semibold text-white shadow-lg"
        >
          Actualizando…
        </span>
      )}
      <div
        className={`transition-opacity duration-150 ${
          updating ? 'pointer-events-none opacity-30' : ''
        }`}
      >
        {children}
      </div>
    </div>
  );
}
