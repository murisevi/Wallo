import { AlertTriangle } from 'lucide-react';

interface UnconvertedNoticeProps {
  currencies: string[];
}

/** Which money the figures of the page leave out, for want of an exchange rate. */
export function UnconvertedNotice({ currencies }: UnconvertedNoticeProps) {
  if (currencies.length === 0) return null;
  const names = new Intl.ListFormat('es-ES').format(currencies);
  return (
    <p
      role="status"
      className="flex items-center gap-3 rounded-2xl bg-amber-50 px-5 py-4 text-sm text-amber-800"
    >
      <AlertTriangle size={16} className="shrink-0" />
      Las cifras no incluyen tu dinero en {names}: aún no hay tipo de cambio.
    </p>
  );
}
