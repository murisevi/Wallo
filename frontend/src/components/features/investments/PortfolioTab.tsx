'use client';

import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { LazyAllocationChart } from '@/components/charts';
import {
  useInvestmentAllocation,
  useInvestmentOverview,
  useInvestmentPositions,
} from '@/hooks/useInvestments';
import { MetricCard } from './MetricCard';
import { PositionsTable } from './PositionsTable';
import { formatMoney, formatNumber, formatPercent } from './format';
import { METRIC_HELP } from './metricHelp';

type AllocationDimension = 'asset' | 'currency' | 'country';

const DIMENSIONS: { id: AllocationDimension; label: string }[] = [
  { id: 'asset', label: 'Por activo' },
  { id: 'currency', label: 'Por divisa' },
  { id: 'country', label: 'Por país' },
];

interface PortfolioTabProps {
  emptySections: string[];
}

export function PortfolioTab({ emptySections }: PortfolioTabProps) {
  const [dimension, setDimension] = useState<AllocationDimension>('asset');

  const allocationQuery = useInvestmentAllocation();
  const positionsQuery = useInvestmentPositions();
  const overviewQuery = useInvestmentOverview('1y');

  const baseCurrency = overviewQuery.data?.base_currency ?? 'EUR';

  if (allocationQuery.isLoading || positionsQuery.isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-72 animate-pulse rounded-3xl bg-white shadow-card" />
        <div className="h-64 animate-pulse rounded-3xl bg-white shadow-card" />
      </div>
    );
  }

  if (
    allocationQuery.isError ||
    positionsQuery.isError ||
    !allocationQuery.data ||
    !positionsQuery.data
  ) {
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm text-red-600">
          No se pudo cargar la composición de la cartera.
        </p>
        <button
          type="button"
          onClick={() => {
            void allocationQuery.refetch();
            void positionsQuery.refetch();
          }}
          className="mt-3 rounded-full bg-[#f3f4f3] px-4 py-2 text-xs font-medium text-[#303333]"
        >
          Reintentar
        </button>
      </div>
    );
  }

  const allocation = allocationQuery.data;
  const positions = positionsQuery.data;
  const borrowedCash = Number.parseFloat(allocation.borrowed_cash);

  const activeSlices =
    dimension === 'asset'
      ? allocation.by_asset
      : dimension === 'currency'
        ? allocation.by_currency
        : allocation.by_country;

  return (
    <div className="space-y-6">
      {/* Allocation donut + dimension switcher */}
      <section className="rounded-3xl bg-white p-6 shadow-card">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-bold text-[#303333]">
              Reparto de la cartera
            </h2>
            <p className="mt-0.5 text-xs text-[#5d605f]">
              Porcentajes sobre el valor bruto de los activos positivos.
            </p>
          </div>

          <div
            role="group"
            aria-label="Dimensión de reparto"
            className="inline-flex items-center gap-0.5 rounded-full bg-[#f3f4f3] p-1"
          >
            {DIMENSIONS.map((item) => {
              const active = dimension === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setDimension(item.id)}
                  aria-pressed={active}
                  className={`rounded-full px-3.5 py-1.5 text-xs font-semibold transition-colors ${
                    active
                      ? 'bg-[#0060ad] text-white'
                      : 'text-[#5d605f] hover:text-[#303333]'
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>

        <div className="mt-6">
          <LazyAllocationChart
            slices={activeSlices}
            baseCurrency={baseCurrency}
          />
        </div>

        {/* Margin debt line when borrowed_cash > 0 */}
        {borrowedCash > 0 && (
          <div className="mt-5 flex items-center justify-between gap-3 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-950">
            <div className="flex items-center gap-2.5">
              <AlertTriangle size={16} className="shrink-0 text-amber-600" />
              <span className="font-semibold">Dinero prestado (margen)</span>
            </div>
            <span className="font-bold tabular-nums">
              {formatMoney(allocation.borrowed_cash, baseCurrency)}
            </span>
          </div>
        )}
      </section>

      {/* Concentration */}
      <section className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <MetricCard
          label="Peso de las 5 mayores"
          value={
            allocation.concentration
              ? formatPercent(allocation.concentration.top5, { decimals: 1 })
              : null
          }
          help={METRIC_HELP.concentration_top5}
        />
        <MetricCard
          label="Posiciones efectivas"
          value={
            allocation.concentration
              ? formatNumber(allocation.concentration.effective_positions, 1)
              : null
          }
          help={METRIC_HELP.concentration_effective}
        />
        <MetricCard
          label="Índice HHI"
          value={
            allocation.concentration
              ? formatNumber(allocation.concentration.hhi, 2)
              : null
          }
          help={METRIC_HELP.concentration_hhi}
        />
      </section>

      {/* Positions */}
      <section className="space-y-3">
        <h2 className="text-base font-bold text-[#303333]">
          Posiciones abiertas ({positions.length})
        </h2>
        <PositionsTable
          positions={positions}
          baseCurrency={baseCurrency}
          emptySections={emptySections}
        />
      </section>
    </div>
  );
}
