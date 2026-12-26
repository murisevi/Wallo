/**
 * All the Recharts charts behind a single dynamic import (see index.tsx). With one
 * import() per chart, the bundler puts a whole copy of Recharts in each chunk.
 */
export { default as BalanceEvolutionChart } from '@/components/features/BalanceEvolutionChart';
export { default as IncomeDonutChart } from '@/components/features/IncomeDonutChart';
export { default as IncomeExpensesLineChart } from '@/components/features/IncomeExpensesLineChart';
export { default as SpendingDonutChart } from '@/components/features/SpendingDonutChart';
export { default as AllocationChart } from '@/components/features/investments/AllocationChart';
export { default as DividendsChart } from '@/components/features/investments/DividendsChart';
export { default as DrawdownChart } from '@/components/features/investments/DrawdownChart';
export { default as NavChart } from '@/components/features/investments/NavChart';
export { default as PerformanceChart } from '@/components/features/investments/PerformanceChart';
