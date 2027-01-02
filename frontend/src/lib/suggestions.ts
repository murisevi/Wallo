import type {
  AcceptSuggestionsResponse,
  SeenSuggestion,
  UnconfirmedMerchant,
} from '@/types/categories';

export const movementsLabel = (count: number) =>
  `${count} ${count === 1 ? 'movimiento' : 'movimientos'}`;

/** After choosing a category, which others of the same shop may follow. */
export function categorySavedLabel(changed: number): string {
  return changed > 1 ? `Categoría actualizada en ${movementsLabel(changed)}` : 'Categoría actualizada';
}

/** What it sells changes each time, so an answer is only for its last movement. */
export function isDecidedOneByOne({ correction_scope }: UnconfirmedMerchant): boolean {
  return correction_scope !== undefined && correction_scope !== 'merchant_default';
}

/** What the list shows as the suggestion of each shop, for the server to compare. */
export function seenSuggestions(merchants: UnconfirmedMerchant[]): SeenSuggestion[] {
  return merchants.flatMap(({ transaction_id, suggested_category }) =>
    suggested_category ? [{ transaction_id, category_id: suggested_category.id }] : [],
  );
}

/** What was done, and what was not because it is no longer what the list showed. */
export function acceptedMessage({
  accepted,
  skipped,
  also_updated,
}: AcceptSuggestionsResponse): string {
  const done = `${movementsLabel(accepted + also_updated)} con categoría`;
  if (!skipped) return done;
  return `${done}. Sin confirmar porque han cambiado: ${skipped}`;
}
