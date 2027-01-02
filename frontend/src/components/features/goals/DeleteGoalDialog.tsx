'use client';

import { useId } from 'react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useModalDialog } from '@/hooks/useModalDialog';
import { CloseButton, ModalDialog } from '@/components/features/ModalDialog';
import { Amount } from '@/components/features/amounts';
import type { SavingsGoal } from '@/types/goals';

interface DeleteGoalDialogProps {
  goal: SavingsGoal;
  onConfirm: () => void;
  onCancel: () => void;
  isLoading?: boolean;
  /** Why it could not be deleted. */
  error?: string;
}

export function DeleteGoalDialog({
  goal,
  onConfirm,
  onCancel,
  isLoading,
  error,
}: DeleteGoalDialogProps) {
  const { dialogRef, titleId } = useModalDialog();
  const { name, problem } = useAmountText();
  const descId = useId();
  const hasSavings = parseFloat(goal.current_amount) > 0;

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onCancel}
      busy={isLoading && 'Eliminando el objetivo…'}
      aria-describedby={descId}
      className="sheet m-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-sm overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <div className="p-6">
        <h2 id={titleId} className="sheet-head text-lg font-semibold text-[#303333]">Eliminar objetivo</h2>
        <div className="sheet-body">
          <p id={descId} className="mt-2 text-sm text-[#5d605f]">
            {hasSavings ? (
              <>
                ¿Eliminar &quot;{name(goal.name)}&quot;? Tienes{' '}
                <Amount value={goal.current_amount} currency="EUR" /> acumulados en este objetivo.
                Esta acción no se puede deshacer.
              </>
            ) : (
              `¿Eliminar "${name(goal.name)}"? Esta acción no se puede deshacer.`
            )}
          </p>
          {error && (
            <p role="alert" className="mt-3 text-xs font-medium text-red-600">
              {problem(error)}
            </p>
          )}
        </div>
        <div className="sheet-actions mt-5 flex gap-3">
          <CloseButton className="flex-1 rounded-xl border border-[#edeeed] py-2.5 text-sm font-medium text-[#5d605f] hover:bg-[#f3f4f3] transition-colors">
            Cancelar
          </CloseButton>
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
    </ModalDialog>
  );
}
