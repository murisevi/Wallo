import { Ban, Undo2 } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { activeRefund, refundLabel } from '@/lib/refunds';
import type { Transaction } from '@/types';

interface MovementMarkProps {
  transaction: Transaction;
  /** To choose another category. What was sent back or cancelled does not use it. */
  onEdit?: () => void;
}

const PILL =
  'inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold';
const PLAIN = 'bg-[#f3f4f3] text-[#5d605f]';

/** Takes the place of the category if the movement does not count as it seems. */
export function MovementMark({ transaction, onEdit }: MovementMarkProps) {
  const { sentence } = useAmountText();
  if (transaction.is_cancelled) {
    return (
      <span title="El banco no lo completó: no cuenta" className={`${PILL} ${PLAIN}`}>
        <Ban size={12} className="shrink-0" aria-hidden="true" />
        Cancelado
      </span>
    );
  }

  const refund = activeRefund(transaction);
  if (!refund) return null;
  const label = sentence(refundLabel(refund));
  const color = refund.category?.color;
  const isButton = onEdit && refund.kind === 'refund';
  const Tag = isButton ? 'button' : 'span';
  return (
    <Tag
      type={isButton ? 'button' : undefined}
      title={label}
      onClick={isButton ? onEdit : undefined}
      className={`${PILL} ${color ? '' : PLAIN} ${
        isButton
          ? 'cursor-pointer outline-none transition-opacity hover:opacity-75 focus-visible:ring-2 focus-visible:ring-[#0060ad]/40'
          : ''
      }`}
      style={color ? { backgroundColor: `${color}20`, color } : undefined}
    >
      <Undo2 size={12} className="shrink-0" aria-hidden="true" />
      <span className="truncate">{label}</span>
    </Tag>
  );
}
