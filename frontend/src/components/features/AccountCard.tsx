import { ChevronRight } from 'lucide-react';
import type { AccountSummary } from '@/types';
import NavLinkWithPrefetch from '@/components/features/NavLinkWithPrefetch';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { maskIban } from '@/lib/format';
import { transactionsHref } from '@/lib/transaction-filters';

interface AccountCardProps {
  account: AccountSummary;
  /** Currency of the totals, shown below the balances held in another one. */
  mainCurrency: string;
}

/** The balance of an account, and the way to its movements. */
export function AccountCard({ account, mainCurrency }: AccountCardProps) {
  const { name } = useAmountText();
  const isNegative = account.balance != null && parseFloat(account.balance) < 0;

  return (
    <NavLinkWithPrefetch
      href={transactionsHref({ accountId: account.id })}
      className="group flex flex-col rounded-2xl bg-white p-5 shadow-card-md outline-none transition-shadow hover:shadow-card-lg focus-visible:ring-2 focus-visible:ring-[#0060ad]/40"
    >
      {/* Header row: bank name + currency badge */}
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-sm font-bold text-[#303333]">{account.bank_name}</p>
          {account.name && (
            <p className="mt-0.5 truncate text-xs text-[#5d605f]">{name(account.name)}</p>
          )}
        </div>
        <span className="shrink-0 rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-semibold text-amber-700">
          {account.currency}
        </span>
      </div>

      {/* Masked IBAN */}
      <p className="mt-3 font-mono text-xs tracking-widest text-[#5d605f]">
        {maskIban(account.iban)}
      </p>

      {/* Balance */}
      <p
        className={`mt-4 text-2xl font-extrabold tabular-nums ${
          isNegative ? 'text-red-500' : 'text-[#303333]'
        }`}
      >
        <Amount value={account.balance} currency={account.currency} />
      </p>
      <ConvertedAmount
        held={account.currency}
        converted={account.converted_balance}
        currency={mainCurrency}
        as="p"
        className="mt-0.5 text-sm font-medium tabular-nums text-[#5d605f]"
      />

      <p className="mt-auto flex items-center gap-0.5 pt-4 text-xs font-semibold text-[#0060ad]">
        Ver movimientos
        <ChevronRight size={14} className="transition-transform group-hover:translate-x-0.5" />
      </p>
    </NavLinkWithPrefetch>
  );
}
