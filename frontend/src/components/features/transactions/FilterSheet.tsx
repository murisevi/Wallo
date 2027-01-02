'use client';

import { useId, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { CategoryOptions } from '@/components/features/categories/CategoryOptions';
import { PhoneSheet } from '@/components/features/mobile/PhoneSheet';
import { useHasChanged } from '@/hooks/useHasChanged';
import { NO_CATEGORY_LABEL, UNCATEGORIZED } from '@/lib/categories';
import { quickRanges } from '@/lib/transaction-filters';
import type { FilterDraft } from '@/lib/transactions-view';
import { TRANSFERS_FILTER } from '@/lib/transfers';
import type { Category } from '@/types/categories';

const FIELD =
  'block h-12 w-full appearance-none rounded-2xl bg-white px-3.5 text-base text-[#303333] shadow-card outline-none focus:ring-2 focus:ring-[#0060ad]/40';
const LABEL = 'mb-1.5 block text-[13px] font-semibold text-[#5d605f]';

type SheetDraft = Omit<FilterDraft, 'search'>;

interface FilterSheetProps {
  applied: SheetDraft;
  categories: Category[];
  onApply: (draft: SheetDraft) => void;
  onClear: () => void;
  onClose: () => void;
}

/** The filters of a phone that are not always in sight. */
export function FilterSheet({ applied, categories, onApply, onClear, onClose }: FilterSheetProps) {
  const formId = useId();
  const [draft, setDraft] = useState(applied);
  const set = (changes: Partial<SheetDraft>) => setDraft({ ...draft, ...changes });

  const hasChanges = useHasChanged(
    draft.categoryId,
    draft.countsAs ?? '',
    draft.dateFrom,
    draft.dateTo,
  );

  return (
    <PhoneSheet
      title="Filtros"
      hasChanges={hasChanges}
      onClose={onClose}
      actions={
        <div className="flex gap-2.5">
          <button
            type="button"
            onClick={onClear}
            className="rounded-2xl bg-[#f3f4f3] px-7 text-[15px] font-bold text-[#303333] active:bg-[#edeeed]"
          >
            Limpiar
          </button>
          <button
            type="submit"
            form={formId}
            className="min-h-12! flex-1 rounded-2xl bg-gradient-to-r from-[#0060ad] to-[#1f7bd1] text-[15px] font-bold text-white active:opacity-90"
          >
            Ver movimientos
          </button>
        </div>
      }
    >
      <form
        id={formId}
        onSubmit={(event) => {
          event.preventDefault();
          onApply(draft);
        }}
        className="space-y-4"
      >
        <label className="relative block">
          <span className={LABEL}>Categoría</span>
          <select
            value={draft.categoryId}
            onChange={(event) => {
              const categoryId = event.target.value;
              set({
                categoryId,
                ...(categoryId === TRANSFERS_FILTER ||
                (categoryId && draft.countsAs === 'unassigned_refund')
                  ? { countsAs: '' }
                  : {}),
              });
            }}
            className={`${FIELD} pr-10`}
          >
            <option value="">Todas</option>
            <option value={UNCATEGORIZED}>{NO_CATEGORY_LABEL}</option>
            <option value={TRANSFERS_FILTER}>Traspasos</option>
            <CategoryOptions categories={categories} />
          </select>
          <ChevronDown
            size={18}
            aria-hidden="true"
            className="pointer-events-none absolute right-3.5 bottom-[0.9375rem] text-[#5d605f]"
          />
        </label>
        <label className="relative block">
          <span className={LABEL}>Cuenta como</span>
          <select
            value={draft.countsAs ?? ''}
            onChange={(event) => {
              const countsAs = event.target.value;
              set({
                countsAs,
                ...(countsAs === 'unassigned_refund' ? { categoryId: '' } : {}),
              });
            }}
            className={`${FIELD} pr-10`}
          >
            <option value="">Todos</option>
            <option value="expense">Solo gastos y devoluciones</option>
            <option value="income">Solo ingresos</option>
            <option value="unassigned_refund">Devoluciones sin asignar</option>
          </select>
          <ChevronDown
            size={18}
            aria-hidden="true"
            className="pointer-events-none absolute right-3.5 bottom-[0.9375rem] text-[#5d605f]"
          />
        </label>
        <div className="grid grid-cols-2 gap-2.5">
          <label className="block min-w-0">
            <span className={LABEL}>Desde</span>
            <input
              type="date"
              value={draft.dateFrom}
              onChange={(event) => set({ dateFrom: event.target.value })}
              className={FIELD}
            />
          </label>
          <label className="block min-w-0">
            <span className={LABEL}>Hasta</span>
            <input
              type="date"
              value={draft.dateTo}
              onChange={(event) => set({ dateTo: event.target.value })}
              className={FIELD}
            />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          {quickRanges().map(({ label, dateFrom, dateTo }) => {
            const isChosen = draft.dateFrom === dateFrom && draft.dateTo === dateTo;
            return (
              <button
                key={label}
                type="button"
                aria-pressed={isChosen}
                onClick={() => set({ dateFrom, dateTo })}
                className={`min-h-11 rounded-xl px-3.5 text-sm font-bold ${
                  isChosen ? 'bg-[#0060ad] text-white' : 'bg-[#f3f4f3] text-[#303333]'
                }`}
              >
                {label}
              </button>
            );
          })}
        </div>
      </form>
    </PhoneSheet>
  );
}
