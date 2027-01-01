'use client';

import type { Transaction } from '@/types';
import { useDialogOperation } from '@/components/features/ModalDialog';
import { Amount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useSetRefundRejected } from '@/hooks/useRefunds';
import { formatDate, parseLocalDate } from '@/lib/format';
import { activeRefund, refundLabel, refundReason } from '@/lib/refunds';

interface RefundDetailsProps {
  transaction: Transaction;
  /** Something changed, with what to tell the user. */
  onDone: (message: string) => void;
}

/** Whether a movement is a refund, of what, and the way to change it. */
export function RefundDetails({ transaction, onDone }: RefundDetailsProps) {
  const setRejected = useSetRefundRejected();
  const { sentence, problem } = useAmountText();
  const isChanging = useIsChangingMovement();
  useDialogOperation(setRejected.isPending && 'Guardando el cambio…');
  const isIncome = Number(transaction.amount) > 0;

  if (transaction.is_cancelled) {
    return (
      <section aria-label="Cancelado" className="rounded-xl bg-[#f3f4f3] p-4">
        <p className="text-sm font-bold text-[#303333]">Cancelado</p>
        <p className="mt-1 text-xs text-[#5d605f]">
          El banco no lo completó: no cuenta como gasto ni como ingreso.
        </p>
      </section>
    );
  }

  const error = setRejected.isError && (
    <p role="alert" className="mt-2 text-xs text-red-600">
      {problem(setRejected.error.message)}
    </p>
  );

  if (transaction.refund?.kind === 'rejected') {
    return (
      <div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <button
            type="button"
            onClick={() =>
              setRejected.mutate(
                { transactionId: transaction.refund?.refund_id ?? transaction.id, rejected: false },
                { onSuccess: () => onDone('Hecho: Wallo vuelve a buscar su cobro') },
              )
            }
            disabled={isChanging}
            className="rounded-lg bg-[#e8f0f8] px-4 py-2 movil:min-h-11 movil:text-sm text-xs font-bold text-[#0060ad] outline-none transition-colors hover:bg-[#d9e6f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60"
          >
            {setRejected.isPending ? 'Guardando…' : 'Deshacer'}
          </button>
          <p className="text-xs text-[#5d605f]">
            {transaction.refund.is_bonus
              ? 'Indicaste que no es una bonificación.'
              : 'Indicaste que no es una devolución.'}
          </p>
        </div>
        {error}
      </div>
    );
  }

  const refund = activeRefund(transaction);
  if (!refund) return null;
  const { other } = refund;
  const isReturned = refund.kind === 'returned';
  return (
    <section
      aria-label={refund.is_bonus ? 'Bonificación' : 'Devolución'}
      className="rounded-xl bg-[#e8f0f8] p-4"
    >
      <p className="text-sm font-bold text-[#303333]">{sentence(refundLabel(refund))}</p>
      <p className="mt-1 text-xs text-[#5d605f]">{sentence(refundReason(refund, isIncome))}</p>
      {other && (
        <div className="mt-3 rounded-lg bg-white px-3 py-2.5">
          <p className="text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
            {isIncome ? 'El cobro' : 'La devolución'}
          </p>
          <p className="mt-1 flex items-start justify-between gap-3 text-sm">
            <span className="font-semibold text-[#303333]">
              {formatDate(parseLocalDate(other.date), {
                day: 'numeric',
                month: 'short',
                year: 'numeric',
              })}
            </span>
            <span
              className={`shrink-0 font-bold tabular-nums ${
                isIncome ? 'text-red-500 movil:text-[#303333]' : 'text-[#1a6b3c]'
              }`}
            >
              {isIncome ? '- ' : '+ '}
              <Amount value={Math.abs(Number(other.amount))} currency={other.currency} />
            </span>
          </p>
        </div>
      )}
      {refund.can_reject && (
        <button
          type="button"
          onClick={() =>
            setRejected.mutate(
              { transactionId: refund.refund_id, rejected: true },
              {
                onSuccess: () =>
                  onDone(
                    isReturned
                      ? 'Hecho: vuelven a contar como gasto y como ingreso'
                      : 'Hecho: ahora cuenta como ingreso',
                  ),
              },
            )
          }
          disabled={isChanging}
          className="mt-3 rounded-lg bg-white px-4 py-2 movil:min-h-11 movil:w-full movil:rounded-xl movil:text-sm text-xs font-bold text-[#0060ad] outline-none transition-colors hover:bg-[#f3f4f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60"
        >
          {setRejected.isPending
            ? 'Guardando…'
            : refund.is_bonus
              ? 'No es una bonificación'
              : 'No es una devolución'}
        </button>
      )}
      {error}
    </section>
  );
}
