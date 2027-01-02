import { AlertTriangle } from 'lucide-react';
import { unconvertedNoticeText } from '@/lib/unconverted';

interface UnconvertedNoticeProps {
  currencies: string[];
  counts?: Record<string, number>;
}

/** Which money the figures of the page leave out, for want of an exchange rate. */
export function UnconvertedNotice({ currencies, counts }: UnconvertedNoticeProps) {
  const text = unconvertedNoticeText(currencies, counts);
  if (!text) return null;
  return (
    <p
      role="status"
      className="flex items-center gap-3 rounded-2xl bg-amber-50 px-5 py-4 text-sm text-amber-800"
    >
      <AlertTriangle size={16} className="shrink-0" />
      {text}
    </p>
  );
}
