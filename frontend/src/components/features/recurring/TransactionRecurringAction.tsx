'use client';

import { useState } from 'react';
import Link from 'next/link';
import { Link2, PlusCircle, Repeat, Unlink } from 'lucide-react';
import {
  useRecurringChargeActions,
  useRecurringList,
} from '@/hooks/useRecurringCharges';
import { useDialogDraft, useDialogOperation } from '@/components/features/ModalDialog';
import { RecurringCreateModal } from '@/components/features/recurring/RecurringCreateModal';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { buildSeedCreateValues, periodicityLabel, recurringLinkLabel } from '@/lib/recurring';
import { activeTransfer } from '@/lib/transfers';
import type { Transaction } from '@/types';

interface TransactionRecurringActionProps {
  transaction: Transaction;
  onDone: (message: string) => void;
}

/**
 * Action bar rendered inside the expanded transaction details row.
 * Hidden for active transfers, 0.00 authorizations and what the bank cancelled.
 */
export function TransactionRecurringAction({
  transaction,
  onDone,
}: TransactionRecurringActionProps) {
  const [creating, setCreating] = useState(false);
  const [linking, setLinking] = useState(false);
  const [selectedChargeId, setSelectedChargeId] = useState('');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const { amount: formatAmountText, name, problem } = useAmountText();

  const isTransfer = Boolean(activeTransfer(transaction));
  const isChanging = useIsChangingMovement();
  const isZero = Number(transaction.amount) === 0;
  const actions = useRecurringChargeActions();
  useDialogOperation(
    (actions.linkOccurrence.isPending && 'Vinculando el movimiento…') ||
      (actions.unlinkOccurrence.isPending && 'Desvinculando el movimiento…'),
  );

  useDialogDraft(linking && selectedChargeId !== '');

  // Only fetch series list when the user opens the "Link to existing" picker
  const { data: recurringData, isLoading: loadingSeries } = useRecurringList(
    { include_ended: false },
    linking,
  );

  if (isTransfer || isZero || transaction.is_cancelled) return null;

  if (transaction.recurring_charge_id) {
    const chargeId = transaction.recurring_charge_id;
    const isSuggested = transaction.recurring_status === 'suggested';
    return (
      <div
        className={`flex flex-wrap items-center gap-2 rounded-xl px-3.5 py-2.5 movil:gap-0 movil:bg-transparent movil:p-0 ${
          isSuggested ? 'bg-amber-50' : 'bg-[#e8f5ee]'
        }`}
      >
        <Link
          href={`/recurring?id=${chargeId}`}
          className={`inline-flex items-center gap-1.5 text-xs font-bold hover:underline movil:min-h-12 movil:w-full movil:gap-3 movil:py-2 movil:text-[15px] movil:[&>svg]:h-[18px] movil:[&>svg]:w-[18px] movil:[&>svg]:shrink-0 ${
            isSuggested ? 'text-amber-800' : 'text-[#1a6b3c]'
          }`}
        >
          <Repeat size={13} />
          {name(recurringLinkLabel(transaction), 'Recurrente')}
        </Link>
        <button
          type="button"
          disabled={isChanging}
          onClick={() => {
            setErrorMsg(null);
            actions.unlinkOccurrence.mutate(
              { chargeId, transactionId: transaction.id },
              {
                onSuccess: () => onDone('Movimiento desvinculado de la serie recurrente'),
                onError: (err) =>
                  setErrorMsg(
                    err instanceof Error ? err.message : 'No se pudo desvincular.',
                  ),
              },
            );
          }}
          className="ml-auto inline-flex items-center gap-1 rounded-lg bg-white px-2.5 py-1 text-xs font-semibold text-[#5d605f] hover:bg-red-50 hover:text-red-600 disabled:opacity-50 movil:min-h-12 movil:w-full movil:gap-3 movil:rounded-none movil:border-t movil:border-[#f0f1f0] movil:px-0 movil:text-[15px] movil:font-bold movil:text-[#303333] movil:[&>svg]:h-[18px] movil:[&>svg]:w-[18px] movil:[&>svg]:text-[#5d605f]"
        >
          <Unlink size={12} />
          Desvincular de esta serie
        </button>
        {errorMsg && (
          <p role="alert" className="w-full text-xs text-red-600">
            {problem(errorMsg)}
          </p>
        )}
      </div>
    );
  }

  const candidateSeries = (recurringData?.items ?? []).filter(
    (s) =>
      (s.status === 'active' || s.status === 'overdue' || s.status === 'suggested') &&
      s.direction === transaction.credit_debit_indicator,
  );

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2 movil:gap-0">
        <button
          type="button"
          onClick={() => setCreating(true)}
          disabled={isChanging}
          className="inline-flex items-center gap-1.5 rounded-lg bg-[#e8f5ee] px-3.5 py-2 text-xs font-bold text-[#1a6b3c] transition-colors hover:bg-[#d8efe2] disabled:opacity-60 movil:flex movil:min-h-12 movil:w-full movil:items-center movil:gap-3 movil:rounded-none movil:bg-transparent movil:px-0 movil:text-left movil:text-[15px] movil:font-bold movil:text-[#303333] movil:[&>svg]:h-[18px] movil:[&>svg]:w-[18px] movil:[&>svg]:text-[#5d605f]"
        >
          <PlusCircle size={13} />
          Marcar como recurrente
        </button>

        <button
          type="button"
          onClick={() => {
            setErrorMsg(null);
            setLinking((v) => !v);
          }}
          className="inline-flex items-center gap-1.5 rounded-lg bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333] transition-colors hover:bg-[#edeeed] movil:flex movil:min-h-12 movil:w-full movil:items-center movil:gap-3 movil:rounded-none movil:bg-transparent movil:px-0 movil:text-left movil:text-[15px] movil:font-bold movil:text-[#303333] movil:[&>svg]:h-[18px] movil:[&>svg]:w-[18px] movil:[&>svg]:text-[#5d605f] movil:border-t movil:border-[#f0f1f0]"
        >
          <Link2 size={13} />
          Vincular a serie existente
        </button>
      </div>

      {linking && (
        <div className="rounded-xl border border-[#e5e7eb] bg-white p-3 space-y-2 movil:mb-3">
          <p className="text-xs font-semibold text-[#303333]">
            Selecciona una serie existente
          </p>
          {loadingSeries ? (
            <p className="text-xs text-[#5d605f]">Cargando series…</p>
          ) : candidateSeries.length === 0 ? (
            <p className="text-xs text-[#5d605f]">
              No hay series activas del mismo tipo. Puedes crear una nueva arriba.
            </p>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={selectedChargeId}
                onChange={(e) => setSelectedChargeId(e.target.value)}
                disabled={isChanging}
                className="min-w-[200px] flex-1 rounded-lg border border-[#d0d1d0] bg-[#faf9f8] px-2.5 py-1.5 text-xs text-[#303333] movil:min-h-11 movil:w-full movil:flex-none"
              >
                <option value="">Elige una serie…</option>
                {candidateSeries.map((s) => (
                  <option key={s.id} value={s.id}>
                    {name(s.display_name)} ({formatAmountText(s.amount, s.currency)} ·{' '}
                    {periodicityLabel(s.periodicity)})
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={!selectedChargeId || isChanging}
                onClick={() => {
                  setErrorMsg(null);
                  actions.linkOccurrence.mutate(
                    { chargeId: selectedChargeId, transactionId: transaction.id },
                    {
                      onSuccess: () => {
                        setLinking(false);
                        setSelectedChargeId('');
                        onDone('Movimiento vinculado a la serie recurrente');
                      },
                      onError: (err) =>
                        setErrorMsg(
                          err instanceof Error ? err.message : 'No se pudo vincular.',
                        ),
                    },
                  );
                }}
                className="rounded-lg bg-[#0060ad] px-3 py-1.5 text-xs font-bold text-white hover:opacity-90 disabled:opacity-50 movil:min-h-11 movil:flex-1"
              >
                Vincular
              </button>
            </div>
          )}
          {errorMsg && (
            <p role="alert" className="text-xs text-red-600">
              {problem(errorMsg)}
            </p>
          )}
        </div>
      )}

      {creating && (
        <RecurringCreateModal
          defaultCurrency={transaction.currency}
          initialValues={buildSeedCreateValues(transaction)}
          onClose={() => setCreating(false)}
          onCreated={(msg) => onDone(msg)}
        />
      )}
    </div>
  );
}
