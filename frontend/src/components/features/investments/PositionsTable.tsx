'use client';

import { useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, ArrowUpDown } from 'lucide-react';
import { Money, Quantity } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import type { PositionResponse } from '@/types/investments';
import { formatPercent, sectionLabel } from './format';

type SortKey = 'weight' | 'gain' | 'return';
type SortDirection = 'asc' | 'desc';

interface PositionsTableProps {
  positions: PositionResponse[];
  baseCurrency: string;
  emptySections: string[];
}

function signedToneClass(value: number | null): string {
  if (value === null || Math.abs(value) < 1e-9) return 'text-[#5d605f]';
  return value > 0 ? 'text-[#216c36]' : 'text-red-600';
}

function SortIcon({
  active,
  direction,
}: {
  active: boolean;
  direction: SortDirection;
}) {
  if (!active) return <ArrowUpDown size={13} className="opacity-50" />;
  return direction === 'desc' ? <ArrowDown size={13} /> : <ArrowUp size={13} />;
}

export function PositionsTable({
  positions,
  baseCurrency,
  emptySections,
}: PositionsTableProps) {
  const { sentence } = useAmountText();
  const [sortKey, setSortKey] = useState<SortKey>('weight');
  const [direction, setDirection] = useState<SortDirection>('desc');

  function handleSort(key: SortKey) {
    if (sortKey === key) {
      setDirection((prev) => (prev === 'desc' ? 'asc' : 'desc'));
    } else {
      setSortKey(key);
      setDirection('desc');
    }
  }

  const sorted = useMemo(() => {
    const list = [...positions];
    const mult = direction === 'desc' ? -1 : 1;
    list.sort((a, b) => {
      if (sortKey === 'weight') {
        return (a.weight - b.weight) * mult;
      }
      if (sortKey === 'gain') {
        return (
          (Number.parseFloat(a.unrealized_pnl_base) -
            Number.parseFloat(b.unrealized_pnl_base)) *
          mult
        );
      }
      const aRet = a.unrealized_pnl_pct ?? -Infinity;
      const bRet = b.unrealized_pnl_pct ?? -Infinity;
      return (aRet - bRet) * mult;
    });
    return list;
  }, [positions, sortKey, direction]);

  if (positions.length === 0) {
    const missingPositions = emptySections.includes('OpenPositions');
    return (
      <div className="rounded-3xl bg-white p-8 text-center shadow-card">
        <p className="text-sm font-medium text-[#303333]">
          No hay posiciones abiertas en la última fecha.
        </p>
        {missingPositions && (
          <p className="mt-2 text-xs text-[#5d605f]">
            Si esperabas verlos, revisa que la sección {sectionLabel('OpenPositions')} esté marcada en tu consulta de Interactive Brokers.
          </p>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Mobile sort selector */}
      <div className="flex flex-wrap items-center justify-between gap-2 md:hidden">
        <span className="text-xs font-semibold uppercase tracking-wider text-[#5d605f]">
          Ordenar por
        </span>
        <div className="flex gap-1.5">
          {(
            [
              { key: 'weight', label: 'Peso' },
              { key: 'gain', label: 'Ganancia' },
              { key: 'return', label: 'Rentabilidad' },
            ] as const
          ).map((opt) => {
            const active = sortKey === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => handleSort(opt.key)}
                className={`inline-flex items-center gap-1 rounded-full px-3 py-1.5 text-xs font-semibold transition-colors ${
                  active
                    ? 'bg-[#0060ad] text-white'
                    : 'bg-[#f3f4f3] text-[#5d605f]'
                }`}
              >
                {opt.label}
                <SortIcon active={active} direction={direction} />
              </button>
            );
          })}
        </div>
      </div>

      {/* Desktop table */}
      <div className="hidden overflow-x-auto rounded-3xl bg-white shadow-card md:block">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="bg-[#faf9f8] text-xs font-semibold uppercase tracking-wider text-[#5d605f]">
              <th className="py-3.5 pl-6 pr-4">Posición</th>
              <th className="px-4 py-3.5 text-right">Cantidad</th>
              <th className="px-4 py-3.5 text-right">Valor</th>
              <th className="px-4 py-3.5 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('weight')}
                  className="inline-flex items-center gap-1 font-semibold uppercase tracking-wider hover:text-[#303333]"
                >
                  Peso
                  <SortIcon active={sortKey === 'weight'} direction={direction} />
                </button>
              </th>
              <th className="px-4 py-3.5 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('gain')}
                  className="inline-flex items-center gap-1 font-semibold uppercase tracking-wider hover:text-[#303333]"
                >
                  Ganancia
                  <SortIcon active={sortKey === 'gain'} direction={direction} />
                </button>
              </th>
              <th className="py-3.5 pl-4 pr-6 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('return')}
                  className="inline-flex items-center gap-1 font-semibold uppercase tracking-wider hover:text-[#303333]"
                >
                  Rentabilidad
                  <SortIcon active={sortKey === 'return'} direction={direction} />
                </button>
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#f3f4f3]">
            {sorted.map((pos) => {
              const pnl = Number.parseFloat(pos.unrealized_pnl_base);
              return (
                <tr
                  key={pos.conid}
                  className="hover:bg-[#faf9f8] transition-colors"
                >
                  <td className="py-4 pl-6 pr-4">
                    <div className="flex items-center gap-2">
                      <span className="font-bold text-[#303333]">
                        {pos.symbol}
                      </span>
                      <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-[10px] font-semibold text-[#5d605f]">
                        {pos.currency}
                      </span>
                    </div>
                    <p className="mt-0.5 max-w-xs truncate text-xs text-[#5d605f]">
                      {sentence(pos.description)}
                    </p>
                  </td>
                  <td className="px-4 py-4 text-right tabular-nums">
                    <p className="font-medium text-[#303333]">
                      <Quantity value={pos.quantity} />
                    </p>
                    <p className="text-xs text-[#5d605f]">
                      <Money value={pos.mark_price} currency={pos.currency} />
                    </p>
                  </td>
                  <td className="px-4 py-4 text-right tabular-nums">
                    <p className="font-semibold text-[#303333]">
                      <Money value={pos.value_base} currency={baseCurrency} />
                    </p>
                    <p className="text-xs text-[#5d605f]">
                      Coste <Money value={pos.cost_base} currency={baseCurrency} />
                    </p>
                  </td>
                  <td className="px-4 py-4 text-right font-semibold text-[#303333] tabular-nums">
                    {formatPercent(pos.weight, { decimals: 1 })}
                  </td>
                  <td className="px-4 py-4 text-right tabular-nums">
                    <p className={`font-semibold ${signedToneClass(pnl)}`}>
                      <Money value={pos.unrealized_pnl_base} currency={baseCurrency} signed />
                    </p>
                    <p className="text-xs text-[#5d605f]">
                      Total <Money value={pos.total_return_base} currency={baseCurrency} signed />
                    </p>
                  </td>
                  <td
                    className={`py-4 pl-4 pr-6 text-right font-bold tabular-nums ${signedToneClass(pos.unrealized_pnl_pct)}`}
                  >
                    {pos.unrealized_pnl_pct !== null
                      ? formatPercent(pos.unrealized_pnl_pct, {
                          signed: true,
                          decimals: 1,
                        })
                      : 'Faltan datos'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Mobile cards */}
      <div className="space-y-3 md:hidden">
        {sorted.map((pos) => {
          const pnl = Number.parseFloat(pos.unrealized_pnl_base);
          return (
            <div
              key={pos.conid}
              className="rounded-2xl bg-white p-4 shadow-card"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-[#303333]">
                      {pos.symbol}
                    </span>
                    <span className="rounded-full bg-[#f3f4f3] px-2 py-0.5 text-[10px] font-semibold text-[#5d605f]">
                      {pos.currency}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate text-xs text-[#5d605f]">
                    {sentence(pos.description)}
                  </p>
                </div>
                <div className="shrink-0 text-right tabular-nums">
                  <p className="font-bold text-[#303333]">
                    <Money value={pos.value_base} currency={baseCurrency} />
                  </p>
                  <p className="text-xs font-semibold text-[#0060ad]">
                    {formatPercent(pos.weight, { decimals: 1 })}
                  </p>
                </div>
              </div>

              <div className="mt-3 grid grid-cols-3 gap-2 rounded-xl bg-[#faf9f8] px-3 py-2.5 text-xs tabular-nums">
                <div>
                  <p className="text-[#5d605f]">Títulos</p>
                  <p className="mt-0.5 font-semibold text-[#303333]">
                    <Quantity value={pos.quantity} />
                  </p>
                </div>
                <div>
                  <p className="text-[#5d605f]">Ganancia</p>
                  <p className={`mt-0.5 font-semibold ${signedToneClass(pnl)}`}>
                    <Money value={pos.unrealized_pnl_base} currency={baseCurrency} signed />
                  </p>
                </div>
                <div className="text-right">
                  <p className="text-[#5d605f]">Rentabilidad</p>
                  <p
                    className={`mt-0.5 font-semibold ${signedToneClass(pos.unrealized_pnl_pct)}`}
                  >
                    {pos.unrealized_pnl_pct !== null
                      ? formatPercent(pos.unrealized_pnl_pct, {
                          signed: true,
                          decimals: 1,
                        })
                      : 'Faltan datos'}
                  </p>
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* Required currency effect disclaimer */}
      <p className="text-xs text-[#5d605f]">
        La ganancia por posición no separa el efecto del cambio de divisa.
      </p>
    </div>
  );
}
