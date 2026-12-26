'use client';

/**
 * Every chart, loaded on demand: a pulse skeleton holds its place while the code arrives.
 *
 * React.lazy (and next/dynamic with it) is not used on purpose: it suspends each time a
 * chart mounts, and React then keeps the skeleton for at least 300 ms, even with the code
 * already in memory. These render at once from the second chart on.
 */
import { memo, useEffect, useState, type ComponentType } from 'react';

type Loader<Module> = { current: Module | null; load: () => Promise<Module> };

function createLoader<Module>(importModule: () => Promise<Module>): Loader<Module> {
  const loader: Loader<Module> = {
    current: null,
    load: async () => {
      loader.current ??= await importModule();
      return loader.current;
    },
  };
  return loader;
}

// All the Recharts charts share this import, so that they share one chunk.
const rechartsCharts = createLoader(() => import('./recharts-charts'));
const sankeyChart = createLoader(() => import('@/components/features/CashflowSankeyChart'));

/** Start to download the charts code, to have it by the time the data arrives. */
export function preloadCharts(): void {
  // If it fails, the chart itself asks for the code again.
  rechartsCharts.load().catch(() => undefined);
}

function lazyChart<Module, Props extends object>(
  loader: Loader<Module>,
  pick: (module: Module) => ComponentType<Props>,
  skeletonHeight: string,
) {
  function LazyChart(props: Props) {
    // In a function: React would call a component given as is, taking it for an updater.
    const [Chart, setChart] = useState(() => (loader.current ? pick(loader.current) : null));
    const [error, setError] = useState<unknown>(null);

    useEffect(() => {
      if (!Chart) loader.load().then((module) => setChart(() => pick(module)), setError);
    }, [Chart]);

    // To the error page of the section, which offers to try again.
    if (error) throw error;
    if (!Chart) {
      return (
        <div className={`${skeletonHeight} w-full animate-pulse rounded-lg bg-gray-200`} />
      );
    }
    return <Chart {...props} />;
  }
  // Drawing a chart is expensive: only when its own data changes.
  return memo(LazyChart);
}

export const LazySpendingDonutChart = lazyChart(
  rechartsCharts,
  (charts) => charts.SpendingDonutChart,
  'h-72',
);
export const LazyIncomeDonutChart = lazyChart(
  rechartsCharts,
  (charts) => charts.IncomeDonutChart,
  'h-72',
);
export const LazyIncomeExpensesLineChart = lazyChart(
  rechartsCharts,
  (charts) => charts.IncomeExpensesLineChart,
  'h-72',
);
export const LazyBalanceEvolutionChart = lazyChart(
  rechartsCharts,
  (charts) => charts.BalanceEvolutionChart,
  'h-80',
);
export const LazyCashflowSankeyChart = lazyChart(
  sankeyChart,
  (module) => module.default,
  'h-[420px]',
);
export const LazyNavChart = lazyChart(rechartsCharts, (charts) => charts.NavChart, 'h-72');
export const LazyPerformanceChart = lazyChart(
  rechartsCharts,
  (charts) => charts.PerformanceChart,
  'h-72',
);
export const LazyDrawdownChart = lazyChart(
  rechartsCharts,
  (charts) => charts.DrawdownChart,
  'h-52',
);
export const LazyAllocationChart = lazyChart(
  rechartsCharts,
  (charts) => charts.AllocationChart,
  'h-60',
);
export const LazyDividendsChart = lazyChart(
  rechartsCharts,
  (charts) => charts.DividendsChart,
  'h-60',
);
