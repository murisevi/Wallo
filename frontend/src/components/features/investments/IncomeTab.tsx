'use client';

import { Calendar } from 'lucide-react';
import { LazyDividendsChart } from '@/components/charts';
import { Money } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useInvestmentCashflows } from '@/hooks/useInvestments';
import { MetricCard } from './MetricCard';
import {
  formatFullDate,
  formatPercent,
  sectionLabel,
} from './format';
import { METRIC_HELP } from './metricHelp';

interface IncomeTabProps {
  emptySections: string[];
}

export function IncomeTab({ emptySections }: IncomeTabProps) {
  const { sentence } = useAmountText();
  const { data, isLoading, isError, refetch } = useInvestmentCashflows();

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-2xl bg-white shadow-card" />
          ))}
        </div>
        <div className="h-72 animate-pulse rounded-3xl bg-white shadow-card" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm text-red-600">
          No se pudieron cargar los ingresos y costes.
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

  const { income, costs, base_currency: baseCurrency } = data;

  const hasAnyDividends = income.monthly.some(
    (m) => Number.parseFloat(m.gross) > 0,
  );
  const missingCash = emptySections.includes('CashTransactions');
  const missingAccruals = emptySections.includes('OpenDividendAccruals');
  const missingTrades = emptySections.includes('Trades');

  const costTotal = Number.parseFloat(costs.total_12m);
  const missingRates = costs.missing_commission_rates;
  const costBreakdown = [
    { label: 'Comisiones', amount: costs.commissions },
    { label: 'Impuestos en operaciones', amount: costs.taxes },
    { label: 'Tasas y otros costes', amount: costs.fees },
    { label: 'Intereses pagados', amount: costs.interest_paid },
  ];

  return (
    <div className="space-y-8">
      {/* ── Dividends section ───────────────────────────────────────────── */}
      <div className="space-y-6">
        <h2 className="text-lg font-bold text-[#303333]">Dividendos</h2>

        <div className="grid grid-cols-2 gap-4 max-[359px]:grid-cols-1 lg:grid-cols-4">
          <MetricCard
            label="Brutos (12m)"
            value={<Money value={income.gross_12m} currency={baseCurrency} />}
            subtext={
              Number.parseFloat(income.previous_gross_12m) > 0 ? (
                <>
                  12m anteriores: <Money value={income.previous_gross_12m} currency={baseCurrency} />
                </>
              ) : null
            }
            help={METRIC_HELP.dividends_12m}
          />
          <MetricCard
            label="Netos (12m)"
            value={<Money value={income.net_12m} currency={baseCurrency} />}
            tone={Number.parseFloat(income.net_12m) > 0 ? 'positive' : 'neutral'}
            subtext={
              <>
                Retenciones: <Money value={income.withheld_12m} currency={baseCurrency} />
              </>
            }
          />
          <MetricCard
            label="Yield sobre valor"
            value={
              income.yield_on_value !== null
                ? formatPercent(income.yield_on_value, { decimals: 2 })
                : null
            }
            help={METRIC_HELP.yield_on_value}
          />
          <MetricCard
            label="Yield sobre coste"
            value={
              income.yield_on_cost !== null
                ? formatPercent(income.yield_on_cost, { decimals: 2 })
                : null
            }
            help={METRIC_HELP.yield_on_cost}
          />
        </div>

        {/* Monthly stacked bar chart */}
        <section className="rounded-3xl bg-white p-6 shadow-card">
          <h3 className="text-base font-bold text-[#303333]">
            Dividendos por mes (últimos 24 meses)
          </h3>
          <p className="mt-0.5 text-xs text-[#5d605f]">
            Importe neto cobrado y retención fiscal aplicada en origen.
          </p>

          <div className="mt-4">
            {hasAnyDividends ? (
              <LazyDividendsChart
                monthly={income.monthly}
                baseCurrency={baseCurrency}
              />
            ) : (
              <div className="py-10 text-center">
                <p className="text-sm font-medium text-[#303333]">
                  Todavía no has cobrado dividendos.
                </p>
                {missingCash && (
                  <p className="mt-2 text-xs text-[#5d605f]">
                    Si esperabas verlos, revisa que la sección{' '}
                    {sectionLabel('CashTransactions')} esté marcada en tu consulta
                    de Interactive Brokers.
                  </p>
                )}
              </div>
            )}
          </div>
        </section>

        {/* Upcoming dividends */}
        <section className="rounded-3xl bg-white p-6 shadow-card">
          <div className="flex items-center gap-2">
            <Calendar size={17} className="text-[#0060ad]" />
            <h3 className="text-base font-bold text-[#303333]">
              Próximos cobros
            </h3>
          </div>

          {income.upcoming.length === 0 ? (
            <div className="mt-3 text-sm text-[#5d605f]">
              <p>No hay dividendos anunciados pendientes de cobro.</p>
              {missingAccruals && (
                <p className="mt-1.5 text-xs">
                  Si esperabas verlos, revisa que la sección{' '}
                  {sectionLabel('OpenDividendAccruals')} esté marcada en tu
                  consulta de Interactive Brokers.
                </p>
              )}
            </div>
          ) : (
            <div className="mt-4 space-y-2.5">
              {income.upcoming.map((div, idx) => (
                <div
                  key={`${div.symbol}-${div.pay_date ?? 'tbd'}-${idx}`}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm"
                >
                  <div className="min-w-0">
                    <p className="font-bold text-[#303333]">{div.symbol}</p>
                    <p className="truncate text-xs text-[#5d605f]">
                      {sentence(div.description)}
                    </p>
                  </div>
                  <div className="text-right tabular-nums">
                    <p className="font-bold text-[#216c36]">
                      <Money value={div.net} currency={baseCurrency} /> netos
                    </p>
                    <p className="text-xs text-[#5d605f]">
                      Pago: {div.pay_date ? formatFullDate(div.pay_date) : 'Sin fecha'} ·
                      Bruto <Money value={div.gross} currency={baseCurrency} />
                    </p>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Withholding by country & dividends by instrument */}
        {(income.withholding_by_country.length > 0 ||
          income.by_instrument.length > 0) && (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <section className="rounded-3xl bg-white p-6 shadow-card">
              <h3 className="text-base font-bold text-[#303333]">
                Retención por país (12m)
              </h3>
              <div className="mt-4 space-y-2.5">
                {income.withholding_by_country.map((row) => (
                  <div
                    key={row.country ?? 'unknown'}
                    className="flex items-center justify-between gap-3 rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm tabular-nums"
                  >
                    <div>
                      <p className="font-semibold text-[#303333]">
                        {row.country ?? 'Sin país informado'}
                      </p>
                      <p className="text-xs text-[#5d605f]">
                        Bruto <Money value={row.gross} currency={baseCurrency} /> · Retenido{' '}
                        <Money value={row.withheld} currency={baseCurrency} />
                      </p>
                    </div>
                    <span className="font-bold text-[#303333]">
                      {row.rate !== null
                        ? formatPercent(row.rate, { decimals: 1 })
                        : '—'}
                    </span>
                  </div>
                ))}
              </div>
            </section>

            <section className="rounded-3xl bg-white p-6 shadow-card">
              <h3 className="text-base font-bold text-[#303333]">
                Dividendos por valor (12m)
              </h3>
              <div className="mt-4 space-y-2.5">
                {income.by_instrument.map((row) => (
                  <div
                    key={row.conid || row.symbol}
                    className="flex items-center justify-between gap-3 rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm tabular-nums"
                  >
                    <p className="font-bold text-[#303333]">
                      {row.symbol || 'Otros'}
                    </p>
                    <div className="text-right">
                      <p className="font-semibold text-[#216c36]">
                        <Money value={row.net} currency={baseCurrency} /> netos
                      </p>
                      <p className="text-xs text-[#5d605f]">
                        Bruto <Money value={row.gross} currency={baseCurrency} />
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}
      </div>

      {/* ── Costs section ───────────────────────────────────────────────── */}
      <div className="space-y-6">
        <h2 className="text-lg font-bold text-[#303333]">Costes e intereses</h2>

        {missingRates > 0 && (
          <p role="status" className="rounded-2xl bg-amber-50 p-4 text-sm text-amber-900">
            {missingRates === 1
              ? 'Falta el tipo de cambio histórico de una comisión.'
              : `Falta el tipo de cambio histórico de ${missingRates} comisiones.`}{' '}
            Los importes solo incluyen los costes que se han podido convertir a {baseCurrency}.
          </p>
        )}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <MetricCard
            label={missingRates > 0 ? 'Costes parciales (12m)' : 'Costes totales (12m)'}
            value={<Money value={costs.total_12m} currency={baseCurrency} />}
          />
          <MetricCard
            label="Coste anual sobre cartera"
            value={
              costs.pct_of_average_value !== null
                ? formatPercent(costs.pct_of_average_value, { decimals: 2 })
                : null
            }
            help={METRIC_HELP.costs_12m}
          />
          <MetricCard
            label="Intereses recibidos (12m)"
            value={<Money value={costs.interest_received} currency={baseCurrency} />}
            tone={
              Number.parseFloat(costs.interest_received) > 0
                ? 'positive'
                : 'neutral'
            }
          />
        </div>

        <section className="rounded-3xl bg-white p-6 shadow-card">
          <h3 className="text-base font-bold text-[#303333]">
            Desglose de costes (últimos 12 meses)
          </h3>

          <div className="mt-4 space-y-3">
            {costBreakdown.map((item) => {
              const val = Number.parseFloat(item.amount);
              const share = costTotal > 0 ? Math.max(0, Math.min(1, val / costTotal)) : 0;
              return (
                <div key={item.label} className="space-y-1.5">
                  <div className="flex items-center justify-between text-sm tabular-nums">
                    <span className="font-medium text-[#303333]">{item.label}</span>
                    <span className="font-semibold text-[#303333]">
                      <Money value={item.amount} currency={baseCurrency} />
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded-full bg-[#f3f4f3]">
                    <div
                      className="h-full rounded-full bg-[#0060ad]"
                      style={{ width: `${share * 100}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>

          {costTotal === 0 && (missingTrades || missingCash) && (
            <p className="mt-4 text-xs text-[#5d605f]">
              Si esperabas verlos, revisa que la sección{' '}
              {sectionLabel(missingTrades ? 'Trades' : 'CashTransactions')} esté
              marcada en tu consulta de Interactive Brokers.
            </p>
          )}
        </section>
      </div>
    </div>
  );
}
