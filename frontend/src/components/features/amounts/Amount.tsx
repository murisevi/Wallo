'use client';

import { formatCurrency } from '@/lib/format';
import { HiddenDigits, type AmountSize } from './HiddenDigits';

interface AmountProps {
  value: string | number | null | undefined;
  currency: string;
  decimals?: number;
  size?: AmountSize;
}

export function Amount({ value, currency, decimals = 2, size }: AmountProps) {
  if (value === null || value === undefined) return <>—</>;
  const num = typeof value === 'string' ? Number.parseFloat(value) : value;
  if (!Number.isFinite(num)) return <>—</>;
  return <HiddenDigits text={formatCurrency(num, currency, decimals)} size={size} />;
}
