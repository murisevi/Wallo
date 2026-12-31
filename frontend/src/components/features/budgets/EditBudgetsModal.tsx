'use client';

import { useEffect, useRef, useState } from 'react';
import { X, Trash2 } from 'lucide-react';
import { useUpdateBudgets, useDeleteBudget } from '@/hooks/useBudgets';
import { useModalDialog } from '@/hooks/useModalDialog';
import { AmountInput } from '@/components/features/amounts';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import type { Budget } from '@/types/budget';

interface EditBudgetsModalProps {
  budgets: Budget[];
  onClose: () => void;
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

function isFocusLost(
  dialog: HTMLDialogElement | null,
  removedButton?: HTMLButtonElement | null,
): boolean {
  const active = document.activeElement;
  if (!active || active === document.body || active === document.documentElement) return true;
  if (dialog && (active === dialog || !dialog.contains(active))) return true;
  if (removedButton && active === removedButton) return true;
  return false;
}

export function EditBudgetsModal({ budgets, onClose }: EditBudgetsModalProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const titleRef = useRef<HTMLHeadingElement>(null);
  const deleteButtonRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const pendingFocusRef = useRef<{
    deletedId: string;
    deletedButton: HTMLButtonElement | null;
    fallbackIds: string[];
  } | null>(null);
  const failedDeleteFocusIdRef = useRef<string | null>(null);
  const updateMutation = useUpdateBudgets();
  const deleteMutation = useDeleteBudget();
  const isPending = updateMutation.isPending || deleteMutation.isPending;

  const [limits, setLimits] = useState<Record<string, string>>(
    Object.fromEntries(budgets.map((b) => [b.id, parseFloat(b.amount_limit).toFixed(2)])),
  );
  const [error, setError] = useState('');

  useEffect(() => {
    const pending = pendingFocusRef.current;
    if (!pending || budgets.some((b) => b.id === pending.deletedId)) return;
    pendingFocusRef.current = null;
    if (!isFocusLost(dialogRef.current, pending.deletedButton)) return;
    for (const targetId of pending.fallbackIds) {
      const button = deleteButtonRefs.current.get(targetId);
      if (button) {
        button.focus();
        return;
      }
    }
    const title = titleRef.current;
    if (title) {
      title.tabIndex = -1;
      title.focus();
    }
  }, [budgets, dialogRef]);

  useEffect(() => {
    if (isPending || !failedDeleteFocusIdRef.current) return;
    const targetId = failedDeleteFocusIdRef.current;
    failedDeleteFocusIdRef.current = null;
    if (!isFocusLost(dialogRef.current)) return;
    deleteButtonRefs.current.get(targetId)?.focus();
  }, [isPending, error, dialogRef]);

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
    failedDeleteFocusIdRef.current = null;
    const index = budgets.findIndex((b) => b.id === id);
    const fallbackIds =
      index === -1
        ? []
        : [
            ...budgets.slice(index + 1).map((b) => b.id),
            ...budgets.slice(0, index).reverse().map((b) => b.id),
          ];
    pendingFocusRef.current = {
      deletedId: id,
      deletedButton: deleteButtonRefs.current.get(id) ?? null,
      fallbackIds,
    };
    try {
      await deleteMutation.mutateAsync(id);
    } catch (err: unknown) {
      pendingFocusRef.current = null;
      failedDeleteFocusIdRef.current = id;
      setError(budgetErrorMessage(err, 'No se pudo eliminar el presupuesto.'));
    }
  }

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={onClose}
      className="mx-auto mt-auto mb-4 sm:my-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void handleSave();
        }}
        className="p-4 sm:p-6"
      >
        <div className="mb-5 flex items-center justify-between">
          <h2
            id={titleId}
            ref={titleRef}
            className="text-lg font-extrabold text-[#303333] outline-none"
          >
            Editar Presupuestos
          </h2>
          <button
            type="button"
            aria-label="Cerrar"
            onClick={close}
            className="flex h-8 w-8 items-center justify-center rounded-lg text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <div className="max-h-[60vh] space-y-3 overflow-y-auto pr-1">
          {budgets.length === 0 && (
            <p className="py-4 text-center text-sm text-[#5d605f]">
              No hay presupuestos para editar.
            </p>
          )}
          {budgets.map((b) => {
            const categoryName = b.category_display_name ?? b.category_name;
            return (
              <div
                key={b.id}
                className="flex items-center gap-3 rounded-xl border border-[#f3f4f3] p-3"
              >
                <CategoryIcon category={{ icon: b.category_icon, color: b.category_color }} />
                <span className="min-w-0 flex-1 truncate text-sm font-semibold text-[#303333]">
                  {categoryName}
                </span>
                <AmountInput
                  aria-label={`Límite de ${categoryName}`}
                  type="number"
                  min="0.01"
                  step="0.01"
                  align="right"
                  wrapperClassName="w-24 text-sm"
                  value={limits[b.id] ?? ''}
                  onChange={(e) => setLimits((prev) => ({ ...prev, [b.id]: e.target.value }))}
                  className="w-full rounded-lg border border-[#e8e9e8] bg-[#f3f4f3] px-3 py-1.5 text-right text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                />
                <span className="text-xs text-[#5d605f]" aria-hidden="true">€</span>
                <button
                  ref={(el) => {
                    if (el) deleteButtonRefs.current.set(b.id, el);
                    else deleteButtonRefs.current.delete(b.id);
                  }}
                  type="button"
                  onClick={() => handleDelete(b.id)}
                  disabled={isPending}
                  aria-label={`Eliminar presupuesto de ${categoryName}`}
                  className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-red-600 hover:bg-red-50 hover:text-red-700 disabled:opacity-40 transition-colors"
                  title="Eliminar presupuesto"
                >
                  <Trash2 size={14} aria-hidden="true" />
                </button>
              </div>
            );
          })}
        </div>

        {error && <p role="alert" className="mt-3 text-xs font-medium text-red-600">{error}</p>}

        <div className="mt-5 flex gap-3">
          <button
            type="button"
            onClick={close}
            className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-semibold text-[#303333] hover:bg-[#edeeed] transition-colors"
          >
            Cancelar
          </button>
          <button
            type="submit"
            disabled={isPending || budgets.length === 0}
            className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white hover:opacity-90 disabled:opacity-50 transition-all"
          >
            {updateMutation.isPending ? 'Guardando…' : 'Guardar Cambios'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
