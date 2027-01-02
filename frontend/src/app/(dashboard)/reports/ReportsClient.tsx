'use client';

import { useCallback, useDeferredValue, useEffect, useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import { Undo2 } from 'lucide-react';
import { Amount } from '@/components/features/amounts';
import PeriodSelector from '@/components/features/PeriodSelector';
import DateNavigator from '@/components/features/DateNavigator';
import ExportCSVButton from '@/components/features/ExportCSVButton';
import { PendingNotice } from '@/components/features/PendingNotice';
import { TransfersNotice } from '@/components/features/transfers/TransfersNotice';
import { UnconvertedNotice } from '@/components/features/UnconvertedNotice';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import {
  LazyBalanceEvolutionChart,
  LazyCashflowSankeyChart,
  LazyIncomeDonutChart,
  LazyIncomeExpensesLineChart,
  LazySpendingDonutChart,
  preloadCharts,
} from '@/components/charts';
import { useAccounts } from '@/hooks/useAccounts';
import { useNearViewport } from '@/hooks/useNearViewport';
import { useCashflow, useReportsOverview } from '@/hooks/useReports';
import { UNCATEGORIZED } from '@/lib/categories';
import { DEFAULT_VIEW_PERIOD, reportParams } from '@/lib/report-period';
import { refundsNotDrawn } from '@/lib/refunds';
import { transactionsHref } from '@/lib/transaction-filters';
import { TRANSFERS_FILTER } from '@/lib/transfers';
import type { ViewPeriod } from '@/types/reports';

// ---------------------------------------------------------------------------
// Skeleton
// ---------------------------------------------------------------------------

function CardSkeleton({ height = 'h-72' }: { height?: string }) {
  return <div className={`${height} animate-pulse rounded-xl bg-gray-200`} />;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const MONTHS_ES = [
  'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
  'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
];

function periodLabel(period: ViewPeriod, refDate: Date, weekFilter: number | null): string {
  const monthName = MONTHS_ES[refDate.getMonth()];
  if (period === 'month' && weekFilter !== null) {
    return `Semana ${weekFilter} · ${monthName} ${refDate.getFullYear()}`;
  }
  if (period === 'month') return `${monthName} ${refDate.getFullYear()}`;
  if (period === 'quarter') {
    const q = Math.floor(refDate.getMonth() / 3) + 1;
    return `T${q} ${refDate.getFullYear()}`;
  }
  return `${refDate.getFullYear()}`;
}

function donutSubtitle(period: ViewPeriod, refDate: Date, weekFilter: number | null): string {
  const base = periodLabel(period, refDate, weekFilter);
  return `Distribución del gasto — ${base}`;
}

function incomeSubtitle(period: ViewPeriod, refDate: Date, weekFilter: number | null): string {
  const base = periodLabel(period, refDate, weekFilter);
  return `Distribución de ingresos — ${base}`;
}

function lineSubtitle(period: ViewPeriod, refDate: Date, weekFilter: number | null): string {
  const monthName = MONTHS_ES[refDate.getMonth()];
  if (period === 'month' && weekFilter !== null) {
    return `Semana ${weekFilter} de ${monthName} ${refDate.getFullYear()} — día a día`;
  }
  if (period === 'month') return `${monthName} ${refDate.getFullYear()} — semana a semana`;
  if (period === 'quarter') {
    const q = Math.floor(refDate.getMonth() / 3) + 1;
    return `T${q} ${refDate.getFullYear()} — mes a mes`;
  }
  return `${refDate.getFullYear()} — mes a mes`;
}

/** Mirrors backend _get_date_range — returns ISO date strings for the period. */
function getDateRange(
  period: ViewPeriod,
  refDate: Date,
  weekFilter: number | null,
): { dateFrom: string; dateTo: string } {
  const pad = (n: number) => String(n).padStart(2, '0');
  const y = refDate.getFullYear();
  const m = refDate.getMonth() + 1; // 1-indexed

  if (weekFilter !== null) {
    const lastDay = new Date(y, m, 0).getDate();
    const startDay = (weekFilter - 1) * 7 + 1;
    const endDay = Math.min(startDay + 6, lastDay);
    return { dateFrom: `${y}-${pad(m)}-${pad(startDay)}`, dateTo: `${y}-${pad(m)}-${pad(endDay)}` };
  }
  if (period === 'month') {
    const lastDay = new Date(y, m, 0).getDate();
    return { dateFrom: `${y}-${pad(m)}-01`, dateTo: `${y}-${pad(m)}-${pad(lastDay)}` };
  }
  if (period === 'quarter') {
    const q = Math.floor((m - 1) / 3);
    const sm = q * 3 + 1;
    const em = sm + 2;
    const endLast = new Date(y, em, 0).getDate();
    return { dateFrom: `${y}-${pad(sm)}-01`, dateTo: `${y}-${pad(em)}-${pad(endLast)}` };
  }
  return { dateFrom: `${y}-01-01`, dateTo: `${y}-12-31` };
}

// ---------------------------------------------------------------------------
// Error card
// ---------------------------------------------------------------------------

function ErrorCard({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="flex h-64 items-center justify-center gap-1 text-sm text-red-500">
      Error al cargar los datos.
      <button className="ml-1 underline" onClick={onRetry}>
        Reintentar
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main client component
// ---------------------------------------------------------------------------

export default function ReportsClient() {
  const today = new Date();
  const router = useRouter();

  // ── User-selectable period (month | quarter | year) ──────────────────────
  const [viewPeriod, setViewPeriod] = useState<ViewPeriod>(DEFAULT_VIEW_PERIOD);

  // ── Navigation: which concrete date window we're viewing ─────────────────
  const [refDate, setRefDate] = useState<Date>(today);

  // ── Week drill-down: 1-4 (Semana N of the current month), null = full month
  const [weekFilter, setWeekFilter] = useState<number | null>(null);

  const { period: apiPeriod, date: apiDateStr } = reportParams(viewPeriod, refDate, weekFilter);

  // ── Queries ───────────────────────────────────────────────────────────────
  const overviewQuery = useReportsOverview(apiPeriod, apiDateStr);
  const overview = overviewQuery.data;
  const updating = overviewQuery.isPlaceholderData;

  const { data: accounts } = useAccounts();
  const severalCurrencies = accounts?.some((account) => account.currency !== 'EUR') ?? false;

  // The cash flow is at the bottom of the page: ask for it when the user gets near.
  const [cashflowRef, nearCashflow] = useNearViewport<HTMLDivElement>();
  const cashflowQuery = useCashflow(apiPeriod, apiDateStr, nearCashflow);

  // Download the charts code while the data is on its way, not after it.
  useEffect(preloadCharts, []);

  // ── Navigation handlers ───────────────────────────────────────────────────
  function navigate(direction: -1 | 1) {
    setRefDate((prev) => {
      const d = new Date(prev);
      if (viewPeriod === 'month') d.setMonth(d.getMonth() + direction);
      else if (viewPeriod === 'quarter') d.setMonth(d.getMonth() + direction * 3);
      else d.setFullYear(d.getFullYear() + direction);
      return d;
    });
    setWeekFilter(null);
  }

  function handlePeriodChange(p: ViewPeriod) {
    setViewPeriod(p);
    setWeekFilter(null);
  }

  function handleReset() {
    setRefDate(new Date());
    setWeekFilter(null);
  }

  function handleWeekSelect(week: number | null) {
    setWeekFilter(week);
  }

  // ── What the cards show ───────────────────────────────────────────────────
  // The figures and the period they belong to change together, once the answer is here.
  const selection = useMemo(
    () => ({ viewPeriod, refDate, weekFilter }),
    [viewPeriod, refDate, weekFilter],
  );
  const [loaded, setLoaded] = useState({ overview, selection });
  if (!updating && (loaded.overview !== overview || loaded.selection !== selection)) {
    setLoaded({ overview, selection });
  }
  // Drawing the charts is what costs most here: it waits until the page, or the button
  // that was clicked, has been painted. That is why it starts without any report, even
  // when they are already in memory.
  const shown = useDeferredValue(loaded, { overview: undefined, selection });
  const { overview: reports, selection: charted } = shown;

  // ── Category click → navigate to /transactions with filters ─────────────
  const handleCategoryClick = useCallback((categoryId: string | null) => {
    const { dateFrom, dateTo } = getDateRange(
      charted.viewPeriod,
      charted.refDate,
      charted.weekFilter,
    );
    router.push(
      transactionsHref({ categoryId: categoryId ?? UNCATEGORIZED, dateFrom, dateTo }),
    );
  }, [charted, router]);

  // ── Dynamic subtitles ─────────────────────────────────────────────────────
  const period = [charted.viewPeriod, charted.refDate, charted.weekFilter] as const;
  const donutTitle = donutSubtitle(...period);
  const incomeTitle = incomeSubtitle(...period);
  const lineTitle = lineSubtitle(...period);
  const pLabel = periodLabel(...period);

  const { income, expenses } = cashflowQuery.data ?? { income: [], expenses: [] };
  const hasCashflow = income.length > 0 && expenses.length > 0;
  const refundsLeft = reports ? refundsNotDrawn(reports.spending) : 0;

  return (
    <div className="space-y-6">
      {/* ── Header ─────────────────────────────────────────────────────── */}
      <div className="flex flex-col gap-4">
        {/* Row 1: title + period type selector */}
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold text-gray-900 movil:sr-only">Informes</h1>
            <p className="mt-1 text-sm text-gray-500 movil:hidden">
              Visualiza tu evolución y optimiza tus decisiones financieras.
            </p>
            {severalCurrencies && (
              <p className="mt-1 text-sm text-gray-500">
                Todo en euros, al cambio del Banco Central Europeo de cada día.
              </p>
            )}
          </div>
          <PeriodSelector value={viewPeriod} onChange={handlePeriodChange} />
        </div>

        {/* Row 2: date navigator + week pills */}
        <div className="rounded-xl bg-white px-4 py-3 shadow-sm">
          <DateNavigator
            period={viewPeriod}
            refDate={refDate}
            weekFilter={weekFilter}
            onPrev={() => navigate(-1)}
            onNext={() => navigate(1)}
            onReset={handleReset}
            onWeekSelect={handleWeekSelect}
          />
        </div>
      </div>

      <UnconvertedNotice currencies={reports?.unconverted_currencies ?? []} />

      {/* ── Evolución del Patrimonio: full width ─────────────────────── */}
      <div className="rounded-xl bg-white p-6 shadow-sm">
        <div className="mb-4 flex items-start justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold text-gray-900">Evolución del Patrimonio</h2>
            <p className="text-sm text-gray-500">Balance reconstruido — {pLabel}</p>
          </div>
        </div>

        {overviewQuery.isError ? (
          <ErrorCard onRetry={() => overviewQuery.refetch()} />
        ) : reports ? (
          <UpdatingArea updating={updating}>
            <LazyBalanceEvolutionChart data={reports.balance} />
          </UpdatingArea>
        ) : (
          <CardSkeleton height="h-80" />
        )}
      </div>

      {reports && (
        <div className="space-y-1 empty:hidden">
          <PendingNotice count={reports.pending_count} />
          <TransfersNotice
            transfers={reports.transfers}
            href={transactionsHref({ categoryId: TRANSFERS_FILTER, ...getDateRange(...period) })}
          />
        </div>
      )}

      {/* ── Two-column grid: Spending donut + Income donut ───────────── */}
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Gasto por Categoría */}
        <div className="rounded-xl bg-white p-6 shadow-sm">
          <div className="mb-4 flex items-start justify-between gap-2">
            <div>
              <h2 className="text-lg font-semibold text-gray-900">Gasto por Categoría</h2>
              <p className="text-sm text-gray-500">{donutTitle}</p>
            </div>
            <span className="flex h-7 w-7 flex-shrink-0 items-center justify-center overflow-hidden rounded-full border border-gray-200">
              <span className="h-full w-1/2 bg-black" />
              <span className="h-full w-1/2 bg-white" />
            </span>
          </div>

          {overviewQuery.isError ? (
            <ErrorCard onRetry={() => overviewQuery.refetch()} />
          ) : reports ? (
            <UpdatingArea updating={updating}>
              <LazySpendingDonutChart
                totalSpending={reports.spending.total_spending}
                categories={reports.spending.categories}
                unassignedRefunds={reports.spending.unassigned_refunds}
                periodLabel={donutTitle}
                onCategoryClick={handleCategoryClick}
              />
            </UpdatingArea>
          ) : (
            <CardSkeleton />
          )}
        </div>

        {/* Ingreso por Categoría */}
        <div className="rounded-xl bg-white p-6 shadow-sm">
          <div className="mb-4 flex items-start justify-between gap-2">
            <div>
              <h2 className="text-lg font-semibold text-gray-900">Ingreso por Categoría</h2>
              <p className="text-sm text-gray-500">{incomeTitle}</p>
            </div>
            <span className="flex h-7 w-7 flex-shrink-0 items-center justify-center overflow-hidden rounded-full border border-gray-200 bg-[#1A5632]">
              <span className="h-3 w-3 rounded-full bg-[#2ECC71]" />
            </span>
          </div>

          {overviewQuery.isError ? (
            <ErrorCard onRetry={() => overviewQuery.refetch()} />
          ) : reports ? (
            <UpdatingArea updating={updating}>
              <LazyIncomeDonutChart
                totalIncome={reports.income.total_income}
                categories={reports.income.categories}
                periodLabel={incomeTitle}
              />
            </UpdatingArea>
          ) : (
            <CardSkeleton />
          )}
        </div>
      </div>

      {/* ── Evolución Temporal: full width ───────────────────────────── */}
      <div className="rounded-xl bg-white p-6 shadow-sm">
        <div className="mb-4 flex items-start justify-between gap-2">
          <div>
            <h2 className="text-lg font-semibold text-gray-900">Evolución Temporal</h2>
            <p className="text-sm text-gray-500">{lineTitle}</p>
          </div>
          <div className="flex flex-shrink-0 items-center gap-3 text-xs font-medium">
            <span className="flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-[#1A5632]" />
              <span className="text-gray-600">Ingresos</span>
            </span>
            <span className="flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-[#2471A3]" />
              <span className="text-gray-600">Gastos</span>
            </span>
          </div>
        </div>

        {overviewQuery.isError ? (
          <ErrorCard onRetry={() => overviewQuery.refetch()} />
        ) : reports ? (
          <UpdatingArea updating={updating}>
            <LazyIncomeExpensesLineChart dataPoints={reports.income_vs_expenses.data_points} />
          </UpdatingArea>
        ) : (
          <CardSkeleton />
        )}
      </div>

      {/* ── Sankey: full width ──────────────────────────────────────────── */}
      <div ref={cashflowRef} className="rounded-xl bg-white p-6 shadow-sm">
        <div className="mb-4">
          <h2 className="text-lg font-semibold text-gray-900">Flujo de Caja</h2>
          <p className="text-sm text-gray-500">
            Recorrido del dinero desde ingresos hasta categorías de gasto.
          </p>
        </div>

        {cashflowQuery.isPending ? (
          <CardSkeleton height="h-[420px]" />
        ) : cashflowQuery.isError ? (
          <ErrorCard onRetry={() => cashflowQuery.refetch()} />
        ) : cashflowQuery.data ? (
          <UpdatingArea updating={cashflowQuery.isPlaceholderData}>
            <LazyCashflowSankeyChart data={cashflowQuery.data} />
            {hasCashflow && refundsLeft > 0 && (
              <p className="mt-4 flex items-start gap-2 px-1 text-sm text-gray-500">
                <Undo2 size={14} className="mt-[3px] shrink-0" />
                <span>
                  El diagrama no incluye <Amount value={refundsLeft} currency="EUR" /> en
                  devoluciones y bonificaciones: superan lo gastado en su categoría o no se sabe de qué gasto son.
                </span>
              </p>
            )}
          </UpdatingArea>
        ) : null}
      </div>

      {/* ── Export button ───────────────────────────────────────────────── */}
      <div className="flex justify-end">
        <ExportCSVButton period={apiPeriod} date={apiDateStr} />
      </div>
    </div>
  );
}
