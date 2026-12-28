import { ArrowLeftRight } from 'lucide-react';
import type { Transfer } from '@/types';
import { transferRoute } from '@/lib/transfers';

/** Takes the place of the category, which a transfer does not use. */
export function TransferBadge({ transfer }: { transfer: Transfer }) {
  const label = `Traspaso: ${transferRoute(transfer)}`;
  return (
    <span
      title={label}
      className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-full bg-[#e8f0f8] px-3 py-1 text-xs font-semibold text-[#0060ad]"
    >
      <ArrowLeftRight size={12} className="shrink-0" />
      <span className="truncate">{label}</span>
    </span>
  );
}
