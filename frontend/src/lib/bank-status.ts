import { formatDate, relativeTime } from '@/lib/format';
import type { BankConnection } from '@/types/settings';

const DAY_MS = 24 * 60 * 60_000;
/** Enough time to renew a consent before the bank stops answering. */
const WARN_BEFORE_MS = 14 * DAY_MS;

export interface BankNotice {
  connection: BankConnection;
  severity: 'error' | 'warning';
  message: string;
  /** Whether the user can solve it by authorising the bank again. */
  canRenew: boolean;
}

/** What the user should know about a connection, or null if everything is fine. */
export function bankNotice(connection: BankConnection, now = Date.now()): BankNotice | null {
  const { bank_name: bank, session_valid_until: until } = connection;
  if (connection.status === 'disconnected') return null;
  if (connection.status === 'expired') {
    return {
      connection,
      severity: 'error',
      message: `Tu permiso con ${bank} ha caducado y sus datos ya no se actualizan.`,
      canRenew: true,
    };
  }
  if (until && new Date(until).getTime() - now < WARN_BEFORE_MS) {
    const day = formatDate(new Date(until), { day: 'numeric', month: 'long' });
    return {
      connection,
      severity: 'warning',
      message: `Tu permiso con ${bank} caduca el ${day}.`,
      canRenew: true,
    };
  }
  if (connection.sync_error) {
    const reason =
      connection.sync_error === 'rate_limited'
        ? `${bank} no admite más consultas por ahora. Lo intentaremos dentro de unas horas.`
        : `No hemos podido actualizar todos los datos de ${bank}.`;
    const last = connection.last_success_at;
    return {
      connection,
      severity: 'warning',
      message: last
        ? `${reason} Los últimos completos son de ${relativeTime(last, now).toLowerCase()}.`
        : reason,
      canRenew: false,
    };
  }
  return null;
}

/**
 * How old the figures on screen are, e.g. "Actualizado hace 8 min, salvo BBVA". They add up
 * several banks, so it is the oldest of their dates. A bank whose last sync failed is not
 * hidden behind the others: it is named. Those that expired have a notice of their own.
 */
export function lastBankUpdate(connections: BankConnection[], now = Date.now()): string | null {
  const active = connections.filter((connection) => connection.status === 'active');
  if (active.length === 0) return null;
  const updated = active.filter((bank) => bank.last_success_at && !bank.sync_error);
  // If all of them failed, at least how old is what there is.
  const dated = updated.length > 0 ? updated : active.filter((bank) => bank.last_success_at);
  if (dated.length === 0) return 'Sin actualización completa todavía';
  const oldest = dated
    .map((bank) => bank.last_success_at as string)
    .reduce((a, b) => (new Date(a).getTime() <= new Date(b).getTime() ? a : b));
  const label = updated.length > 0 ? 'Actualizado' : 'Última actualización completa:';
  const others = new Set(active.filter((bank) => !dated.includes(bank)).map((b) => b.bank_name));
  const except = others.size > 0 ? `, salvo ${new Intl.ListFormat('es-ES').format(others)}` : '';
  return `${label} ${relativeTime(oldest, now).toLowerCase()}${except}`;
}

/** Whether the server is downloading now, also for another tab or device. */
export function isServerSyncing(connections: BankConnection[] | undefined): boolean {
  return connections?.some((connection) => connection.is_syncing) ?? false;
}
