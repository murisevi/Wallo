'use client';

import { useEffect, useRef } from 'react';
import type { ConnectedAccount } from '@/types';
import { accountLabel } from '@/lib/format';

interface AccountTabsProps {
  accounts: ConnectedAccount[];
  /** Undefined for all of them. */
  selectedId: string | undefined;
  onSelect: (accountId: string | undefined) => void;
  /** The user is about to choose an account. */
  onIntent: (accountId: string | undefined) => void;
}

/** Choose whose movements to see: those of one account or those of all. */
export function AccountTabs({ accounts, selectedId, onSelect, onIntent }: AccountTabsProps) {
  const selectedRef = useRef<HTMLButtonElement>(null);

  // On a phone they do not all fit, and the selected one may be out of sight.
  useEffect(() => {
    selectedRef.current?.scrollIntoView({ block: 'nearest', inline: 'center' });
  }, [selectedId]);

  const tabs = [
    { id: undefined, title: 'Todas', detail: `${accounts.length} cuentas` },
    ...accounts.map((account) => ({
      id: account.id,
      title: account.bank_name,
      detail: accountLabel(account),
    })),
  ];

  return (
    <div
      role="group"
      aria-label="Cuenta"
      className="-mx-4 flex gap-2 overflow-x-auto px-4 py-1 [scrollbar-width:none] sm:-mx-6 sm:px-6 movil:-mx-4 movil:px-4 lg:mx-0 lg:flex-wrap lg:px-0"
    >
      {tabs.map(({ id, title, detail }) => {
        const active = id === selectedId;
        return (
          <button
            key={id ?? 'all'}
            ref={active ? selectedRef : undefined}
            type="button"
            aria-pressed={active}
            onClick={() => onSelect(id)}
            onPointerEnter={() => onIntent(id)}
            onFocus={() => onIntent(id)}
            className={`shrink-0 rounded-xl px-4 py-2 movil:flex movil:min-h-11 movil:items-center movil:gap-1.5 movil:px-3.5 movil:py-0 text-left outline-none transition-colors focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 ${
              active
                ? 'bg-[#0060ad] text-white'
                : 'bg-white text-[#303333] shadow-card hover:bg-[#e8f0f8]'
            }`}
          >
            <span className="block max-w-48 truncate text-sm font-bold">{title}</span>
            <span
              className={`block text-xs tabular-nums ${id ? '' : 'movil:hidden'} ${active ? 'text-white/80' : 'text-[#5d605f]'}`}
            >
              {detail}
            </span>
          </button>
        );
      })}
    </div>
  );
}
