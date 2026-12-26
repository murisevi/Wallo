// frontend/src/components/features/investments/format.ts
// Spanish formatting helpers for investments numbers, dates and section names.

const MINUS = '\u2212';

const SECTION_LABELS: Record<string, string> = {
  OpenPositions: 'Posiciones abiertas (Open Positions)',
  Trades: 'Operaciones (Trades)',
  CashTransactions: 'Transacciones de efectivo (Cash Transactions)',
  Transfers: 'Transferencias (Transfers)',
  OpenDividendAccruals: 'Dividendos devengados pendientes (Open Dividend Accruals)',
  ConversionRates: 'Tipos de cambio (Currency Conversion Rates)',
  ChangeInNAV: 'Cambio en el NAV (Change in NAV)',
};

export function sectionLabel(section: string): string {
  return SECTION_LABELS[section] ?? section;
}

export function formatMoney(
  value: string | number,
  currency = 'EUR',
  options?: { signed?: boolean; decimals?: number },
): string {
  const num = typeof value === 'string' ? Number.parseFloat(value) : value;
  if (!Number.isFinite(num)) return 'Faltan datos';

  const decimals = options?.decimals ?? 2;
  const abs = Math.abs(num);
  const formatted = new Intl.NumberFormat('es-ES', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(abs);

  const suffix = currency === 'EUR' ? '€' : currency;
  const sign =
    num < -1e-9 ? MINUS : options?.signed && num > 1e-9 ? '+' : '';
  return `${sign}${formatted} ${suffix}`;
}

export function formatPercent(
  fraction: number | null | undefined,
  options?: { signed?: boolean; decimals?: number },
): string {
  if (fraction === null || fraction === undefined || !Number.isFinite(fraction)) {
    return 'Faltan datos';
  }
  const decimals = options?.decimals ?? 1;
  const pct = fraction * 100;
  const abs = Math.abs(pct);
  const formatted = new Intl.NumberFormat('es-ES', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(abs);

  const sign =
    pct < -1e-9 ? MINUS : options?.signed && pct > 1e-9 ? '+' : '';
  return `${sign}${formatted} %`;
}

export function formatNumber(
  value: number | string | null | undefined,
  decimals = 2,
): string {
  if (value === null || value === undefined) return 'Faltan datos';
  const num = typeof value === 'string' ? Number.parseFloat(value) : value;
  if (!Number.isFinite(num)) return 'Faltan datos';
  const abs = Math.abs(num);
  const formatted = new Intl.NumberFormat('es-ES', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(abs);
  return num < -1e-9 ? `${MINUS}${formatted}` : formatted;
}

export function formatPoints(
  fraction: number,
  options?: { signed?: boolean; decimals?: number },
): string {
  const decimals = options?.decimals ?? 1;
  const pts = fraction * 100;
  const abs = Math.abs(pts);
  const formatted = new Intl.NumberFormat('es-ES', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(abs);
  const sign =
    pts < -1e-9 ? MINUS : options?.signed && pts > 1e-9 ? '+' : '';
  return `${sign}${formatted}`;
}

export function formatDayMonth(isoDate: string): string {
  const parts = isoDate.split('-');
  if (parts.length !== 3) return isoDate;
  return `${parts[2]}/${parts[1]}`;
}

export function formatFullDate(isoDate: string | null | undefined): string {
  if (!isoDate) return '—';
  const parts = isoDate.split('-');
  if (parts.length !== 3) return isoDate;
  return `${parts[2]}/${parts[1]}/${parts[0]}`;
}

export function formatShortDateLabel(isoDate: string): string {
  const date = new Date(`${isoDate}T00:00:00`);
  if (Number.isNaN(date.getTime())) return isoDate;
  return date.toLocaleDateString('es-ES', { day: 'numeric', month: 'short' });
}

export function formatMonthYear(isoMonth: string): string {
  const date = new Date(`${isoMonth}T00:00:00`);
  if (Number.isNaN(date.getTime())) return isoMonth;
  return date.toLocaleDateString('es-ES', { month: 'short', year: '2-digit' });
}

export function formatQuantity(value: string | null): string {
  if (value === null) return '—';
  const num = Number.parseFloat(value);
  if (!Number.isFinite(num)) return value;
  return new Intl.NumberFormat('es-ES', {
    minimumFractionDigits: 0,
    maximumFractionDigits: 4,
  }).format(num);
}

export function validateToken(raw: string): string | null {
  const trimmed = raw.trim();
  if (!/^\d{10,64}$/.test(trimmed)) {
    return 'El token debe contener solo números (entre 10 y 64 dígitos).';
  }
  return null;
}

export function validateQueryId(raw: string): string | null {
  const trimmed = raw.trim();
  if (!/^\d{1,20}$/.test(trimmed)) {
    return 'El ID de consulta debe contener solo números (entre 1 y 20 dígitos).';
  }
  return null;
}
