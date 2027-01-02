'use client';

import { useAmountText } from '@/hooks/useHiddenAmounts';

interface CategoryBadgeProps {
  name: string;
  /** Hex color from the category object, e.g. "#F97316" */
  color: string;
  method?: string | null;
  /** If provided, the badge becomes a clickable button */
  onClick?: () => void;
}

/**
 * Pill badge for a transaction category.
 *
 * - Background: 12% opacity tint of `color` (CSS hex + "20").
 * - Keep the hue, darkening even very light custom colours for readable text.
 * - Suggestion: dashed border + "?" suffix to signal the user should confirm or correct.
 */
export function CategoryBadge({
  name,
  color,
  method,
  onClick,
}: CategoryBadgeProps) {
  const { sentence } = useAmountText();
  const isSuggested = method === 'keyword_suggested' || method === 'merchant_suggested';

  const Tag = onClick ? 'button' : 'span';

  return (
    <Tag
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      title={
        isSuggested
          ? 'Categoría sugerida — haz clic para confirmar o cambiar'
          : undefined
      }
      className={[
        'inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-semibold text-[#303333]',
        isSuggested ? 'border border-dashed' : '',
        onClick
          ? 'cursor-pointer hover:underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/50'
          : '',
      ]
        .filter(Boolean)
        .join(' ')}
      style={{
        backgroundColor: `${color}20`,
        color: `color-mix(in srgb, ${color} 45%, black)`,
      }}
    >
      {sentence(name)}
      {isSuggested && (
        <>
          <span className="font-bold" aria-hidden="true">
            ?
          </span>
          <span className="sr-only"> (sugerida)</span>
        </>
      )}
    </Tag>
  );
}
