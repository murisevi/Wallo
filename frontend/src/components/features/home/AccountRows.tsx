'use client';

import { useState } from 'react';
import { PiggyBank } from 'lucide-react';
import { Amount, ConvertedAmount } from '@/components/features/amounts';
import { PhoneRow, ROW_TARGET } from '@/components/features/mobile/PhoneList';
import { PhoneSheet } from '@/components/features/mobile/PhoneSheet';
import NavLinkWithPrefetch from '@/components/features/NavLinkWithPrefetch';
import { CorrectSavingsDialog } from '@/components/features/savings/CorrectSavingsDialog';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { SAVINGS_NAMES, savingsRisk, savingsSource } from '@/lib/savings';
import { transactionsHref } from '@/lib/transaction-filters';
import type { AccountSummary, SavingsSummary } from '@/types';

const ICON =
  'flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#e8f0f8] font-bold text-[#0060ad]';

interface BelowBalanceProps {
  held: string;
  balance: string | null;
  converted: string | null;
  mainCurrency: string;
}

/** What a balance in another currency is worth, or that it is not in the totals. */
function BelowBalance({ held, balance, converted, mainCurrency }: BelowBalanceProps) {
  if (held === mainCurrency || balance === null) return null;
  if (converted === null) return <>Sin tipo de cambio</>;
  return <ConvertedAmount held={held} converted={converted} currency={mainCurrency} />;
}

interface AccountRowProps {
  account: AccountSummary;
  mainCurrency: string;
}

/** An account in Inicio on a phone, and the way to its movements. */
export function AccountRow({ account, mainCurrency }: AccountRowProps) {
  const { name } = useAmountText();
  const { iban, balance, currency } = account;
  const details = [iban && `·· ${iban.trim().slice(-4)}`, account.name && name(account.name)];
  return (
    <li className="group/row">
      <NavLinkWithPrefetch href={transactionsHref({ accountId: account.id })} className={ROW_TARGET}>
        <PhoneRow
          icon={
            <span aria-hidden="true" className={ICON}>
              {account.bank_name.trim().charAt(0).toUpperCase()}
            </span>
          }
          title={account.bank_name}
          detail={details.filter(Boolean).join(' · ')}
          value={<Amount value={balance} currency={currency} />}
          valueClassName={Number(balance) < 0 ? 'text-red-600' : undefined}
          note={
            <BelowBalance
              held={currency}
              balance={balance}
              converted={account.converted_balance}
              mainCurrency={mainCurrency}
            />
          }
        />
      </NavLinkWithPrefetch>
    </li>
  );
}

interface SavingsRowProps {
  savings: SavingsSummary;
  mainCurrency: string;
}

/** A savings product of Revolut. Its sheet says where the balance comes from. */
export function SavingsRow({ savings, mainCurrency }: SavingsRowProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [isCorrecting, setIsCorrecting] = useState(false);
  const { balance, currency } = savings;
  const risk = savingsRisk(savings);
  const title = SAVINGS_NAMES[savings.product];
  const amount = <Amount value={balance} currency={currency} />;
  const below = (
    <BelowBalance
      held={currency}
      balance={balance}
      converted={savings.converted_balance}
      mainCurrency={mainCurrency}
    />
  );
  return (
    <li className="group/row">
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={() => setIsOpen(true)}
        className={ROW_TARGET}
      >
        <PhoneRow
          icon={
            <span aria-hidden="true" className={ICON}>
              <PiggyBank size={19} />
            </span>
          }
          title={title}
          detail={savings.bank_name}
          value={amount}
          note={below}
        />
      </button>
      {isOpen && (
        <PhoneSheet
          title={title}
          onClose={() => setIsOpen(false)}
          actions={
            <button
              type="button"
              onClick={() => setIsCorrecting(true)}
              className="w-full rounded-xl bg-gradient-to-r from-[#0060ad] to-[#1f7bd1] px-4 text-[15px] font-bold text-white active:opacity-90"
            >
              Corregir saldo
            </button>
          }
        >
          <p className="text-[13px] text-[#5d605f]">{savings.bank_name}</p>
          <p className="text-[clamp(1.5rem,8vw,2.125rem)] leading-tight font-extrabold tracking-tight text-[#303333] tabular-nums">
            {amount}
          </p>
          <p className="text-sm text-[#5d605f] tabular-nums">{below}</p>
          <p className="mt-3 text-sm text-[#5d605f]">{savingsSource(savings)}</p>
          {risk && <p className="mt-1 text-sm text-[#5d605f]">{risk}</p>}
        </PhoneSheet>
      )}
      {isCorrecting && (
        <CorrectSavingsDialog savings={savings} onClose={() => setIsCorrecting(false)} />
      )}
    </li>
  );
}
