'use client';

import { useId, useState } from 'react';
import { X } from 'lucide-react';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { AmountInput } from '@/components/features/amounts';
import { CategoryOptions } from '@/components/features/categories/CategoryOptions';
import { useCategories } from '@/hooks/useCategories';
import { useHasChanged } from '@/hooks/useHasChanged';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useModalDialog } from '@/hooks/useModalDialog';
import { useRecurringChargeActions } from '@/hooks/useRecurringCharges';
import { selectableCategories } from '@/lib/categories';
import { periodicityLabel, toIsoDate } from '@/lib/recurring';
import type {
  RecurringCreatePayload,
  RecurringDirection,
  RecurringPeriodicity,
} from '@/types/recurring';

export interface RecurringCreateInitialValues {
  display_name?: string;
  amount?: string;
  currency?: string;
  direction?: RecurringDirection;
  periodicity?: RecurringPeriodicity;
  next_predicted_date?: string;
  category_id?: string | null;
  account_id?: string | null;
  seed_transaction_id?: string | null;
  notes?: string;
}

interface RecurringCreateModalProps {
  defaultCurrency: string;
  initialValues?: RecurringCreateInitialValues;
  onClose: () => void;
  onCreated: (message: string) => void;
}

const PERIODICITIES: RecurringPeriodicity[] = [
  'WEEKLY',
  'BIWEEKLY',
  'SEMI_MONTHLY',
  'MONTHLY',
  'BIMONTHLY',
  'QUARTERLY',
  'SEMIANNUAL',
  'ANNUAL',
];

export function RecurringCreateModal({
  defaultCurrency,
  initialValues,
  onClose,
  onCreated,
}: RecurringCreateModalProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const fieldId = useId();

  const { data: categories } = useCategories();
  const { create } = useRecurringChargeActions();
  const isChanging = useIsChangingMovement();
  const { problem, coverField } = useAmountText();

  const [displayName, setDisplayName] = useState(initialValues?.display_name ?? '');
  const [direction, setDirection] = useState<RecurringDirection>(
    initialValues?.direction ?? 'DBIT',
  );
  const [amount, setAmount] = useState(initialValues?.amount ?? '');
  const [currency, setCurrency] = useState(initialValues?.currency ?? defaultCurrency);
  const [periodicity, setPeriodicity] = useState<RecurringPeriodicity>(
    initialValues?.periodicity ?? 'MONTHLY',
  );
  const [nextDate, setNextDate] = useState(
    initialValues?.next_predicted_date ?? toIsoDate(new Date()),
  );
  const [chosenId, setCategoryId] = useState(initialValues?.category_id ?? '');
  const offered = selectableCategories(categories ?? []);
  // A former category stays in its movements, but nothing new can have it.
  const categoryId = !categories || offered.some((each) => each.id === chosenId) ? chosenId : '';
  const [isInstallment, setIsInstallment] = useState(false);
  const [installmentTotal, setInstallmentTotal] = useState('');
  const [contractEndDate, setContractEndDate] = useState('');
  const [notes, setNotes] = useState(initialValues?.notes ?? '');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const hasChanges = useHasChanged(
    displayName,
    direction,
    amount,
    currency,
    periodicity,
    nextDate,
    chosenId,
    isInstallment,
    installmentTotal,
    contractEndDate,
    notes,
  );

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    const num = Number(amount);
    if (!displayName.trim() || !Number.isFinite(num) || num <= 0) {
      setErrorMsg('Introduce un nombre y un importe mayor que cero.');
      return;
    }

    const payload: RecurringCreatePayload = {
      display_name: displayName.trim(),
      amount: num.toFixed(2),
      currency: currency.trim().toUpperCase(),
      direction,
      periodicity,
      next_predicted_date: nextDate,
      category_id: categoryId || null,
      account_id: initialValues?.account_id ?? null,
      is_installment: isInstallment,
      installment_total: isInstallment ? parseInt(installmentTotal, 10) || null : null,
      contract_end_date: contractEndDate || null,
      notes: notes.trim() || null,
      seed_transaction_id: initialValues?.seed_transaction_id ?? null,
    };

    create.mutate(payload, {
      onSuccess: () => {
        onCreated(
          initialValues?.seed_transaction_id
            ? 'Movimiento marcado como recurrente'
            : 'Serie recurrente añadida',
        );
        close();
      },
      onError: (err) => {
        setErrorMsg(err instanceof Error ? err.message : 'No se pudo crear la serie.');
      },
    });
  }

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasChanges}
      busy={create.isPending && 'Guardando el recurrente…'}
      className="sheet m-auto max-h-[92vh] w-[calc(100vw-2rem)] max-w-md overflow-y-auto whitespace-normal rounded-2xl bg-white p-0 text-left shadow-2xl backdrop:bg-black/30 backdrop:backdrop-blur-sm"
    >
      <div className="p-6">
        <div className="sheet-head mb-5 flex items-start justify-between">
          <div>
            <p className="text-[11px] font-bold uppercase tracking-widest text-[#9ca3af]">
              {initialValues?.seed_transaction_id
                ? 'Desde movimiento'
                : 'Alta manual'}
            </p>
            <h2 id={titleId} className="mt-0.5 text-lg font-extrabold text-[#303333]">
              Nuevo pago o cobro recurrente
            </h2>
          </div>
          <CloseButton
            aria-label="Cerrar modal"
            className="rounded-lg p-1 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333]"
          >
            <X size={18} />
          </CloseButton>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="sheet-body">
            <DialogFields className="space-y-4">
            {/* Direction toggle */}
            <div className="grid grid-cols-2 gap-2 rounded-xl bg-[#f3f4f3] p-1">
              {(
                [
                  ['DBIT', 'Pago / gasto'],
                  ['CRDT', 'Cobro / ingreso'],
                ] as const
              ).map(([val, label]) => (
                <button
                  key={val}
                  type="button"
                  aria-pressed={direction === val}
                  onClick={() => setDirection(val)}
                  className={`rounded-lg py-2 text-xs font-bold transition-all ${
                    direction === val
                      ? 'bg-white text-[#303333] shadow-sm'
                      : 'text-[#5d605f]'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            <div>
              <label
                htmlFor={`${fieldId}-name`}
                className="mb-1 block text-xs font-semibold text-[#5d605f]"
              >
                Nombre
              </label>
              <input
                id={`${fieldId}-name`}
                type="text"
                required
                placeholder="Ej. Seguro de coche, Gimnasio, Nómina…"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                className={`w-full rounded-xl bg-[#f3f4f3] px-3.5 py-2.5 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 ${coverField(displayName)}`}
              />
            </div>

            <div className="grid grid-cols-3 gap-3">
              <div className="col-span-2">
                <label
                  htmlFor={`${fieldId}-amount`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Importe
                </label>
                <AmountInput
                  id={`${fieldId}-amount`}
                  type="number"
                  step="0.01"
                  min="0.01"
                  required
                  placeholder="0.00"
                  wrapperClassName="w-full text-sm"
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3.5 py-2.5 text-sm tabular-nums text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                />
              </div>
              <div>
                <label
                  htmlFor={`${fieldId}-currency`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Divisa
                </label>
                <input
                  id={`${fieldId}-currency`}
                  type="text"
                  maxLength={3}
                  required
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value.toUpperCase())}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2.5 text-sm uppercase text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor={`${fieldId}-periodicity`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Periodicidad
                </label>
                <select
                  id={`${fieldId}-periodicity`}
                  value={periodicity}
                  onChange={(e) => setPeriodicity(e.target.value as RecurringPeriodicity)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2.5 text-sm text-[#303333] outline-none"
                >
                  {PERIODICITIES.map((p) => (
                    <option key={p} value={p}>
                      {periodicityLabel(p)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label
                  htmlFor={`${fieldId}-next-date`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Próxima fecha
                </label>
                <input
                  id={`${fieldId}-next-date`}
                  type="date"
                  required
                  value={nextDate}
                  onChange={(e) => setNextDate(e.target.value)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2.5 text-sm text-[#303333] outline-none"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label
                  htmlFor={`${fieldId}-category`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Categoría (opcional)
                </label>
                <select
                  id={`${fieldId}-category`}
                  value={categoryId}
                  onChange={(e) => setCategoryId(e.target.value)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2.5 text-sm text-[#303333] outline-none"
                >
                  <option value="">Sin categoría</option>
                  <CategoryOptions
                    categories={offered}
                    first={direction === 'CRDT' ? 'income' : 'expense'}
                  />
                </select>
              </div>
              <div>
                <label
                  htmlFor={`${fieldId}-end-date`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Renovación / fin
                </label>
                <input
                  id={`${fieldId}-end-date`}
                  type="date"
                  value={contractEndDate}
                  onChange={(e) => setContractEndDate(e.target.value)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2.5 text-sm text-[#303333] outline-none"
                />
              </div>
            </div>

            <label className="flex items-center gap-2 text-xs font-semibold text-[#303333]">
              <input
                type="checkbox"
                checked={isInstallment}
                onChange={(e) => setIsInstallment(e.target.checked)}
                className="rounded border-[#d0d1d0]"
              />
              Es un pago a plazos con número fijo de cuotas
            </label>

            {isInstallment && (
              <div>
                <label
                  htmlFor={`${fieldId}-total`}
                  className="mb-1 block text-xs font-semibold text-[#5d605f]"
                >
                  Número total de plazos
                </label>
                <input
                  id={`${fieldId}-total`}
                  type="number"
                  min={1}
                  max={600}
                  required
                  value={installmentTotal}
                  onChange={(e) => setInstallmentTotal(e.target.value)}
                  className="w-full rounded-xl bg-[#f3f4f3] px-3.5 py-2.5 text-sm tabular-nums text-[#303333] outline-none"
                />
              </div>
            )}

            <div>
              <label
                htmlFor={`${fieldId}-notes`}
                className="mb-1 block text-xs font-semibold text-[#5d605f]"
              >
                Notas (opcional)
              </label>
              <textarea
                id={`${fieldId}-notes`}
                rows={2}
                placeholder="Detalles de póliza, cuenta o condiciones…"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                className={`w-full rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-sm text-[#303333] outline-none ${coverField(notes)}`}
              />
            </div>

            </DialogFields>
          </div>

          {errorMsg && (
            <p role="alert" className="text-xs font-medium text-red-600">
              {problem(errorMsg)}
            </p>
          )}

          <div className="sheet-actions flex gap-2 pt-2">
            <CloseButton className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed]">
              Cancelar
            </CloseButton>
            <button
              type="submit"
              disabled={isChanging}
              className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white hover:opacity-90 disabled:opacity-60"
            >
              {create.isPending ? 'Guardando…' : 'Guardar'}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  );
}
