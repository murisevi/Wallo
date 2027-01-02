'use client';

import { useState } from 'react';
import { X } from 'lucide-react';
import type { Transaction, TransferHalf } from '@/types';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useModalDialog } from '@/hooks/useModalDialog';
import { useLinkTransfer, useTransferCandidates } from '@/hooks/useTransfers';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { Amount } from '@/components/features/amounts';
import { SAVINGS_NAMES } from '@/lib/savings';
import { hasSameAmount } from '@/lib/transfers';
import { TransferHalfSummary } from './TransferHalfSummary';

/** The other half is in an account that the user has not connected. */
const NOT_IN_WALLO = 'none';

interface LinkTransferDialogProps {
  transaction: Transaction;
  onClose: () => void;
  onLinked: () => void;
}

/** Choose the other half of a transfer that Wallo has not recognised. */
export function LinkTransferDialog({ transaction, onClose, onLinked }: LinkTransferDialogProps) {
  const { problem } = useAmountText();
  const [selected, setSelected] = useState<string | null>(null);
  const candidates = useTransferCandidates(transaction.id);
  const link = useLinkTransfer();
  const isChanging = useIsChangingMovement();
  const { dialogRef, titleId } = useModalDialog();

  const halves = candidates.data ?? [];
  const groups = [
    { title: 'Con el mismo importe', halves: halves.filter((h) => hasSameAmount(transaction, h)) },
    { title: 'Con otro importe', halves: halves.filter((h) => !hasSameAmount(transaction, h)) },
  ].filter((group) => group.halves.length > 0);

  const product = transaction.transfer?.product;
  const isOutflow = Number(transaction.amount) < 0;

  function option(value: string, content: React.ReactNode) {
    return (
      <label
        key={value}
        className={`flex cursor-pointer items-start gap-3 rounded-xl px-3 py-2 ring-1 transition-colors has-focus-visible:ring-2 has-focus-visible:ring-[#0060ad]/60 ${
          selected === value ? 'bg-[#e8f0f8] ring-[#0060ad]/30' : 'ring-[#f0f1f0] hover:bg-[#f3f4f3]'
        }`}
      >
        <input
          type="radio"
          name="other-half"
          value={value}
          checked={selected === value}
          onChange={() => setSelected(value)}
          className="mt-2 accent-[#0060ad]"
        />
        <span className="min-w-0 flex-1">{content}</span>
      </label>
    );
  }

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={selected !== null}
      busy={link.isPending && 'Guardando el traspaso…'}
      className="sheet m-auto w-[calc(100vw-2rem)] max-w-md whitespace-normal rounded-2xl bg-white p-0 text-left shadow-2xl backdrop:bg-black/30 backdrop:backdrop-blur-sm"
    >
      <div className="p-5 sm:p-6">
        <div className="sheet-head mb-4 flex items-start justify-between gap-3">
          <div>
            <h2 id={titleId} className="text-base font-bold text-[#303333]">
              {isOutflow ? '¿Adónde fueron' : '¿De dónde vinieron'} estos{' '}
              <Amount value={Math.abs(Number(transaction.amount))} currency={transaction.currency} />?
            </h2>
            <p className="mt-1 text-xs text-[#5d605f]">
              Elige el movimiento de tu otra cuenta. Ninguno de los dos contará como gasto ni como
              ingreso.
            </p>
          </div>
          <CloseButton
            aria-label="Cerrar"
            className="rounded-lg p-1 text-[#5d605f] transition-colors hover:bg-[#f3f4f3] hover:text-[#303333]"
          >
            <X size={16} />
          </CloseButton>
        </div>

        <div className="sheet-body max-h-[50vh] overflow-y-auto p-0.5">
          <DialogFields className="space-y-4">
            {candidates.isPending && (
              <div className="h-24 animate-pulse rounded-xl bg-[#f3f4f3]" />
            )}
            {candidates.isError && (
              <p className="text-xs text-red-600">
                No se pudieron cargar los movimientos.{' '}
                <button
                  type="button"
                  onClick={() => candidates.refetch()}
                  className="font-semibold text-[#0060ad] hover:underline"
                >
                  Reintentar
                </button>
              </p>
            )}
            {candidates.isSuccess && groups.length === 0 && (
              <p className="text-sm text-[#5d605f]">
                No hay movimientos en tus otras cuentas alrededor de esa fecha.
              </p>
            )}
            {groups.map((group) => (
              <fieldset key={group.title} className="min-w-0">
                <legend className="mb-1.5 text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                  {group.title}
                </legend>
                <div className="space-y-1.5">
                  {group.halves.map((half: TransferHalf) =>
                    option(half.transaction_id, <TransferHalfSummary half={half} />),
                  )}
                </div>
              </fieldset>
            ))}
            {!candidates.isPending &&
              option(
                NOT_IN_WALLO,
                <span className="block py-1.5 text-sm font-semibold text-[#303333]">
                  {product ? `Es mi ahorro: ${SAVINGS_NAMES[product]}` : 'La otra cuenta no está en Wallo'}
                </span>,
              )}
          </DialogFields>
        </div>

        <div className="sheet-actions mt-5">
          <div className="flex gap-2">
            <CloseButton className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-medium text-[#303333] transition-colors hover:bg-[#edeeed]">
              Cancelar
            </CloseButton>
            <button
              type="button"
              onClick={() =>
                link.mutate(
                  {
                    transactionId: transaction.id,
                    otherId: selected === NOT_IN_WALLO ? null : selected,
                  },
                  { onSuccess: onLinked },
                )
              }
              disabled={selected === null || isChanging}
              className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white transition-all hover:opacity-90 disabled:opacity-60"
            >
              {link.isPending ? 'Guardando…' : 'Es un traspaso'}
            </button>
          </div>
          {link.isError && (
            <p role="alert" className="mt-2 text-center text-xs text-red-600">
              {problem(link.error.message)}
            </p>
          )}
        </div>
      </div>
    </ModalDialog>
  );
}
