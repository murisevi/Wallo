'use client';

import Link from 'next/link';
import {
  AlertCircle,
  ArrowDownLeft,
  ArrowRight,
  ArrowUpRight,
  Calendar,
  PlusCircle,
  RefreshCw,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import { useAuth } from '@/providers/auth-provider';
import { useDashboard } from '@/hooks/useDashboard';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsSyncingInvestments } from '@/hooks/useInvestments';
import { AccountCard } from '@/components/features/AccountCard';
import { BankConnectedToast } from '@/components/features/BankConnectedToast';
import { BankNotices } from '@/components/features/banking/BankNotices';
import { SyncBanksButton } from '@/components/features/banking/SyncBanksButton';
import { SavingsCard } from '@/components/features/savings/SavingsCard';
import { TransactionRow } from '@/components/features/TransactionRow';
import { UnconvertedNotice } from '@/components/features/UnconvertedNotice';
import { GoalProgressBar } from '@/components/features/goals/GoalProgressBar';
import {
  formatDayMonth,
  formatPercent,
} from '@/components/features/investments/format';
import { Amount, Money } from '@/components/features/amounts';
import { formatDate, parseLocalDate } from '@/lib/format';
import {
  overdueDays,
  periodicityLabel,
  projectedMonthEndBalance,
  recentPriceChangePct,
} from '@/lib/recurring';
import type { RecurringCharge } from '@/types';

// ---------------------------------------------------------------------------
// Skeletons
// ---------------------------------------------------------------------------

function SkeletonHero() {
  return (
    <div className="home-hero animate-pulse rounded-3xl bg-[#e8f5ee] px-8 py-12 text-center">
      <div className="mx-auto h-3 w-40 rounded-full bg-[#cce8d7]" />
      <div className="mx-auto mt-5 h-16 w-72 rounded-2xl bg-[#cce8d7]" />
      <div className="mx-auto mt-4 h-3 w-48 rounded-full bg-[#cce8d7]" />
    </div>
  );
}

function SkeletonRow() {
  return (
    <div className="flex animate-pulse items-center justify-between gap-4 py-4">
      <div className="flex items-center gap-3">
        <div className="h-10 w-10 rounded-full bg-[#f3f4f3]" />
        <div>
          <div className="h-4 w-36 rounded-full bg-[#f3f4f3]" />
          <div className="mt-1.5 h-3 w-16 rounded-full bg-[#edeeed]" />
        </div>
      </div>
      <div className="h-4 w-20 rounded-full bg-[#f3f4f3]" />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function DashboardPage() {
  const { user } = useAuth();
  const { data, isLoading, isError, refetch } = useDashboard();
  const isSyncingInvestments = useIsSyncingInvestments();

  const { name } = useAmountText();
  const firstName = name(user?.name?.split(' ')[0] ?? '', '');
  const accountCount = data?.accounts.length ?? 0;
  const hasAccounts = accountCount > 0;
  const userCurrency = data?.currency ?? user?.currency ?? 'EUR';
  const investments = data?.investments ?? null;
  const severalCurrencies =
    data?.accounts.some((account) => account.currency !== userCurrency) ?? false;

  // ── Loading ──────────────────────────────────────────────────────────────
  if (isLoading || !user) {
    return (
      <div className="space-y-8">
        <div className="movil:hidden">
          <div className="h-8 w-48 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="mt-2 h-4 w-64 animate-pulse rounded-full bg-[#edeeed]" />
        </div>
        <SkeletonHero />
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div className="rounded-2xl bg-white p-6 shadow-card-md">
            <div className="mb-4 h-5 w-40 animate-pulse rounded-full bg-[#f3f4f3]" />
            {[0, 1, 2, 3, 4].map((i) => <SkeletonRow key={i} />)}
          </div>
          <div className="rounded-2xl bg-white p-6 shadow-card-md">
            <div className="mb-4 h-5 w-36 animate-pulse rounded-full bg-[#f3f4f3]" />
            <div className="h-24 w-full animate-pulse rounded-xl bg-[#f3f4f3]" />
          </div>
        </div>
      </div>
    );
  }

  // ── Error ────────────────────────────────────────────────────────────────
  if (isError && !data) {
    return (
      <div className="rounded-2xl bg-white px-8 py-12 text-center shadow-card-md">
        <p className="text-sm font-medium text-red-600">
          No se pudo cargar el panel. Comprueba tu conexión e inténtalo de nuevo.
        </p>
        <button
          onClick={() => refetch()}
          className="mt-4 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all"
        >
          <RefreshCw size={14} />
          Reintentar
        </button>
      </div>
    );
  }

  // ── Content ──────────────────────────────────────────────────────────────
  return (
    <div className="space-y-8 movil:flex movil:flex-col">
      {/* Greeting: on a phone, in the header */}
      <div className="flex flex-wrap items-start justify-between gap-2 movil:contents">
        <div className="min-w-0 wrap-anywhere movil:sr-only">
          <h1 className="text-3xl font-extrabold tracking-tight text-[#303333]">
            Hola, {firstName}
          </h1>
          <p className="mt-1 text-sm text-[#5d605f]">Que tengas un día tranquilo y bajo control.</p>
        </div>
        {hasAccounts && (
          <div className="mt-1 ml-auto max-w-full movil:hidden">
            <SyncBanksButton />
          </div>
        )}
      </div>

      <BankNotices />
      <UnconvertedNotice currencies={data?.unconverted_currencies ?? []} />

      {/* Hero balance card — soft mint green. On a phone it goes on from the header, so it
          is the first thing, above the notices. */}
      <div className="home-hero movil:order-first relative overflow-hidden rounded-3xl bg-gradient-to-br from-[#e8f5ee] via-[#ddf0e5] to-[#cce8d7] px-4 py-12 text-center sm:px-8 shadow-card-md">
        {/* Decorative rings */}
        <div className="pointer-events-none absolute -right-16 -top-16 h-56 w-56 rounded-full bg-white/30 movil:top-0" />
        <div className="pointer-events-none absolute -bottom-20 -left-20 h-72 w-72 rounded-full bg-white/20" />

        <p className="relative text-xs font-bold uppercase tracking-[0.22em] text-[#5d605f]">
          Dinero libre disponible
        </p>
        <p className="relative mt-4 text-[clamp(2.25rem,11vw,3.75rem)] font-extrabold tabular-nums tracking-tight text-[#1a3a2a] lg:text-7xl movil:mt-1">
          <Amount value={data?.available_balance} currency={userCurrency} size="large" />
        </p>
        {hasAccounts && (
          <div className="relative hidden movil:block">
            <SyncBanksButton isInHero />
          </div>
        )}
        <div className="relative mt-5 inline-flex items-center gap-1.5 rounded-full bg-white/60 movil:mt-2 px-4 py-1.5 backdrop-blur-sm">
          <TrendingDown size={13} className="text-[#216c36]" />
          <p className="text-xs font-medium text-[#5d605f]">
            {accountCount === 0
              ? 'Conecta tu banco para ver tus saldos'
              : accountCount === 1
                ? 'En 1 cuenta conectada'
                : `En ${accountCount} cuentas conectadas`}
          </p>
        </div>
        {hasAccounts && (
          <p className="relative mt-3 text-xs font-medium text-[#5d605f]">
            <Amount value={data?.total_balance} currency={userCurrency} /> conectados ·{' '}
            <Amount value={data?.reserved_for_goals} currency={userCurrency} /> reservados en objetivos
          </p>
        )}
        {investments && (
          <p className="relative mt-2 text-sm font-semibold text-[#1a3a2a] tabular-nums">
            Patrimonio neto:{' '}
            {data?.net_worth != null ? (
              <Money value={data.net_worth} currency={userCurrency} />
            ) : (
              '—'
            )}
          </p>
        )}
      </div>

      {/* Investments summary card (shown even without bank accounts) */}
      {investments && (
        <Link
          href="/investments"
          className="block rounded-2xl bg-white p-6 shadow-card-md hover:shadow-card-hover transition-shadow"
        >
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3.5">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-[#e8f0f8] text-[#0060ad]">
                <TrendingUp size={20} />
              </div>
              <div>
                <p className="text-base font-bold text-[#303333]">Inversiones</p>
                <p className="text-xs text-[#5d605f]">
                  Datos a cierre de {formatDayMonth(investments.report_date)}
                  {isSyncingInvestments && ' · Actualizando…'}
                </p>
              </div>
            </div>

            <div className="text-right tabular-nums">
              <p className="text-xl font-extrabold text-[#303333]">
                <Money value={investments.value} currency={investments.currency} />
              </p>
              {investments.day_change !== null && (
                <p
                  className={`mt-0.5 text-xs font-semibold ${
                    parseFloat(investments.day_change) > 0
                      ? 'text-[#216c36]'
                      : parseFloat(investments.day_change) < 0
                        ? 'text-red-600'
                        : 'text-[#5d605f]'
                  }`}
                >
                  <Money value={investments.day_change} currency={investments.currency} signed />
                  {investments.day_change_pct !== null &&
                    ` (${formatPercent(investments.day_change_pct, { signed: true, decimals: 2 })})`}
                </p>
              )}
            </div>
          </div>
        </Link>
      )}

      {/* No accounts — empty state */}
      {!hasAccounts && (
        <div className="rounded-2xl bg-white px-8 py-14 text-center shadow-card-md">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-[#e8f0f8]">
            <PlusCircle className="text-[#0060ad]" size={28} />
          </div>
          <h2 className="mt-5 text-base font-bold text-[#303333]">
            Conecta tu banco para empezar
          </h2>
          <p className="mt-2 text-sm text-[#5d605f]">
            Vincula tus cuentas con Open Banking y tendrás una visión completa de tus finanzas en segundos.
          </p>
          <Link
            href="/banking/connect"
            className="mt-6 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-6 py-3 text-sm font-bold text-white shadow-sm hover:opacity-90 transition-all"
          >
            <PlusCircle size={16} />
            Conectar banco
          </Link>
        </div>
      )}

      {/* Accounts */}
      {hasAccounts && (
        <section>
          <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4">
            <h2 className="text-base font-bold text-[#303333]">Tus cuentas</h2>
            {severalCurrencies && (
              <p className="text-xs text-[#5d605f]">
                Convertido con el último cambio del Banco Central Europeo
              </p>
            )}
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[repeat(auto-fit,minmax(15rem,1fr))]">
            {data?.accounts.map((account) => (
              <AccountCard key={account.id} account={account} mainCurrency={userCurrency} />
            ))}
            {data?.savings.map((savings) => (
              <SavingsCard
                key={savings.account_id + savings.product}
                savings={savings}
                mainCurrency={userCurrency}
              />
            ))}
          </div>
        </section>
      )}

      {/* Two-column: recent transactions + próximos cobros */}
      {hasAccounts && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2 lg:items-start">
          {/* Últimos movimientos */}
          <div className="rounded-2xl bg-white p-6 shadow-card-md">
            <div className="mb-5 flex items-center justify-between">
              <h2 className="text-base font-bold text-[#303333]">Últimos movimientos</h2>
              <Link
                href="/transactions"
                className="text-xs font-semibold text-[#0060ad] hover:text-[#68abff] transition-colors"
              >
                Ver todo
              </Link>
            </div>

            {(data?.recent_transactions.length ?? 0) === 0 ? (
              <p className="py-8 text-center text-sm text-[#5d605f]">
                No hay transacciones recientes. Puede tardar unos segundos en sincronizar.
              </p>
            ) : (
              <div className="space-y-1">
                {data?.recent_transactions.map((txn) => (
                  <TransactionRow key={txn.id} transaction={txn} />
                ))}
              </div>
            )}
          </div>

          {/* Próximos pagos y cobros */}
          <div className="rounded-2xl bg-white p-6 shadow-card-md">
            <div className="mb-4 flex items-center justify-between">
              <h2 className="text-base font-bold text-[#303333]">
                Próximos pagos y cobros
              </h2>
              <Link
                href="/recurring"
                className="text-xs font-semibold text-[#0060ad] hover:text-[#68abff] transition-colors"
              >
                Ver todo
              </Link>
            </div>

            {(() => {
              const remExp = parseFloat(data?.recurring_remaining_expenses ?? '0');
              const remInc = parseFloat(data?.recurring_remaining_income ?? '0');
              const suggestedCount = data?.recurring_suggested_count ?? 0;
              const projected = projectedMonthEndBalance(
                data?.available_balance,
                data?.recurring_remaining_expenses,
                data?.recurring_remaining_income,
              );
              const upcomingItems = (data?.upcoming_charges ?? []).slice(0, 6);

              return (
                <>
                  {(remExp > 0 || remInc > 0) && (
                    <div className="mb-4 rounded-xl bg-[#f7f8f7] px-3.5 py-2.5 text-xs">
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 tabular-nums">
                        <span className="font-semibold text-[#5d605f]">
                          Quedan este mes:
                        </span>
                        {remExp > 0 && (
                          <span className="font-bold text-[#303333]">
                            -<Amount value={remExp} currency={userCurrency} /> pagos
                          </span>
                        )}
                        {remInc > 0 && (
                          <span className="font-bold text-[#1a6b3c]">
                            +<Amount value={remInc} currency={userCurrency} /> cobros
                          </span>
                        )}
                      </div>
                      {projected !== null && (
                        <p className="mt-1 tabular-nums text-[11px] text-[#5d605f]">
                          Tras pagos/cobros previstos este mes:{' '}
                          <strong className="font-semibold text-[#303333]">
                            <Amount value={projected} currency={userCurrency} />
                          </strong>
                        </p>
                      )}
                    </div>
                  )}

                  {upcomingItems.length === 0 ? (
                    <div className="flex flex-col items-center justify-center py-8 text-center">
                      <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-[#f3f4f3]">
                        <Calendar size={22} className="text-[#5d605f]" />
                      </div>
                      <p className="mt-3 text-sm text-[#5d605f]">
                        No hay pagos ni cobros próximos previstos.
                      </p>
                    </div>
                  ) : (
                    <div className="space-y-2">
                      {upcomingItems.map((charge: RecurringCharge) => {
                        const isCredit = charge.direction === 'CRDT';
                        const overdue =
                          charge.status === 'overdue' ? overdueDays(charge) : 0;
                        const pricePct = recentPriceChangePct(charge);
                        const showOriginal =
                          charge.currency !== userCurrency && charge.converted_amount != null;
                        return (
                          <Link
                            key={charge.id}
                            href={`/recurring?id=${charge.id}`}
                            className="flex items-center justify-between gap-3 rounded-xl border border-[#f0f1f0] p-3 transition-colors hover:border-[#0060ad]/25 hover:bg-[#fafbfc]"
                          >
                            <div className="flex min-w-0 items-center gap-3">
                              <div
                                className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${
                                  isCredit
                                    ? 'bg-[#e8f5ee] text-[#1a6b3c]'
                                    : 'bg-[#f3f4f3] text-[#5d605f]'
                                }`}
                              >
                                {isCredit ? (
                                  <ArrowDownLeft size={16} />
                                ) : (
                                  <ArrowUpRight size={16} />
                                )}
                              </div>
                              <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="truncate text-sm font-semibold text-[#303333]">
                                    {name(charge.display_name)}
                                  </span>
                                  {charge.status === 'overdue' && (
                                    <span className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-red-50 px-2 py-0.5 text-[10px] font-bold text-red-600">
                                      <AlertCircle size={10} />
                                      Atrasado{overdue > 0 ? ` ${overdue} d` : ''}
                                    </span>
                                  )}
                                  {pricePct !== null && (
                                    <span className="shrink-0 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-800">
                                      {pricePct > 0 ? '+' : ''}
                                      {pricePct}%
                                    </span>
                                  )}
                                </div>
                                <p className="mt-0.5 text-xs text-[#5d605f]">
                                  {formatDate(parseLocalDate(charge.next_predicted_date), {
                                    day: 'numeric',
                                    month: 'short',
                                  })}
                                  {' · '}
                                  {periodicityLabel(charge.periodicity).toLowerCase()}
                                  {charge.is_installment &&
                                    charge.installment_total != null &&
                                    charge.installment_paid != null && (
                                      <span className="ml-1.5 font-medium text-[#0060ad]">
                                        · {charge.installment_paid}/{charge.installment_total}
                                      </span>
                                    )}
                                </p>
                              </div>
                            </div>

                            <div className="shrink-0 text-right tabular-nums">
                              <span
                                className={`block text-sm font-bold ${
                                  isCredit ? 'text-[#1a6b3c]' : 'text-[#303333]'
                                }`}
                              >
                                {isCredit ? '+' : ''}
                                {charge.converted_amount != null ? (
                                  <Amount value={charge.converted_amount} currency={userCurrency} />
                                ) : (
                                  <Amount value={charge.amount} currency={charge.currency} />
                                )}
                              </span>
                              {showOriginal && (
                                <span className="block text-[10px] text-[#5d605f]">
                                  <Amount value={charge.amount} currency={charge.currency} />
                                </span>
                              )}
                            </div>
                          </Link>
                        );
                      })}
                    </div>
                  )}

                  {suggestedCount > 0 && (
                    <Link
                      href="/recurring?tab=suggested"
                      className="mt-4 flex items-center justify-between gap-2 rounded-xl bg-amber-50 px-3.5 py-2.5 text-xs font-semibold text-amber-900 transition-colors hover:bg-amber-100"
                    >
                      <span>
                        Tienes {suggestedCount}{' '}
                        {suggestedCount === 1
                          ? 'posible recurrente'
                          : 'posibles recurrentes'}{' '}
                        por revisar
                      </span>
                      <ArrowRight size={14} className="shrink-0" />
                    </Link>
                  )}
                </>
              );
            })()}
          </div>
        </div>
      )}

      {/* Active goal widget */}
      {data?.active_goal && (
        <section>
          <h2 className="mb-3 text-sm font-semibold text-[#5d605f]">Objetivo activo</h2>
          <Link
            href="/goals"
            className="block rounded-2xl bg-white p-4 shadow-card hover:shadow-md transition-shadow"
            style={{ borderLeft: `4px solid ${data.active_goal.color}` }}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-[#303333]">{name(data.active_goal.name)}</span>
              <span className="text-sm font-semibold text-[#0060ad]">
                {data.active_goal.percentage.toFixed(0)}%
              </span>
            </div>
            <div className="mt-2">
              <GoalProgressBar percentage={data.active_goal.percentage} height="h-2" />
            </div>
            <div className="mt-1.5 text-xs text-[#9ca3af]">
              <Amount value={data.active_goal.current_amount} currency="EUR" /> /{' '}
              <Amount value={data.active_goal.target_amount} currency="EUR" />
            </div>
          </Link>
        </section>
      )}

      <BankConnectedToast />
    </div>
  );
}
