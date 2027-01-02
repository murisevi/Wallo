'use client';

import { LazyNavChart } from '@/components/charts';
import { useInvestmentOverview } from '@/hooks/useInvestments';
import type { InvestmentPeriod } from '@/types/investments';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { Money } from '@/components/features/amounts';
import { InsightList } from './InsightList';
import { MetricCard, type MetricTone } from './MetricCard';
import { PeriodTabs } from './PeriodTabs';
import { formatPercent } from './format';
import { METRIC_HELP } from './metricHelp';

interface OverviewTabProps {
  period: InvestmentPeriod;
  onPeriodChange: (period: InvestmentPeriod) => void;
}

function signTone(value: string | number | null): MetricTone {
  if (value === null) return 'neutral';
  const num = typeof value === 'string' ? Number.parseFloat(value) : value;
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) return 'neutral';
  return num > 0 ? 'positive' : 'negative';
}

export function OverviewTab({ period, onPeriodChange }: OverviewTabProps) {
  const { data, isLoading, isError, isPlaceholderData, refetch } =
    useInvestmentOverview(period);

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-96 animate-pulse rounded-3xl bg-white p-6 shadow-card" />
        <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-2xl bg-white shadow-card" />
          ))}
        </div>
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm text-red-600">
          No se pudo cargar el resumen de la cartera.
        </p>
        <button
          type="button"
          onClick={() => void refetch()}
          className="mt-3 rounded-full bg-[#f3f4f3] px-4 py-2 text-xs font-medium text-[#303333]"
        >
          Reintentar
        </button>
      </div>
    );
  }

  const gainTone = signTone(data.period_gain);
  const gainClass =
    gainTone === 'positive'
      ? 'bg-[#e9f7ec] text-[#216c36]'
      : gainTone === 'negative'
        ? 'bg-red-50 text-red-700'
        : 'bg-[#f3f4f3] text-[#5d605f]';

  const dayTone = signTone(data.day_change);
  const dayClass =
    dayTone === 'positive'
      ? 'text-[#216c36]'
      : dayTone === 'negative'
        ? 'text-red-600'
        : 'text-[#5d605f]';

  return (
    <div className="space-y-6">
      {/* Hero portfolio value card */}
      <section className="rounded-3xl bg-white p-6 shadow-card sm:p-8">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs font-bold uppercase tracking-widest text-[#5d605f]">
            Valor de tu cartera
          </p>
          <PeriodTabs value={period} onChange={onPeriodChange} />
        </div>

        <UpdatingArea updating={isPlaceholderData}>
          <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-2">
            <p className="text-3xl font-extrabold tracking-tight text-[#303333] tabular-nums sm:text-4xl">
              <Money value={data.nav} currency={data.base_currency} />
            </p>

            {data.period_gain !== null && (
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-sm font-semibold tabular-nums ${gainClass}`}
              >
                <Money value={data.period_gain} currency={data.base_currency} signed />
              </span>
            )}
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[#5d605f] tabular-nums">
            {data.period_twr !== null && (
              <span title={METRIC_HELP.twr}>
                Rentabilidad del periodo (TWR){' '}
                <strong className="text-[#303333]">
                  {formatPercent(data.period_twr, { signed: true, decimals: 2 })}
                </strong>
              </span>
            )}
            {data.day_change !== null && (
              <span>
                Último día:{' '}
                <strong className={dayClass}>
                  <Money value={data.day_change} currency={data.base_currency} signed />
                  {data.day_change_pct !== null &&
                    ` (${formatPercent(data.day_change_pct, { signed: true, decimals: 2 })})`}
                </strong>
              </span>
            )}
            <span>
              Efectivo:{' '}
              <strong className="text-[#303333]">
                <Money value={data.cash} currency={data.base_currency} />
              </strong>
            </span>
          </div>

          <div className="mt-6">
            <LazyNavChart
              series={data.series}
              baseCurrency={data.base_currency}
            />
          </div>
        </UpdatingArea>
      </section>

      <UpdatingArea updating={isPlaceholderData}>
        {/* 4 key figures */}
        <section className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
          <MetricCard
            label="Aportado"
            value={<Money value={data.net_contributions} currency={data.base_currency} />}
            help={METRIC_HELP.net_contributions}
          />
          <MetricCard
            label="Ganancia del periodo"
            value={
              data.period_gain !== null ? (
                <Money value={data.period_gain} currency={data.base_currency} signed />
              ) : null
            }
            tone={gainTone}
            subtext={
              <>
                Latente: <Money value={data.unrealized_pnl} currency={data.base_currency} signed />
              </>
            }
            help={METRIC_HELP.period_gain}
          />
          <MetricCard
            label="Dividendos 12m"
            value={<Money value={data.dividends_12m} currency={data.base_currency} />}
            help={METRIC_HELP.dividends_12m}
          />
          <MetricCard
            label="Costes 12m"
            value={
              data.costs_12m_pct !== null
                ? formatPercent(data.costs_12m_pct, { decimals: 2 })
                : null
            }
            help={METRIC_HELP.costs_12m}
          />
        </section>
      </UpdatingArea>

      {/* Top 3 insights */}
      <section className="rounded-3xl bg-white p-6 shadow-card">
        <h2 className="text-base font-bold text-[#303333]">
          Lo que deberías saber
        </h2>
        <p className="mt-0.5 text-xs text-[#5d605f]">
          Observaciones automáticas calculadas sobre tus datos.
        </p>
        <div className="mt-4">
          <InsightList limit={3} />
        </div>
      </section>
    </div>
  );
}
