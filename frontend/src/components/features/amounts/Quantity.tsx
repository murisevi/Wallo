'use client';

import { formatQuantity } from '@/components/features/investments/format';
import { HiddenDigits } from './HiddenDigits';

interface QuantityProps {
  value: string | null;
}

export function Quantity({ value }: QuantityProps) {
  return <HiddenDigits text={formatQuantity(value)} />;
}
