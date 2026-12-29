'use client';

import { useState } from 'react';
import { AlertTriangle, CheckCircle2, Info } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useInvestmentInsights } from '@/hooks/useInvestments';
import type { InsightLevel } from '@/types/investments';

interface InsightListProps {
  limit?: number;
}

const LEVEL_STYLES: Record<
  InsightLevel,
  { container: string; iconColor: string; label: string }
> = {
  warning: {
    container: 'bg-amber-50/90 text-amber-950',
    iconColor: 'text-amber-600',
    label: 'Atención',
  },
  positive: {
    container: 'bg-[#e9f7ec] text-[#1a4d28]',
    iconColor: 'text-[#216c36]',
    label: 'Destacado',
  },
  info: {
    container: 'bg-[#eef4fa] text-[#1c3b57]',
    iconColor: 'text-[#0060ad]',
    label: 'Dato',
  },
};

function LevelIcon({ level }: { level: InsightLevel }) {
  const cls = `${LEVEL_STYLES[level].iconColor} mt-0.5 shrink-0`;
  if (level === 'warning') return <AlertTriangle size={17} className={cls} />;
  if (level === 'positive') return <CheckCircle2 size={17} className={cls} />;
  return <Info size={17} className={cls} />;
}

export function InsightList({ limit }: InsightListProps) {
  const { sentence } = useAmountText();
  const { data: insights, isLoading, isError } = useInvestmentInsights();
  const [expanded, setExpanded] = useState(false);

  if (isLoading) {
    return (
      <div className="space-y-3">
        {Array.from({ length: limit ?? 3 }, (_, i) => (
          <div
            key={i}
            className="h-16 animate-pulse rounded-2xl bg-[#f3f4f3]"
          />
        ))}
      </div>
    );
  }

  if (isError) {
    return (
      <p className="rounded-2xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#5d605f]">
        No se pudieron cargar los avisos en este momento.
      </p>
    );
  }

  if (!insights || insights.length === 0) {
    return (
      <p className="rounded-2xl bg-[#f3f4f3] px-4 py-4 text-sm text-[#5d605f]">
        No hay avisos relevantes para tu cartera en este momento.
      </p>
    );
  }

  const visible =
    limit !== undefined && !expanded ? insights.slice(0, limit) : insights;
  const hasMore = limit !== undefined && insights.length > limit;

  return (
    <div className="space-y-3">
      {visible.map((insight) => {
        const style = LEVEL_STYLES[insight.level];
        return (
          <div
            key={`${insight.rule}-${insight.title}`}
            className={`flex items-start gap-3 rounded-2xl px-4 py-3.5 ${style.container}`}
          >
            <LevelIcon level={insight.level} />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold leading-snug">{sentence(insight.title)}</p>
              <p className="mt-1 text-xs leading-relaxed opacity-90">
                {sentence(insight.body)}
              </p>
            </div>
          </div>
        );
      })}

      {hasMore && (
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="text-xs font-semibold text-[#0060ad] hover:underline"
        >
          {expanded
            ? 'Mostrar menos avisos'
            : `Ver todos los avisos (${insights.length})`}
        </button>
      )}
    </div>
  );
}
