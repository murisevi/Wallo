import type { QueryClient } from '@tanstack/react-query';
import { preloadCharts } from '@/components/charts';
import { queries } from '@/lib/queries';
import { currentReportParams } from '@/lib/report-period';
import { readTransactionFilters } from '@/lib/transaction-filters';

/** What each section asks for first, exactly as its page does. */
const SECTIONS: Record<string, (queryClient: QueryClient, params: URLSearchParams) => void> = {
  '/dashboard': (client) => {
    void client.prefetchQuery(queries.dashboard());
    void client.prefetchQuery(queries.connections());
  },
  '/transactions': (client, params) => {
    void client.prefetchQuery(queries.transactions(readTransactionFilters(params)));
    void client.prefetchQuery(queries.accounts());
  },
  '/budgets': (client) => {
    const today = new Date();
    void client.prefetchQuery(queries.budgets(today.getMonth() + 1, today.getFullYear()));
  },
  '/goals': (client) => {
    void client.prefetchQuery(queries.goals());
  },
  '/investments': (client) => {
    void client.prefetchQuery(queries.investmentConnection());
  },
  '/reports': (client) => {
    preloadCharts();
    const { period, date } = currentReportParams();
    void client.prefetchQuery(queries.reportsOverview(period, date));
  },
  '/recurring': (client) => {
    void client.prefetchQuery(queries.recurringList({ include_ended: true }));
  },
  '/settings': (client) => {
    void client.prefetchQuery(queries.profile());
    void client.prefetchQuery(queries.allConnections());
  },
};

/** Request the first data of a section that the user is about to open. */
export function prefetchSection(queryClient: QueryClient, href: string): void {
  const [path, query] = href.split('?');
  SECTIONS[path]?.(queryClient, new URLSearchParams(query));
}
