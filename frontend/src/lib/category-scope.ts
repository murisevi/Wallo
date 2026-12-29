import type { Category } from '@/types/categories';

interface Movement {
  isIncome: boolean;
  /** Whether Wallo can recognise others of the same shop or person. */
  hasMerchant: boolean;
}

/**
 * Why a category can only be for this movement, or null if it can also be for the
 * others of its shop or person. The server has the same rules.
 */
export function onlyThisReason(
  { isIncome, hasMerchant }: Movement,
  category: Pick<Category, 'type'> | null,
): string | null {
  if (!category) return 'Solo cambia este movimiento.';
  if (!hasMerchant) {
    return 'Solo cambia este movimiento: su texto no basta para reconocer otros del mismo comercio o persona.';
  }
  if (isIncome && category.type === 'expense') {
    return 'Solo cambia este movimiento: es un ingreso y la categoría es de gastos.';
  }
  if (!isIncome && category.type === 'income') {
    return 'Solo cambia este movimiento: es un gasto y la categoría es de ingresos.';
  }
  return null;
}
