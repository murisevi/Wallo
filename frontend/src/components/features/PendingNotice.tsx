import { Clock } from 'lucide-react';
import { pendingLabel } from '@/lib/pending';

interface PendingNoticeProps {
  count: number;
}

/** That some figures of the page may still change. It is usual, so it does not warn. */
export function PendingNotice({ count }: PendingNoticeProps) {
  const label = pendingLabel(count);
  if (!label) return null;
  return (
    <p role="status" className="flex items-start gap-2 px-1 text-sm text-gray-500">
      <Clock size={14} className="mt-[3px] shrink-0" aria-hidden="true" />
      {label}
    </p>
  );
}
