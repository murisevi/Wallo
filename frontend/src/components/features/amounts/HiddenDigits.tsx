'use client';

import { useId } from 'react';
import { useHiddenAmounts } from '@/hooks/useHiddenAmounts';
import { splitAmount } from '@/lib/hidden-amounts';

export type AmountSize = 'default' | 'large';

interface HiddenDigitsProps {
  text: string;
  size?: AmountSize;
}

function variantFromId(id: string): string {
  let sum = 0;
  for (let i = 0; i < id.length; i += 1) sum += id.charCodeAt(i);
  return String(sum % 5);
}

/**
 * Replaces only the numeric part of an already-formatted amount with a decorative mosaic
 * when privacy mode is active, omitting the real digits from the DOM.
 */
export function HiddenDigits({ text, size = 'default' }: HiddenDigitsProps) {
  const hidden = useHiddenAmounts();
  const id = useId();
  const parts = splitAmount(text);

  if (!parts) return <>{text}</>;

  const variant = size === 'large' ? 'large' : variantFromId(id);

  return (
    <span className="amount">
      {parts.before}
      <span className="amount-digits" data-amount="">
        {hidden ? (
          <>
            <span className="amount-mosaic" data-variant={variant} aria-hidden="true" />
            <span className="sr-only">importe oculto</span>
          </>
        ) : (
          parts.digits
        )}
      </span>
      {parts.after}
    </span>
  );
}
