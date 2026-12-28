import { formatDate } from '@/lib/format';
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
    return {
      connection,
      severity: 'warning',
      message:
        connection.sync_error === 'rate_limited'
          ? `${bank} no admite más consultas por ahora. Lo intentaremos dentro de unas horas.`
          : `No hemos podido actualizar todos los datos de ${bank}. Volveremos a intentarlo.`,
      canRenew: false,
    };
  }
  return null;
}

/**
 * When the figures on screen were true. They add up several banks, so it is the oldest of
 * their dates. Those that expired are left out: they have a notice of their own.
 */
export function lastBankUpdate(connections: BankConnection[]): string | null {
  const dates = connections
    .filter((connection) => connection.status === 'active' && connection.last_synced_at)
    .map((connection) => connection.last_synced_at as string);
  return dates.length === 0
    ? null
    : dates.reduce((a, b) => (new Date(a).getTime() <= new Date(b).getTime() ? a : b));
}
