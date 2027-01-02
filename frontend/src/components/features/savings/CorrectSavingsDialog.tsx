'use client';

import { useEffect, useRef, useState } from 'react';
import type { SavingsSummary } from '@/types';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { AmountInput } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useModalDialog } from '@/hooks/useModalDialog';
import { useCorrectSavings } from '@/hooks/useTransfers';
import { areAmountsHidden } from '@/lib/hidden-amounts';
import { parseBalance, SAVINGS_NAMES } from '@/lib/savings';

interface CorrectSavingsDialogProps {
  savings: SavingsSummary;
  onClose: () => void;
}

/** Type the balance that Revolut shows, to include the interests. */
export function CorrectSavingsDialog({ savings, onClose }: CorrectSavingsDialogProps) {
  const { hidden, problem } = useAmountText();
  const saved = savings.balance.replace('.', ',');
  const [typed, setTyped] = useState(saved);
  const correct = useCorrectSavings(savings);
  const { dialogRef, titleId, close } = useModalDialog();
  const inputRef = useRef<HTMLInputElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const balance = parseBalance(typed);

  // When amounts are hidden, focus Cancel so the balance stays covered until touched.
  useEffect(() => {
    if (areAmountsHidden()) cancelRef.current?.focus();
    else inputRef.current?.focus();
  }, []);

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={typed !== saved}
      busy={correct.isPending && 'Guardando el saldo…'}
      className="sheet m-auto w-[calc(100vw-2rem)] max-w-sm rounded-2xl bg-white p-0 text-left shadow-2xl backdrop:bg-black/30 backdrop:backdrop-blur-sm"
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (balance !== null) correct.mutate(balance, { onSuccess: close });
        }}
        className="p-5 sm:p-6"
      >
        <h2 id={titleId} className="sheet-head text-base font-bold text-[#303333]">
          Corregir saldo
        </h2>
        <div className="sheet-body">
          <p className="mt-1 text-xs text-[#5d605f]">
            Escribe el saldo que ves hoy en Revolut. Wallo le sumará lo que muevas a partir de ahora,
            y no lo contará como ingreso. Con 0, la tarjeta no se muestra hasta que vuelvas a mover
            dinero.
          </p>

          <label
            htmlFor="savings-balance"
            className="mt-4 block text-[10px] font-bold uppercase tracking-widest text-[#5d605f]"
          >
            {SAVINGS_NAMES[savings.product]} ({savings.currency})
          </label>
          <DialogFields>
            <AmountInput
              ref={inputRef}
              id="savings-balance"
              inputMode="decimal"
              autoComplete="off"
              autoFocus={!hidden}
              wrapperClassName="mt-1.5 w-full text-lg"
              value={typed}
              onChange={(event) => {
                if (correct.isError) correct.reset();
                setTyped(event.target.value);
              }}
              onFocus={(event) => event.target.select()}
              aria-invalid={balance === null}
              aria-describedby="savings-balance-error"
              className="w-full rounded-xl bg-[#f3f4f3] px-4 py-2.5 text-lg font-bold tabular-nums text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/40"
            />
          </DialogFields>
          <p id="savings-balance-error" role="alert" className="mt-1.5 text-xs text-red-600">
            {correct.isError
              ? problem(correct.error.message)
              : balance === null && typed.trim() !== ''
                ? 'Escribe un importe, por ejemplo 2.010,50.'
                : null}
          </p>
        </div>

        <div className="sheet-actions mt-4 flex gap-2">
          <CloseButton
            ref={cancelRef}
            autoFocus={hidden}
            className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-medium text-[#303333] transition-colors hover:bg-[#edeeed]"
          >
            Cancelar
          </CloseButton>
          <button
            type="submit"
            disabled={balance === null || correct.isPending}
            className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white transition-all hover:opacity-90 disabled:opacity-60"
          >
            {correct.isPending ? 'Guardando…' : 'Guardar'}
          </button>
        </div>
      </form>
    </ModalDialog>
  );
}
