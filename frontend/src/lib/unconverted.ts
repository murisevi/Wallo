const listFormat = new Intl.ListFormat('es-ES');

/**
 * Text for UnconvertedNotice.
 *
 * When per-currency movement counts are present (Reports, E9), says how many
 * movements were left out ("No incluye 3 movimientos en SEK"). Falls back to the
 * account-level phrasing when only balance currencies lack a rate.
 */
export function unconvertedNoticeText(
  currencies: string[],
  counts?: Record<string, number>,
): string | null {
  const counted = Object.entries(counts ?? {})
    .filter(([, count]) => count > 0)
    .sort(([a], [b]) => a.localeCompare(b));
  const countedCodes = new Set(counted.map(([code]) => code));
  const balanceOnly = [...new Set(currencies)]
    .filter((code) => !countedCodes.has(code))
    .sort((a, b) => a.localeCompare(b));

  if (counted.length === 0 && balanceOnly.length === 0) return null;

  if (counted.length === 0) {
    return `Las cifras no incluyen tu dinero en ${listFormat.format(balanceOnly)}: aún no hay tipo de cambio.`;
  }

  const parts = counted.map(
    ([code, count]) => `${count} ${count === 1 ? 'movimiento' : 'movimientos'} en ${code}`,
  );
  if (balanceOnly.length > 0) {
    parts.push(`tu dinero en ${listFormat.format(balanceOnly)}`);
  }
  return `No incluye ${listFormat.format(parts)}: aún no hay tipo de cambio.`;
}
