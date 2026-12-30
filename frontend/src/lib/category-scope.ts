import type { Category, CorrectionScope } from '@/types/categories';

interface Movement {
  isIncome: boolean;
  scope: CorrectionScope;
}

/** What the server says. A former version only says whether there is a merchant. */
export function scopeOf(movement: {
  correction_scope?: CorrectionScope;
  has_merchant?: boolean;
}): CorrectionScope {
  return movement.correction_scope ?? (movement.has_merchant ? 'single_default' : 'single_only');
}

/**
 * Why a category can only be for this movement, or null if it can also be for the
 * others of its shop or person. The server has the same rules.
 */
export function onlyThisReason(
  { isIncome, scope }: Movement,
  category: Pick<Category, 'type'> | null,
): string | null {
  if (!category) return 'Solo cambia este movimiento.';
  if (isIncome && category.type === 'expense') {
    return 'Solo cambia este movimiento: es un ingreso y la categoría es de gastos.';
  }
  if (!isIncome && category.type === 'income') {
    return 'Solo cambia este movimiento: es un gasto y la categoría es de ingresos.';
  }
  if (scope === 'single_only') {
    return 'Solo cambia este movimiento: su texto no basta para reconocer otros del mismo comercio o persona.';
  }
  return null;
}

/** Whether the others follow, until the user says otherwise. */
export function followsByDefault(
  { scope }: Pick<Movement, 'scope'>,
  category: Pick<Category, 'is_one_off'> | null,
): boolean {
  return scope === 'merchant_default' && !category?.is_one_off;
}
