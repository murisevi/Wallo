'use client';

import Link from 'next/link';
import { PlusCircle, Target, TrendingUp } from 'lucide-react';
import { Amount, Money } from '@/components/features/amounts';
import { BankNotices } from '@/components/features/banking/BankNotices';
import { SyncBanksButton } from '@/components/features/banking/SyncBanksButton';
import { GoalProgressBar } from '@/components/features/goals/GoalProgressBar';
import { formatDayMonth, formatPercent } from '@/components/features/investments/format';
import {
  PhoneCard,
  PhoneRow,
  PhoneSection,
  ROW_TARGET,
} from '@/components/features/mobile/PhoneList';
import { UnconvertedNotice } from '@/components/features/UnconvertedNotice';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsSyncingInvestments } from '@/hooks/useInvestments';
import type { Dashboard, InvestmentSummary, SavingsGoal } from '@/types';
import { AccountRow, SavingsRow } from './AccountRows';
import { RecentMovements } from './RecentMovements';
import { UpcomingCharges } from './UpcomingCharges';

interface PhoneHomeProps {
  data: Dashboard;
  firstName: string;
  /** See RecentMovements. */
  isSettled: boolean;
}

/** Inicio on a phone: what there is, and under it each part in a list. */
export function PhoneHome({ data, firstName, isSettled }: PhoneHomeProps) {
  const { accounts, savings, currency, investments, active_goal: goal } = data;
  const hasAccounts = accounts.length > 0;
  const isConverted = accounts.some((account) => account.currency !== currency);
  return (
    <div className="space-y-4">
      <h1 className="sr-only">{firstName ? `Hola, ${firstName}` : 'Inicio'}</h1>
      <Hero data={data} />
      <BankNotices />
      <UnconvertedNotice currencies={data.unconverted_currencies} />

      {hasAccounts ? (
        <>
          <PhoneSection title="Tus cuentas">
            <PhoneCard>
              {accounts.map((account) => (
                <AccountRow key={account.id} account={account} mainCurrency={currency} />
              ))}
              {savings.map((one) => (
                <SavingsRow
                  key={one.account_id + one.product}
                  savings={one}
                  mainCurrency={currency}
                />
              ))}
            </PhoneCard>
            {isConverted && (
              <p className="mt-2 px-1 text-xs text-[#5d605f]">
                Convertido con el último cambio del Banco Central Europeo
              </p>
            )}
          </PhoneSection>
          <PhoneSection title="Últimos movimientos" href="/transactions">
            {data.recent_transactions.length > 0 ? (
              <RecentMovements
                movements={data.recent_transactions}
                accounts={accounts}
                isSettled={isSettled}
              />
            ) : (
              <p className="rounded-2xl bg-white px-3.5 py-5 text-sm text-[#5d605f] shadow-card">
                No hay transacciones recientes. Puede tardar unos segundos en sincronizar.
              </p>
            )}
          </PhoneSection>
          <PhoneSection title="Próximos pagos y cobros" href="/recurring">
            <UpcomingCharges data={data} />
          </PhoneSection>
        </>
      ) : (
        <ConnectBank />
      )}

      {(investments || goal) && (
        <PhoneCard>
          {investments && <InvestmentsRow investments={investments} />}
          {goal && <GoalRow goal={goal} />}
        </PhoneCard>
      )}
    </div>
  );
}

/** The green at the top, which goes on from the header. */
function Hero({ data }: { data: Dashboard }) {
  const { accounts, currency } = data;
  const count = accounts.length;
  return (
    <div className="home-hero relative overflow-hidden">
      <div className="pointer-events-none absolute top-0 -right-16 h-56 w-56 rounded-full bg-white/30" />
      <div className="pointer-events-none absolute -bottom-24 -left-24 h-64 w-64 rounded-full bg-white/20" />
      <div className="relative text-[#1a3a2a]">
        <p className="text-sm font-medium text-[#3c5a49]">Dinero libre disponible</p>
        <p className="text-[clamp(2rem,10.5vw,3rem)] leading-tight font-extrabold tracking-tight tabular-nums">
          <Amount value={data.available_balance} currency={currency} size="large" />
        </p>
        {count > 0 ? (
          <SyncBanksButton isInHero />
        ) : (
          <p className="mt-1 text-[13px] text-[#3c5a49]">Conecta tu banco para ver tus saldos</p>
        )}
        {(count > 0 || data.investments) && (
          <dl className="mt-1.5 flex flex-wrap justify-between gap-x-5 gap-y-2">
            {count > 0 && (
              <>
                <Figure label={count === 1 ? 'En 1 cuenta' : `En ${count} cuentas`}>
                  <Amount value={data.total_balance} currency={currency} />
                </Figure>
                <Figure label="En objetivos">
                  <Amount value={data.reserved_for_goals} currency={currency} />
                </Figure>
              </>
            )}
            {data.investments && (
              <Figure label="Patrimonio neto">
                <Amount value={data.net_worth} currency={currency} />
              </Figure>
            )}
          </dl>
        )}
      </div>
    </div>
  );
}

function Figure({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-[#3c5a49]">{label}</dt>
      <dd className="text-[15px] font-bold tabular-nums">{children}</dd>
    </div>
  );
}

function ConnectBank() {
  return (
    <div className="rounded-2xl bg-white px-5 py-8 text-center shadow-card">
      <h2 className="text-[17px] font-bold text-[#303333]">Conecta tu banco para empezar</h2>
      <p className="mt-2 text-sm text-[#5d605f]">
        Vincula tus cuentas con Open Banking y tendrás una visión completa de tus finanzas en
        segundos.
      </p>
      <Link
        href="/banking/connect"
        className="mt-5 flex min-h-12 items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#1f7bd1] px-4 text-[15px] font-bold text-white active:opacity-90"
      >
        <PlusCircle size={18} aria-hidden="true" />
        Conectar banco
      </Link>
    </div>
  );
}

function InvestmentsRow({ investments }: { investments: InvestmentSummary }) {
  const isSyncing = useIsSyncingInvestments();
  const { value, currency, day_change: change, day_change_pct: pct } = investments;
  const sign = Math.sign(Number(change));
  const tone = sign > 0 ? 'text-[#1a6b3c]' : sign < 0 ? 'text-red-600' : '';
  return (
    <li className="group/row">
      <Link href="/investments" className={ROW_TARGET}>
        <PhoneRow
          icon={
            <span
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#e8f0f8] text-[#0060ad]"
            >
              <TrendingUp size={18} />
            </span>
          }
          title="Inversiones"
          detail={`Datos a cierre de ${formatDayMonth(investments.report_date)}${isSyncing ? ' · Actualizando…' : ''}`}
          value={<Money value={value} currency={currency} />}
          note={
            change !== null && (
              <span className={tone}>
                <Money value={change} currency={currency} signed />
                {pct !== null && ` (${formatPercent(pct, { signed: true, decimals: 2 })})`}
              </span>
            )
          }
        />
      </Link>
    </li>
  );
}

function GoalRow({ goal }: { goal: SavingsGoal }) {
  const { name } = useAmountText();
  return (
    <li className="group/row">
      <Link href="/goals" className={ROW_TARGET}>
        <PhoneRow
          icon={
            <span
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full"
              style={{ backgroundColor: `${goal.color}20`, color: goal.color }}
            >
              <Target size={18} />
            </span>
          }
          title={name(goal.name)}
          detail={
            <>
              <span className="my-1.5 block">
                <GoalProgressBar percentage={goal.percentage} height="h-2" />
              </span>
              <Amount value={goal.current_amount} currency="EUR" /> de{' '}
              <Amount value={goal.target_amount} currency="EUR" />
            </>
          }
          value={`${goal.percentage.toFixed(0)} %`}
          valueClassName="text-[#0060ad]"
        />
      </Link>
    </li>
  );
}

/** Before the first answer, with the shape of what is going to be there. */
export function PhoneHomeSkeleton() {
  return (
    <div className="animate-pulse space-y-4">
      <div className="home-hero">
        <div className="h-5 w-40 rounded-full bg-white/60" />
        <div className="mt-2 h-10 w-60 rounded-xl bg-white/60" />
        <div className="mt-4 h-4 w-44 rounded-full bg-white/60" />
        <div className="mt-5 h-9 w-full rounded-xl bg-white/60" />
      </div>
      <div className="mt-9 h-5 w-32 rounded-full bg-[#f3f4f3]" />
      <div className="rounded-2xl bg-white shadow-card">
        {Array.from({ length: 5 }, (_, index) => (
          <div key={index} className="flex h-[3.875rem] items-center gap-3 px-3.5">
            <div className="h-10 w-10 shrink-0 rounded-xl bg-[#f3f4f3]" />
            <div className="h-4 w-36 rounded-full bg-[#f3f4f3]" />
            <div className="ml-auto h-4 w-16 rounded-full bg-[#f3f4f3]" />
          </div>
        ))}
      </div>
    </div>
  );
}
