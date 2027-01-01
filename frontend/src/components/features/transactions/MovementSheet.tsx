'use client';

import type { ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';
import { CategoryIcon } from '@/components/features/categories/CategoryIcon';
import { PhoneSheet } from '@/components/features/mobile/PhoneSheet';
import { useDialogOperation } from '@/components/features/ModalDialog';
import { MovementAmount } from '@/components/features/MovementAmount';
import { TransactionRecurringAction } from '@/components/features/recurring/TransactionRecurringAction';
import { RefundDetails } from '@/components/features/refunds/RefundDetails';
import { TransferDetails } from '@/components/features/transfers/TransferDetails';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useSetTransactionCategory } from '@/hooks/useTransactions';
import { categoryLabel, NO_CATEGORY_LABEL } from '@/lib/categories';
import { followsByDefault, onlyThisReason } from '@/lib/category-scope';
import { accountLabel } from '@/lib/format';
import { fullDayLabel, movementTitle } from '@/lib/movements';
import { activeRefund, usesCategory } from '@/lib/refunds';
import { activeTransfer } from '@/lib/transfers';
import type { Transaction } from '@/types';
import type { Category } from '@/types/categories';
import { BankDetails } from './BankDetails';
import { targetOf } from './category-target';
import { amountTone, MovementIcon } from './MovementList';

const CARD = 'rounded-2xl bg-white shadow-card';

interface MovementSheetProps {
  transaction: Transaction;
  bankName: string | undefined;
  /** To choose another category. */
  onEdit: () => void;
  onCategorySaved: (changed: number) => void;
  /** Something else changed, with what to tell the user. */
  onDone: (message: string) => void;
  onClose: () => void;
  notice: ReactNode;
}

/** Everything about a movement on a phone, and what can be done with it. */
export function MovementSheet({
  transaction: txn,
  bankName,
  onEdit,
  onCategorySaved,
  onDone,
  onClose,
  notice,
}: MovementSheetProps) {
  const { sentence } = useAmountText();
  const isChanging = useIsChangingMovement();
  const transfer = activeTransfer(txn);
  const refund = activeRefund(txn);
  const canEdit = !transfer && usesCategory(txn);
  const category = refund ? refund.category : txn.category;
  const suggested = category ? null : txn.suggested_category;
  const canLink = !transfer && !txn.is_cancelled && Number(txn.amount) !== 0;
  const account = accountLabel({ iban: txn.account_iban, currency: txn.currency });
  const details = [
    fullDayLabel(txn.date),
    [bankName, account].filter(Boolean).join(' '),
    txn.status === 'PDNG' && !txn.is_cancelled && 'Pendiente',
  ].filter(Boolean);

  return (
    <PhoneSheet title="Movimiento" onClose={onClose} notice={notice}>
      <div className="space-y-3.5">
        <div className="flex flex-col items-center pb-1 text-center">
          <MovementIcon transaction={txn} className="h-14 w-14" size={24} />
          <p className="mt-2.5 max-w-full text-base font-bold break-words text-[#303333]">
            {sentence(movementTitle(txn))}
          </p>
          <p
            className={`text-[clamp(1.5rem,8vw,2.125rem)] leading-tight font-extrabold tracking-tight tabular-nums ${amountTone(txn)}`}
          >
            <MovementAmount transaction={txn} />
          </p>
          <p className="mt-1 text-[13px] text-[#5d605f]">{details.join(' · ')}</p>
        </div>

        <RefundDetails transaction={txn} onDone={onDone} />

        {canEdit && (
          <div className={CARD}>
            <button
              type="button"
              onClick={onEdit}
              disabled={isChanging}
              aria-label={category ? 'Cambiar categoría' : 'Elegir categoría'}
              className="flex min-h-[3.875rem] w-full items-center gap-3 rounded-2xl px-3.5 py-2 text-left active:bg-[#f3f4f3] disabled:opacity-60"
            >
              <CategoryIcon category={category} className="h-10 w-10" size={18} />
              <span className="min-w-0 flex-1">
                <span className="block text-[12.5px] text-[#5d605f]">Categoría</span>
                <span className="block text-[15px] font-bold text-[#303333]">
                  {sentence(
                    category ? categoryLabel(category) : (txn.category_name ?? NO_CATEGORY_LABEL),
                  )}
                </span>
              </span>
              <span className="shrink-0 text-sm font-bold text-[#0060ad]">
                {category ? 'Cambiar' : 'Elegir'}
              </span>
            </button>
            {suggested && suggested.selectable !== false && (
              <ConfirmSuggestion transaction={txn} category={suggested} onSaved={onCategorySaved} />
            )}
          </div>
        )}

        {transfer && <TransferDetails transaction={txn} onDone={onDone} />}
        {canLink && (
          <div className={`divide-y divide-[#f0f1f0] px-3.5 ${CARD}`}>
            <TransactionRecurringAction transaction={txn} onDone={onDone} />
            <TransferDetails transaction={txn} onDone={onDone} />
          </div>
        )}

        <details className={`group ${CARD}`}>
          <summary className="flex min-h-12 cursor-pointer list-none items-center justify-between px-3.5 text-[15px] font-bold text-[#303333] [&::-webkit-details-marker]:hidden">
            Datos del banco
            <ChevronDown
              size={18}
              aria-hidden="true"
              className="text-[#5d605f] transition-transform group-open:rotate-180 motion-reduce:transition-none"
            />
          </summary>
          <BankDetails transaction={txn} className="grid-cols-2 px-3.5 pt-1 pb-4" />
        </details>
      </div>
    </PhoneSheet>
  );
}

interface ConfirmSuggestionProps {
  transaction: Transaction;
  category: Category;
  onSaved: (changed: number) => void;
}

/** The same as opening the categories and saving what is already chosen there. */
function ConfirmSuggestion({ transaction, category, onSaved }: ConfirmSuggestionProps) {
  const { sentence, problem } = useAmountText();
  const mutation = useSetTransactionCategory();
  const isChanging = useIsChangingMovement();
  useDialogOperation(mutation.isPending && 'Guardando la categoría…');
  const target = targetOf(transaction);
  const follows = !onlyThisReason(target, category) && followsByDefault(target, category);
  return (
    <div className="px-3.5 pb-3.5">
      <button
        type="button"
        onClick={() =>
          mutation.mutate(
            { transactionId: transaction.id, categoryId: category.id, onlyThis: !follows },
            { onSuccess: onSaved },
          )
        }
        disabled={isChanging}
        className="min-h-12 w-full rounded-xl bg-gradient-to-r from-[#0060ad] to-[#1f7bd1] px-4 text-[15px] font-bold text-white active:opacity-90 disabled:opacity-60"
      >
        {isChanging ? 'Guardando…' : `Confirmar ${sentence(categoryLabel(category))}`}
      </button>
      <p className="mt-1.5 text-center text-xs text-[#5d605f]">
        {follows ? 'Vale para todos los de este comercio.' : 'Solo para este movimiento.'}
      </p>
      {mutation.isError && (
        <p role="alert" className="mt-1.5 text-center text-xs text-red-600">
          {problem(mutation.error.message)}
        </p>
      )}
    </div>
  );
}
