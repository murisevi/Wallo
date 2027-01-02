'use client';

import { useEffect, useId, useRef, useState, type SyntheticEvent } from 'react';
import { X, Trash2 } from 'lucide-react';
import { useUpdateBudgets, useDeleteBudget } from '@/hooks/useBudgets';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useModalDialog } from '@/hooks/useModalDialog';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { AmountInput } from '@/components/features/amounts';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import type { Budget } from '@/types/budget';

interface EditBudgetsModalProps {
  budgets: Budget[];
  onClose: () => void;
}

const savedLimit = (budget: Budget) => parseFloat(budget.amount_limit).toFixed(2);

/** What is written takes the place of what there was. WebKit moves the cursor after the click. */
function selectAll({ currentTarget: field }: SyntheticEvent<HTMLInputElement>) {
  field.select();
  setTimeout(() => field.select());
}

const ENGLISH_ERROR_MESSAGES = new Set([
  'Bad Request',
  'Unauthorized',
  'Forbidden',
  'Not Found',
  'Conflict',
  'Unprocessable Entity',
  'Unprocessable Content',
  'Too Many Requests',
  'Internal Server Error',
  'Bad Gateway',
  'Service Unavailable',
  'Gateway Timeout',
  'Budget not found',
]);

function budgetErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof Error) {
    const message = err.message.replace(/^Value error,\s*/i, '').trim();
    if (message && !ENGLISH_ERROR_MESSAGES.has(message)) return message;
  }
  return fallback;
}

// Where focus goes after a delete: never to a button that Enter would trigger.
// The tabindex is added only now, so that the dialog still opens on Close.
function focusTitle(title: HTMLHeadingElement | null) {
  if (!title) return;
  title.tabIndex = -1;
  title.focus({ preventScroll: true });
}

export function EditBudgetsModal({ budgets, onClose }: EditBudgetsModalProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const updateMutation = useUpdateBudgets();
  const deleteMutation = useDeleteBudget();
  const isPending = updateMutation.isPending || deleteMutation.isPending;

  const [limits, setLimits] = useState<Record<string, string>>(
    Object.fromEntries(budgets.map((b) => [b.id, savedLimit(b)])),
  );
  const { sentence, problem } = useAmountText();
  const [error, setError] = useState('');
  const isPhone = useIsPhone();
  const formId = useId();
  /** On a phone, the one that the user is asked about: a finger may miss. */
  const [removingId, setRemovingId] = useState<string | null>(null);

  // The removed row may have had the focus, e.g. in its limit field.
  useEffect(() => {
    if (!dialogRef.current?.contains(document.activeElement)) focusTitle(titleRef.current);
  }, [budgets, dialogRef]);

  async function handleSave() {
    setError('');
    const updates = budgets
      .map((b) => {
        const parsed = parseFloat((limits[b.id] ?? '').replace(',', '.'));
        return { id: b.id, value: parsed, saved: parseFloat(b.amount_limit) };
      })
      .filter((u) => u.value > 0 && u.value !== u.saved)
      .map((u) => ({ id: u.id, data: { amount_limit: u.value } }));

    try {
      if (updates.length > 0) await updateMutation.mutateAsync(updates);
      close();
    } catch (err: unknown) {
      setError(budgetErrorMessage(err, 'Error al guardar cambios.'));
    }
  }

  async function handleDelete(id: string) {
    setError('');
    // Before the request: a repeated or held Enter must not reach another button.
    focusTitle(titleRef.current);
    try {
      await deleteMutation.mutateAsync(id);
    } catch (err: unknown) {
      setError(budgetErrorMessage(err, 'No se pudo eliminar el presupuesto.'));
    }
  }

  const hasChanges = budgets.some(
    (b) => (limits[b.id] ?? savedLimit(b)) !== savedLimit(b),
  );
  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasChanges}
      busy={
        (updateMutation.isPending && 'Guardando los cambios…') ||
        (deleteMutation.isPending && 'Eliminando el presupuesto…')
      }
      className="sheet mx-auto mt-auto mb-4 sm:my-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void handleSave();
        }}
        className="p-4 sm:p-6"
      >
        <div className="sheet-head mb-5 flex items-center justify-between">
          <h2
            id={titleId}
            ref={titleRef}
            className="text-lg font-extrabold text-[#303333] outline-none"
          >
            Editar Presupuestos
          </h2>
          <CloseButton
            aria-label="Cerrar"
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            <X size={16} aria-hidden="true" />
          </CloseButton>
        </div>

        <div className="sheet-body max-h-[60vh] overflow-y-auto pr-1">
          <DialogFields className="space-y-3">
            {budgets.length === 0 && (
              <p className="py-4 text-center text-sm text-[#5d605f]">
                No hay presupuestos para editar.
              </p>
            )}
            {budgets.map((b) => {
              const categoryName = sentence(b.category_display_name ?? b.category_name);
              if (isPhone && removingId === b.id) {
                return (
                  <div
                    key={b.id}
                    role="group"
                    aria-label={`Quitar ${categoryName}`}
                    className="flex min-h-[4.375rem] flex-wrap items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3"
                  >
                    <p className="min-w-24 flex-1 text-sm font-semibold break-words text-[#303333]">
                      ¿Quitar el límite de {categoryName}?
                    </p>
                    <button
                      type="button"
                      autoFocus
                      onClick={() => setRemovingId(null)}
                      className="min-h-11 rounded-xl bg-white px-4 text-sm font-semibold text-[#303333]"
                    >
                      No
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDelete(b.id)}
                      disabled={isPending}
                      className="min-h-11 rounded-xl bg-red-600 px-4 text-sm font-semibold text-white disabled:opacity-40"
                    >
                      Quitar
                    </button>
                  </div>
                );
              }
              const fieldId = `${formId}-${b.id}`;
              const name = (
                <>
                  <span className="shrink-0 max-[22.5rem]:hidden">
                    <CategoryIcon category={{ icon: b.category_icon, color: b.category_color }} />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold text-[#303333] movil:line-clamp-2 movil:break-words movil:whitespace-normal">
                    {categoryName}
                  </span>
                </>
              );
              return (
                <div
                  key={b.id}
                  className="flex items-center gap-3 rounded-xl border border-[#f3f4f3] p-3 movil:gap-2"
                >
                  {/* On a phone, touching the category is writing its limit. */}
                  {isPhone ? (
                    <label htmlFor={fieldId} className="flex min-h-11 min-w-0 flex-1 items-center gap-3">
                      {name}
                    </label>
                  ) : (
                    name
                  )}
                  <AmountInput
                    id={fieldId}
                    aria-label={`Límite de ${categoryName}`}
                    type="number"
                    inputMode="decimal"
                    required={isPhone}
                    onFocus={isPhone ? selectAll : undefined}
                    onClick={isPhone ? selectAll : undefined}
                    min="0.01"
                    step="0.01"
                    align="right"
                    wrapperClassName="w-24 text-sm"
                    value={limits[b.id] ?? ''}
                    onChange={(e) => setLimits((prev) => ({ ...prev, [b.id]: e.target.value }))}
                    className="w-full rounded-lg border border-[#e8e9e8] bg-[#f3f4f3] px-3 py-1.5 text-right text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 movil:min-h-11"
                  />
                  <span className="text-xs text-[#5d605f]" aria-hidden="true">€</span>
                  <button
                    type="button"
                    onClick={() => (isPhone ? setRemovingId(b.id) : handleDelete(b.id))}
                    disabled={isPending}
                    aria-label={`Eliminar presupuesto de ${categoryName}`}
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-red-600 hover:bg-red-50 hover:text-red-700 disabled:opacity-40 transition-colors movil:-mr-2 movil:h-11 movil:w-11"
                    title="Eliminar presupuesto"
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </div>
              );
            })}
          </DialogFields>
        </div>

        {error && <p role="alert" className="mt-3 text-xs font-medium text-red-600">{problem(error)}</p>}

        <div className="sheet-actions mt-5 flex gap-3">
          <CloseButton className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-semibold text-[#303333] hover:bg-[#edeeed] transition-colors">
            Cancelar
          </CloseButton>
          <button
            type="submit"
            disabled={isPending || budgets.length === 0}
            className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white hover:opacity-90 disabled:opacity-50 transition-all"
          >
            {updateMutation.isPending ? 'Guardando…' : 'Guardar Cambios'}
          </button>
        </div>
      </form>
    </ModalDialog>
  );
}
