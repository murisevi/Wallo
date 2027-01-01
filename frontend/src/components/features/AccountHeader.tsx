import type { ConnectedAccount } from '@/types';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { maskIban, relativeTime } from '@/lib/format';

interface AccountHeaderProps {
  account: ConnectedAccount;
  /** Currency of the totals, shown below a balance held in another one. */
  mainCurrency: string;
}

/** Title of the page of movements when it shows those of one account. */
export function AccountHeader({ account, mainCurrency }: AccountHeaderProps) {
  const { balance_amount: balance, currency } = account;
  const { name } = useAmountText();
  const details = [account.name && name(account.name), account.iban && maskIban(account.iban)].filter(Boolean);

  return (
    <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
      <div className="min-w-0">
        <h1 className="flex flex-wrap items-center gap-x-3 gap-y-1 text-3xl font-extrabold tracking-tight text-[#303333]">
          {account.bank_name}
          <span className="rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-semibold tracking-normal text-amber-700">
            {currency}
          </span>
        </h1>
        <p className="mt-1 text-sm text-[#5d605f]">{details.join(' · ')}</p>
      </div>

      <div className="sm:text-right">
        <p className="text-xs text-[#5d605f]">
          Saldo · Actualizado {relativeTime(account.last_synced_at).toLowerCase()}
        </p>
        <p
          className={`text-3xl font-extrabold tabular-nums ${
            Number(balance) < 0 ? 'text-red-500' : 'text-[#303333]'
          }`}
        >
          <Amount value={balance} currency={currency} />
        </p>
        <ConvertedAmount
          held={currency}
          converted={account.converted_balance}
          currency={mainCurrency}
          as="p"
          className="text-sm font-medium tabular-nums text-[#5d605f]"
        />
      </div>
    </div>
  );
}

/** What a phone shows of the account: which one it is, its tab says it. */
export function AccountBalance({ account, mainCurrency }: AccountHeaderProps) {
  const { balance_amount: balance, currency } = account;
  return (
    <div className="flex items-center justify-between gap-3 rounded-2xl bg-white px-3.5 py-2.5 shadow-card">
      <div className="min-w-0 text-[12.5px] text-[#5d605f]">
        <p className="text-sm font-bold text-[#303333]">Saldo</p>
        <p>Actualizado {relativeTime(account.last_synced_at).toLowerCase()}</p>
      </div>
      <div className="shrink-0 text-right tabular-nums">
        <p
          className={`text-lg font-extrabold ${
            Number(balance) < 0 ? 'text-red-600' : 'text-[#303333]'
          }`}
        >
          <Amount value={balance} currency={currency} />
        </p>
        <ConvertedAmount
          held={currency}
          converted={account.converted_balance}
          currency={mainCurrency}
          as="p"
          className="text-xs text-[#5d605f]"
        />
      </div>
    </div>
  );
}
