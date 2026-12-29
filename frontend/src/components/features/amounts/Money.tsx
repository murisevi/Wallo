'use client';

import { formatMoney } from '@/components/features/investments/format';
import { HiddenDigits, type AmountSize } from './HiddenDigits';

interface MoneyProps {
  value: string | number;
  currency?: string;
  signed?: boolean;
  decimals?: number;
  size?: AmountSize;
}

export function Money({ value, currency = 'EUR', signed, decimals, size }: MoneyProps) {
  return (
    <HiddenDigits
      text={formatMoney(value, currency, { signed, decimals })}
      size={size}
    />
  );
}
