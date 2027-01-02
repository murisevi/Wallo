'use client';

import { useState, type ReactNode } from 'react';
import { Info } from 'lucide-react';

export type MetricTone = 'neutral' | 'positive' | 'negative';

interface MetricCardProps {
  label: string;
  value: ReactNode | null;
  help?: string;
  tone?: MetricTone;
  subtext?: ReactNode | null;
}

const TONE_CLASS: Record<MetricTone, string> = {
  neutral: 'text-[#303333]',
  positive: 'text-[#216c36]',
  negative: 'text-red-600',
};

export function MetricCard({
  label,
  value,
  help,
  tone = 'neutral',
  subtext,
}: MetricCardProps) {
  const [showHelp, setShowHelp] = useState(false);
  const missing = value === null;

  return (
    <div className="rounded-2xl bg-white p-5 shadow-card movil:p-4">
      <div className="flex items-start justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wider text-[#5d605f]">
          {label}
        </span>
        {help && (
          <button
            type="button"
            onClick={() => setShowHelp((prev) => !prev)}
            title={help}
            aria-label={`Explicación de ${label}`}
            aria-expanded={showHelp}
            className="shrink-0 rounded-full p-0.5 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#0060ad] transition-colors"
          >
            <Info size={14} />
          </button>
        )}
      </div>

      <p
        className={`mt-2 text-xl font-bold tracking-tight tabular-nums movil:text-lg ${
          missing ? 'text-base font-medium text-[#5d605f]' : TONE_CLASS[tone]
        }`}
      >
        {missing ? 'Faltan datos' : value}
      </p>

      {subtext && !missing && (
        <p className="mt-1 text-xs text-[#5d605f]">{subtext}</p>
      )}

      {showHelp && help && (
        <p className="mt-2.5 rounded-xl bg-[#f3f4f3] px-3 py-2 text-xs leading-relaxed text-[#5d605f]">
          {help}
        </p>
      )}
    </div>
  );
}
