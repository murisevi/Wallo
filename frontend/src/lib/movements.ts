/** How the movements are shown, whatever the screen. */
import type { Transaction } from '@/types';

export function movementTitle({ description, creditor_name, debtor_name }: Transaction): string {
  return description ?? creditor_name ?? debtor_name ?? 'Transacción';
}
