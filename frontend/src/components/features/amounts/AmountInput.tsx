'use client';

import { useId, useState, type InputHTMLAttributes, type Ref } from 'react';
import { useHiddenAmounts } from '@/hooks/useHiddenAmounts';

interface AmountInputProps extends InputHTMLAttributes<HTMLInputElement> {
  ref?: Ref<HTMLInputElement>;
  wrapperClassName?: string;
  align?: 'left' | 'right';
}

function variantFromId(id: string): string {
  let sum = 0;
  for (let i = 0; i < id.length; i += 1) sum += id.charCodeAt(i);
  return String(sum % 5);
}

/**
 * Monetary form input that covers non-empty values with a decorative mosaic while
 * privacy mode is active and the field is not focused. Focusing reveals it for editing.
 */
export function AmountInput({
  ref,
  wrapperClassName = 'w-full',
  align = 'left',
  className = '',
  style,
  value,
  defaultValue,
  onFocus,
  onBlur,
  ...rest
}: AmountInputProps) {
  const hidden = useHiddenAmounts();
  const [focused, setFocused] = useState(false);
  const id = useId();

  const rawValue = value !== undefined ? String(value) : String(defaultValue ?? '');
  const hasValue = rawValue.trim().length > 0;
  const masked = hidden && hasValue && !focused;
  const variant = variantFromId(id);

  return (
    <span className={`relative inline-flex items-center ${wrapperClassName}`}>
      <input
        {...rest}
        ref={ref}
        data-amount-input=""
        value={value}
        defaultValue={defaultValue}
        onFocus={(event) => {
          setFocused(true);
          onFocus?.(event);
        }}
        onBlur={(event) => {
          setFocused(false);
          onBlur?.(event);
        }}
        style={masked ? { ...style, color: 'transparent', caretColor: 'transparent' } : style}
        className={`${className} ${masked ? 'select-none' : ''}`}
      />
      {masked && (
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute top-1/2 flex -translate-y-1/2 items-center text-[#303333] ${
            align === 'right' ? 'right-3' : 'left-3'
          }`}
        >
          <span className="amount-mosaic" data-variant={variant} />
        </span>
      )}
    </span>
  );
}
