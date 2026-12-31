/** How many movements of the figures may still change, or null if there are none. */
export function pendingLabel(count: number): string | null {
  if (count === 0) return null;
  return count === 1
    ? 'Incluye 1 movimiento pendiente, que el banco aún no ha confirmado.'
    : `Incluye ${count} movimientos pendientes, que el banco aún no ha confirmado.`;
}
