'use client';

import { useState } from 'react';
import { ArrowLeftRight } from 'lucide-react';
import type { Transaction } from '@/types';
import { useDialogOperation } from '@/components/features/ModalDialog';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useRejectTransfer } from '@/hooks/useTransfers';
import { activeRefund } from '@/lib/refunds';
import { SAVINGS_NAMES } from '@/lib/savings';
import { activeTransfer, otherHalf, transferReason, transferRoute } from '@/lib/transfers';
import { LinkTransferDialog } from './LinkTransferDialog';
import { TransferHalfSummary } from './TransferHalfSummary';

interface TransferDetailsProps {
  transaction: Transaction;
  /** Something changed, with what to tell the user. */
  onDone: (message: string) => void;
}

/** Whether a movement is a transfer, why, and the way to change it. */
export function TransferDetails({ transaction, onDone }: TransferDetailsProps) {
  const { problem } = useAmountText();
  const [linking, setLinking] = useState(false);
  const reject = useRejectTransfer();
  const isChanging = useIsChangingMovement();
  useDialogOperation(reject.isPending && 'Guardando el cambio…');
  const transfer = activeTransfer(transaction);
  const kind = Number(transaction.amount) < 0 ? 'gasto' : 'ingreso';

  if (transfer) {
    const other = otherHalf(transaction, transfer);
    return (
      <section aria-label="Traspaso" className="rounded-xl bg-[#e8f0f8] p-4">
        <p className="text-sm font-bold text-[#303333]">Traspaso: {transferRoute(transfer)}</p>
        <p className="mt-1 text-xs text-[#5d605f]">
          Es dinero tuyo que cambia de cuenta: no cuenta como gasto ni como ingreso.{' '}
          {transferReason(transfer)}
        </p>
        <div className="mt-3 rounded-lg bg-white px-3 py-2.5">
          <p className="text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
            La otra mitad
          </p>
          {other ? (
            <TransferHalfSummary half={other} />
          ) : (
            <p className="mt-1 text-sm text-[#303333]">
              {transfer.product
                ? `En tu ahorro de Revolut: ${SAVINGS_NAMES[transfer.product]}.`
                : 'En una cuenta que no está en Wallo.'}
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={() =>
            reject.mutate(transfer.id, {
              onSuccess: () => onDone('Hecho: vuelve a contar en tus gastos e ingresos'),
            })
          }
          disabled={isChanging}
          className="mt-3 rounded-lg bg-white px-4 py-2 movil:min-h-11 movil:w-full movil:rounded-xl movil:text-sm text-xs font-bold text-[#0060ad] outline-none transition-colors hover:bg-[#f3f4f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60"
        >
          {reject.isPending ? 'Guardando…' : 'No es un traspaso'}
        </button>
        {reject.isError && (
          <p role="alert" className="mt-2 text-xs text-red-600">
            {problem(reject.error.message)}
          </p>
        )}
      </section>
    );
  }

  // The bank checks that a card works with a movement of zero.
  if (Number(transaction.amount) === 0 || transaction.is_cancelled) return null;

  // What a refund counts as is told by RefundDetails.
  const now = activeRefund(transaction) ? null : `cuenta como ${kind}`;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 movil:gap-0 movil:has-[p:not(:empty)]:pb-3">
      <button
        type="button"
        onClick={() => setLinking(true)}
        disabled={isChanging}
        className="rounded-lg bg-[#e8f0f8] px-4 py-2 text-xs font-bold text-[#0060ad] outline-none transition-colors hover:bg-[#d9e6f3] focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 disabled:opacity-60 movil:flex movil:min-h-12 movil:w-full movil:items-center movil:gap-3 movil:rounded-none movil:bg-transparent movil:px-0 movil:text-left movil:text-[15px] movil:font-bold movil:text-[#303333] movil:[&>svg]:h-[18px] movil:[&>svg]:w-[18px] movil:[&>svg]:text-[#5d605f]"
      >
        <ArrowLeftRight aria-hidden="true" className="hidden movil:block" />
        Es un traspaso
      </button>
      <p className="text-xs text-[#5d605f] movil:-mt-2 movil:pl-[1.875rem] movil:empty:hidden">
        {transaction.transfer
          ? `Indicaste que no es un traspaso${now ? `: ${now}` : ''}.`
          : now && `Ahora ${now}.`}
      </p>
      {linking && (
        <LinkTransferDialog
          transaction={transaction}
          onClose={() => setLinking(false)}
          onLinked={() => {
            setLinking(false);
            onDone('Hecho: ya no cuenta como gasto ni como ingreso');
          }}
        />
      )}
    </div>
  );
}
