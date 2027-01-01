'use client';

import { useState } from 'react';
import type { SavingsSummary } from '@/types';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { SAVINGS_NAMES, savingsRisk, savingsSource } from '@/lib/savings';
import { CorrectSavingsDialog } from './CorrectSavingsDialog';

interface SavingsCardProps {
  savings: SavingsSummary;
  /** Currency of the totals, shown below the balances held in another one. */
  mainCurrency: string;
}

/** What there is in a savings product of Revolut, next to the accounts. */
export function SavingsCard({ savings, mainCurrency }: SavingsCardProps) {
  const [correcting, setCorrecting] = useState(false);
  const risk = savingsRisk(savings);

  return (
    <article className="flex flex-col rounded-2xl bg-white p-5 shadow-card-md">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-bold text-[#303333]">{SAVINGS_NAMES[savings.product]}</h3>
          <p className="mt-0.5 truncate text-xs text-[#5d605f]">{savings.bank_name}</p>
        </div>
        <span className="shrink-0 rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-semibold text-amber-700">
          {savings.currency}
        </span>
      </div>

      <p className="mt-3 text-xs text-[#5d605f]">{savingsSource(savings)}</p>
      {risk && <p className="mt-1 text-xs text-[#5d605f]">{risk}</p>}

      <p className="mt-4 text-2xl font-extrabold tabular-nums text-[#303333]">
        <Amount value={savings.balance} currency={savings.currency} />
      </p>
      <ConvertedAmount
        held={savings.currency}
        converted={savings.converted_balance}
        currency={mainCurrency}
        as="p"
        className="mt-0.5 text-sm font-medium tabular-nums text-[#5d605f]"
      />

      <div className="mt-auto pt-4">
        <button
          type="button"
          onClick={() => setCorrecting(true)}
          className="rounded text-xs font-semibold text-[#0060ad] outline-none hover:underline focus-visible:ring-2 focus-visible:ring-[#0060ad]/40"
        >
          Corregir saldo
        </button>
      </div>
      {correcting && (
        <CorrectSavingsDialog savings={savings} onClose={() => setCorrecting(false)} />
      )}
    </article>
  );
}
