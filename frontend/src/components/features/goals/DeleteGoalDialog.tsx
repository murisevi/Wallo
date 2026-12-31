'use client';

import { useId } from 'react';
import { useModalDialog } from '@/hooks/useModalDialog';
import { Amount } from '@/components/features/amounts';
import type { SavingsGoal } from '@/types/goals';

interface DeleteGoalDialogProps {
  goal: SavingsGoal;
  onConfirm: () => void;
  onCancel: () => void;
  isLoading?: boolean;
  error?: string | null;
}

export function DeleteGoalDialog({
  goal,
  onConfirm,
  onCancel,
  isLoading,
  error,
}: DeleteGoalDialogProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const descId = useId();
  const hasSavings = parseFloat(goal.current_amount) > 0;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={descId}
      onClose={onCancel}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-sm overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <div className="p-6">
        <h2 id={titleId} className="text-lg font-semibold text-[#303333]">Eliminar objetivo</h2>
        <p id={descId} className="mt-2 text-sm text-[#5d605f]">
          {hasSavings ? (
            <>
              ¿Eliminar &quot;{goal.name}&quot;? Tienes{' '}
              <Amount value={goal.current_amount} currency="EUR" /> acumulados en este objetivo.
              Esta acción no se puede deshacer.
            </>
          ) : (
            `¿Eliminar "${goal.name}"? Esta acción no se puede deshacer.`
          )}
        </p>
        {error && <p role="alert" className="mt-3 text-xs font-medium text-red-600">{error}</p>}
        <div className="mt-5 flex gap-3">
          <button
            type="button"
            onClick={close}
            className="flex-1 rounded-xl border border-[#edeeed] py-2.5 text-sm font-medium text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            Cancelar
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={isLoading}
            className="flex-1 rounded-xl bg-red-600 py-2.5 text-sm font-semibold text-white hover:bg-red-700 disabled:opacity-50 transition-colors"
          >
            {isLoading ? 'Eliminando...' : 'Eliminar'}
          </button>
        </div>
      </div>
    </dialog>
  );
}
