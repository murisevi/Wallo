import type { InvestmentConnectionResponse } from '@/types/investments';

/** A running job that needs a new sync was interrupted. Only a pending recovery
 * should keep the user waiting in that case. */
export function isInvestmentSyncRunning(
  connection: InvestmentConnectionResponse | null | undefined,
  recovering = false,
): boolean {
  return connection?.sync_status === 'running' && (!connection.needs_sync || recovering);
}
