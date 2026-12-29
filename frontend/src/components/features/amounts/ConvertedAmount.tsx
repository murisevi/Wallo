'use client';

import { convertedLabel } from '@/lib/format';
import { HiddenDigits } from './HiddenDigits';

interface ConvertedAmountProps {
  held: string;
  converted: string | number | null;
  currency: string;
  as?: 'p' | 'span';
  className?: string;
}

export function ConvertedAmount({
  held,
  converted,
  currency,
  as,
  className,
}: ConvertedAmountProps) {
  const label = convertedLabel(held, converted, currency);
  if (!label) return null;

  const content = <HiddenDigits text={label} />;
  if (as === 'p') return <p className={className}>{content}</p>;
  if (as === 'span' || className) return <span className={className}>{content}</span>;
  return content;
}
