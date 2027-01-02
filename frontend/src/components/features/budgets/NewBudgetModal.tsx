'use client';

import { useState } from 'react';
import { X } from 'lucide-react';
import { useBudgetCategories, useCreateBudget } from '@/hooks/useBudgets';
import { useHasChanged } from '@/hooks/useHasChanged';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useModalDialog } from '@/hooks/useModalDialog';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { AmountInput } from '@/components/features/amounts';
import { CategoryPicker } from '@/components/features/categories/CategoryPicker';
import { budgetableCategories } from '@/lib/categories';

interface NewBudgetModalProps {
  month: number;
  year: number;
  usedCategoryIds: Set<string>;
  onClose: () => void;
}

export function NewBudgetModal({ month, year, usedCategoryIds, onClose }: NewBudgetModalProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const { data: categories = [] } = useBudgetCategories();
  const createMutation = useCreateBudget();

  const [categoryId, setCategoryId] = useState<string | null>();
  // On a phone, first the category and then its limit: together they do not fit.
  const isPhone = useIsPhone();
  const [isListOpen, setIsListOpen] = useState(true);
  const isChoosing = isPhone && isListOpen;
  const [limit, setLimit] = useState('');
  const { problem } = useAmountText();
  const [error, setError] = useState('');
  const hasChanges = useHasChanged(categoryId, limit);

  const budgetable = budgetableCategories(categories);
  const availableCategories = budgetable.filter((c) => !usedCategoryIds.has(c.id));

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError('');
    const parsedLimit = parseFloat(limit.replace(',', '.'));
    if (!categoryId) { setError('Selecciona una categoría.'); return; }
    if (isNaN(parsedLimit) || parsedLimit <= 0) { setError('Introduce un límite válido mayor que 0.'); return; }

    try {
      await createMutation.mutateAsync({
        category_id: categoryId,
        amount_limit: parsedLimit,
        month,
        year,
      });
      close();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Error al crear el presupuesto.');
    }
  }

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasChanges}
      busy={createMutation.isPending && 'Creando el presupuesto…'}
      className="sheet m-auto max-h-[calc(100dvh-1.5rem)] w-[calc(100vw-1.5rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <div className="p-4 sm:p-6">
        <div className="sheet-head mb-5 flex items-center justify-between">
          <h2 id={titleId} className="text-lg font-extrabold text-[#303333]">
            Nuevo Presupuesto
          </h2>
          <CloseButton
            aria-label="Cerrar"
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            <X size={16} aria-hidden="true" />
          </CloseButton>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="sheet-body">
            <DialogFields className="space-y-4">
              <div>
                <p className="mb-1.5 text-xs font-bold uppercase tracking-widest text-[#5d605f]">
                  Categoría
                </p>
                {availableCategories.length === 0 ? (
                  <p className="rounded-xl bg-[#f3f4f3] px-4 py-3 text-sm text-[#5d605f]">
                    Ya tienes presupuesto en todas las categorías para este mes.
                  </p>
                ) : (
                  <CategoryPicker
                    categories={availableCategories}
                    value={categoryId}
                    onChange={setCategoryId}
                    isOpen={isListOpen}
                    onOpenChange={setIsListOpen}
                    used={budgetable.filter((c) => usedCategoryIds.has(c.id))}
                  />
                )}
              </div>

              <div className={isChoosing ? 'hidden' : undefined}>
                <label
                  htmlFor="new-budget-limit"
                  className="mb-1.5 block text-xs font-bold uppercase tracking-widest text-[#5d605f]"
                >
                  Límite mensual (€)
                </label>
                <AmountInput
                  id="new-budget-limit"
                  type="number"
                  inputMode="decimal"
                  min="0.01"
                  step="0.01"
                  placeholder="0,00"
                  wrapperClassName="w-full text-sm"
                  value={limit}
                  onChange={(e) => setLimit(e.target.value)}
                  className="w-full rounded-xl border border-[#e8e9e8] bg-[#f3f4f3] px-4 py-2.5 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 transition-all"
                />
              </div>

            </DialogFields>
          </div>

          {error && <p role="alert" className="text-xs font-medium text-red-600">{problem(error)}</p>}

          <div className="sheet-actions flex gap-3 pt-1">
            <CloseButton className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-semibold text-[#303333] hover:bg-[#edeeed] transition-colors">
              Cancelar
            </CloseButton>
            <button
              type="submit"
              disabled={createMutation.isPending || availableCategories.length === 0 || isChoosing}
              className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white hover:opacity-90 disabled:opacity-50 transition-all"
            >
              {createMutation.isPending ? 'Creando…' : 'Crear Presupuesto'}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  );
}
