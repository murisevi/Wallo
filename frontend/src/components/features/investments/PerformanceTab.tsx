'use client';

import { AlertTriangle, CheckCircle2 } from 'lucide-react';
import {
  LazyDrawdownChart,
  LazyPerformanceChart,
} from '@/components/charts';
import { useInvestmentPerformance } from '@/hooks/useInvestments';
import type { InvestmentPeriod } from '@/types/investments';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { Money } from '@/components/features/amounts';
import { MetricCard, type MetricTone } from './MetricCard';
import { MonthlyReturnsHeatmap } from './MonthlyReturnsHeatmap';
import { PeriodTabs } from './PeriodTabs';
import {
  formatFullDate,
  formatNumber,
  formatPercent,
  formatPoints,
} from './format';
import { METRIC_HELP } from './metricHelp';

interface PerformanceTabProps {
  period: InvestmentPeriod;
  onPeriodChange: (period: InvestmentPeriod) => void;
}

function numberTone(value: number | null): MetricTone {
  if (value === null || Math.abs(value) < 1e-9) return 'neutral';
  return value > 0 ? 'positive' : 'negative';
}

export function PerformanceTab({
  period,
  onPeriodChange,
}: PerformanceTabProps) {
  const { data, isLoading, isError, isPlaceholderData, refetch } =
    useInvestmentPerformance(period);

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="h-28 animate-pulse rounded-2xl bg-white shadow-card" />
          ))}
        </div>
        <div className="h-80 animate-pulse rounded-3xl bg-white shadow-card" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm text-red-600">
          No se pudo cargar el análisis de rendimiento.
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

  const baseCurrency = data.base_currency;
  const drawdownSubtext = data.max_drawdown
    ? data.max_drawdown.recovered
      ? `${formatFullDate(data.max_drawdown.peak)} → ${formatFullDate(data.max_drawdown.trough)} · Recuperada el ${formatFullDate(data.max_drawdown.recovered)}`
      : `${formatFullDate(data.max_drawdown.peak)} → ${formatFullDate(data.max_drawdown.trough)} · Sin recuperar`
    : null;

  return (
    <div className="space-y-6">
      {/* Period bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs font-medium text-[#5d605f]">
          Del <strong className="text-[#303333]">{formatFullDate(data.period_from)}</strong>{' '}
          al <strong className="text-[#303333]">{formatFullDate(data.period_to)}</strong>
        </p>
        <PeriodTabs value={period} onChange={onPeriodChange} />
      </div>

      <UpdatingArea updating={isPlaceholderData}>
        <div className="space-y-6">
          {/* Main return metrics */}
          <section className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
            <MetricCard
              label="TWR (cartera)"
              value={
                data.twr !== null
                  ? formatPercent(data.twr, { signed: true, decimals: 2 })
                  : null
              }
              tone={numberTone(data.twr)}
              subtext={
                data.twr_annualised !== null
                  ? `Anualizada: ${formatPercent(data.twr_annualised, { signed: true, decimals: 2 })}`
                  : null
              }
              help={METRIC_HELP.twr}
            />
            <MetricCard
              label="MWR (tu dinero)"
              value={
                data.mwr !== null
                  ? formatPercent(data.mwr, { signed: true, decimals: 2 })
                  : null
              }
              tone={numberTone(data.mwr)}
              subtext={
                data.mwr_annualised !== null
                  ? `Anualizada: ${formatPercent(data.mwr_annualised, { signed: true, decimals: 2 })}`
                  : null
              }
              help={METRIC_HELP.mwr}
            />
            <MetricCard
              label="Caída máxima"
              value={
                data.max_drawdown !== null
                  ? formatPercent(data.max_drawdown.depth, { decimals: 2 })
                  : null
              }
              tone={
                data.max_drawdown && data.max_drawdown.depth < 0
                  ? 'negative'
                  : 'neutral'
              }
              subtext={drawdownSubtext}
              help={METRIC_HELP.max_drawdown}
            />
            <MetricCard
              label="Meses en positivo"
              value={
                data.positive_months_pct !== null
                  ? formatPercent(data.positive_months_pct, { decimals: 0 })
                  : null
              }
              help={METRIC_HELP.positive_months}
            />
          </section>

          {/* Base 100 evolution */}
          <section className="rounded-3xl bg-white p-6 shadow-card">
            <h2 className="text-base font-bold text-[#303333]">
              {data.benchmark
                ? `Evolución frente a ${data.benchmark.name} (base 100)`
                : 'Evolución de la rentabilidad (base 100)'}
            </h2>
            <p className="mt-0.5 text-xs text-[#5d605f]">
              Cuánto valdrían 100 unidades invertidas al inicio del periodo, sin contar aportaciones ni retiradas.
            </p>
            <div className="mt-4">
              <LazyPerformanceChart
                series={data.series}
                benchmarkName={data.benchmark?.name ?? null}
              />
            </div>
          </section>

          {/* Benchmark block (hidden when benchmark is null) */}
          {data.benchmark && (
            <section className="space-y-4 rounded-3xl bg-[#f3f4f3] p-6">
              <div>
                <h2 className="text-base font-bold text-[#303333]">
                  Comparación con {data.benchmark.name} ({data.benchmark.symbol})
                </h2>
                <p className="mt-0.5 text-xs text-[#5d605f]">
                  Cierre ajustado por dividendos y convertido a {baseCurrency}.
                </p>
              </div>

              <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
                <MetricCard
                  label={`Rentabilidad ${data.benchmark.name}`}
                  value={formatPercent(data.benchmark.twr, { signed: true, decimals: 2 })}
                  tone={numberTone(data.benchmark.twr)}
                />
                <MetricCard
                  label="Diferencia"
                  value={`${formatPoints(data.benchmark.difference, { signed: true, decimals: 1 })} puntos`}
                  tone={numberTone(data.benchmark.difference)}
                />
                <MetricCard
                  label="Mismas aportaciones en índice"
                  value={
                    data.benchmark.equivalent_value !== null ? (
                      <Money value={data.benchmark.equivalent_value} currency={baseCurrency} />
                    ) : null
                  }
                  help={METRIC_HELP.equivalent_value}
                />
                <MetricCard
                  label="Beta"
                  value={
                    data.benchmark.beta !== null
                      ? formatNumber(data.benchmark.beta, 2)
                      : null
                  }
                  help={METRIC_HELP.beta}
                />
                <MetricCard
                  label="Alfa anualizada"
                  value={
                    data.benchmark.alpha !== null
                      ? formatPercent(data.benchmark.alpha, { signed: true, decimals: 2 })
                      : null
                  }
                  tone={numberTone(data.benchmark.alpha)}
                  help={METRIC_HELP.alpha}
                />
                <MetricCard
                  label="Correlación"
                  value={
                    data.benchmark.correlation !== null
                      ? formatNumber(data.benchmark.correlation, 2)
                      : null
                  }
                  help={METRIC_HELP.correlation}
                />
                <MetricCard
                  label="Tracking error"
                  value={
                    data.benchmark.tracking_error !== null
                      ? formatPercent(data.benchmark.tracking_error, { decimals: 2 })
                      : null
                  }
                  help={METRIC_HELP.tracking_error}
                />
                <MetricCard
                  label="Ratio de información"
                  value={
                    data.benchmark.information_ratio !== null
                      ? formatNumber(data.benchmark.information_ratio, 2)
                      : null
                  }
                  help={METRIC_HELP.information_ratio}
                />
              </div>
            </section>
          )}

          {/* Drawdowns chart */}
          <section className="rounded-3xl bg-white p-6 shadow-card">
            <h2 className="text-base font-bold text-[#303333]">
              Caídas desde máximos
            </h2>
            <p className="mt-0.5 text-xs text-[#5d605f]">
              Calculado sobre el índice de rentabilidad: las retiradas de dinero no aparecen como caídas.
            </p>
            <div className="mt-4">
              <LazyDrawdownChart series={data.series} />
            </div>
          </section>

          {/* Monthly heatmap */}
          <section className="rounded-3xl bg-white p-6 shadow-card">
            <h2 className="text-base font-bold text-[#303333]">
              Rentabilidad por mes
            </h2>
            <p className="mt-0.5 text-xs text-[#5d605f]">
              Rentabilidad encadenada de cada mes del periodo y acumulado anual.
            </p>
            <div className="mt-4">
              <MonthlyReturnsHeatmap monthly={data.monthly} />
            </div>
          </section>

          {/* Risk metrics */}
          <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-bold text-[#303333]">
                Métricas de riesgo
              </h2>
              <span className="rounded-full bg-[#f3f4f3] px-3 py-1 text-xs font-medium text-[#5d605f]">
                Tipo sin riesgo: {formatPercent(data.risk_free_rate, { decimals: 1 })}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
              <MetricCard
                label="Volatilidad anual"
                value={
                  data.volatility !== null
                    ? formatPercent(data.volatility, { decimals: 2 })
                    : null
                }
                help={METRIC_HELP.volatility}
              />
              <MetricCard
                label="Ratio de Sharpe"
                value={data.sharpe !== null ? formatNumber(data.sharpe, 2) : null}
                help={METRIC_HELP.sharpe}
              />
              <MetricCard
                label="Ratio de Sortino"
                value={data.sortino !== null ? formatNumber(data.sortino, 2) : null}
                help={METRIC_HELP.sortino}
              />
              <MetricCard
                label="Ratio de Calmar"
                value={data.calmar !== null ? formatNumber(data.calmar, 2) : null}
                help={METRIC_HELP.calmar}
              />
              <MetricCard
                label="VaR 95 % (1 día)"
                value={
                  data.value_at_risk_95 !== null
                    ? formatPercent(data.value_at_risk_95, { decimals: 2 })
                    : null
                }
                tone={
                  data.value_at_risk_95 !== null && data.value_at_risk_95 < 0
                    ? 'negative'
                    : 'neutral'
                }
                help={METRIC_HELP.var_95}
              />
              <MetricCard
                label="Mejor día"
                value={
                  data.best_day !== null
                    ? formatPercent(data.best_day.value, { signed: true, decimals: 2 })
                    : null
                }
                tone={numberTone(data.best_day?.value ?? null)}
                subtext={data.best_day ? formatFullDate(data.best_day.day) : null}
                help={METRIC_HELP.best_day}
              />
              <MetricCard
                label="Peor día"
                value={
                  data.worst_day !== null
                    ? formatPercent(data.worst_day.value, { signed: true, decimals: 2 })
                    : null
                }
                tone={numberTone(data.worst_day?.value ?? null)}
                subtext={data.worst_day ? formatFullDate(data.worst_day.day) : null}
                help={METRIC_HELP.worst_day}
              />
            </div>
          </section>

          {/* Broker check */}
          {data.broker_check && (
            <section
              className={`flex items-start gap-3 rounded-2xl px-5 py-4 text-sm ${
                data.broker_check.matches
                  ? 'bg-[#e9f7ec] text-[#1a4d28]'
                  : 'bg-amber-50 text-amber-950'
              }`}
            >
              {data.broker_check.matches ? (
                <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-[#216c36]" />
              ) : (
                <AlertTriangle size={18} className="mt-0.5 shrink-0 text-amber-600" />
              )}
              <div className="space-y-1">
                <p className="font-semibold">
                  {data.broker_check.matches
                    ? 'El TWR coincide con el de Interactive Brokers'
                    : 'El TWR difiere del de Interactive Brokers'}
                </p>
                <p className="text-xs tabular-nums">
                  Extracto del {formatFullDate(data.broker_check.period_from)} al{' '}
                  {formatFullDate(data.broker_check.period_to)}
                </p>
                <p className="text-xs opacity-90 tabular-nums">
                  Wallo: {formatPercent(data.broker_check.computed, { signed: true, decimals: 2 })} ·
                  Interactive Brokers:{' '}
                  {formatPercent(data.broker_check.reported, { signed: true, decimals: 2 })} ·
                  Diferencia:{' '}
                  {formatPoints(data.broker_check.difference, { signed: true, decimals: 2 })} puntos
                </p>
              </div>
            </section>
          )}
        </div>
      </UpdatingArea>
    </div>
  );
}
