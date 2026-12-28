import { ArrowLeftRight } from 'lucide-react';
import type { Transfer } from '@/types';
import { transferRoute } from '@/lib/transfers';

interface TransferBadgeProps {
  transfer: Transfer;
  /** Leave only the banks on narrow screens, where the rest does not fit. */
  isShort?: boolean;
}

/** Takes the place of the category, which a transfer does not use. */
export function TransferBadge({ transfer, isShort = false }: TransferBadgeProps) {
  const route = transferRoute(transfer);
  return (
    <span
      title={`Traspaso: ${route}`}
      className="inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-full bg-[#e8f0f8] px-3 py-1 text-xs font-semibold text-[#0060ad]"
    >
      <ArrowLeftRight size={12} className="shrink-0" />
      <span className="truncate">
        <span className={isShort ? 'max-sm:sr-only' : undefined}>Traspaso: </span>
        {route}
      </span>
    </span>
  );
}
