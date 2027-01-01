'use client';

import { useId, useState, type ReactNode } from 'react';
import {
  Check,
  CreditCard,
  GitMerge,
  Pause,
  Pencil,
  Play,
  PowerOff,
  Trash2,
  Unlink,
  X,
  XCircle,
} from 'lucide-react';
import { Amount, AmountInput, ConvertedAmount } from '@/components/features/amounts';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { CategoryOptions } from '@/components/features/categories/CategoryOptions';
import { useCategories } from '@/hooks/useCategories';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useModalDialog } from '@/hooks/useModalDialog';
import {
  useRecurringChargeActions,
  useRecurringDetail,
} from '@/hooks/useRecurringCharges';
import { selectableCategories } from '@/lib/categories';
import { formatDate, maskIban, parseLocalDate } from '@/lib/format';
import {
  buildRecurringUpdate,
  mergeCandidates,
  periodicityLabel,
  reactivatedMessage,
  recurringEditForm,
  signalLabel,
  statusLabel,
  type RecurringEditForm,
} from '@/lib/recurring';
import type {
  RecurringAnchorType,
  RecurringCharge,
  RecurringPeriodicity,
} from '@/types/recurring';

interface RecurringDetailDrawerProps {
  chargeId: string;
  mainCurrency: string;
  allSeries: RecurringCharge[];
  onClose: () => void;
  onActionMessage: (message: string, undoChargeId?: string) => void;
  /** Notices of the page: outside, the panel would cover them */
  children?: ReactNode;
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

const ANCHOR_LABELS: Record<RecurringAnchorType, string> = {
  FIXED_DOM: 'Día fijo del mes',
  END_OF_MONTH: 'Último día del mes',
  LAST_BUSINESS_DAY: 'Último día hábil',
  FIXED_DOW: 'Día de la semana',
  SEMI_MONTHLY: 'Quincenal calendario',
  FIXED_MONTH_DAY: 'Fecha anual',
};

/** What the form of the installments starts with. */
function installmentValues(charge: RecurringCharge) {
  return {
    total: String(charge.installment_total ?? ''),
    start: charge.installment_start_date ?? charge.first_seen_date ?? charge.last_seen_date,
  };
}

export function RecurringDetailDrawer({
  chargeId,
  mainCurrency,
  allSeries,
  onClose,
  onActionMessage,
  children,
}: RecurringDetailDrawerProps) {
  const { dialogRef, titleId, close } = useModalDialog();
  const fieldId = useId();
  const { hidden, amount: formatAmountText, sentence, name, problem, coverField } = useAmountText();

  const { data: detail, isLoading, isError } = useRecurringDetail(chargeId);
  const { data: categories } = useCategories();
  const actions = useRecurringChargeActions();
  const isChangingMovement = useIsChangingMovement();

  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<RecurringEditForm | null>(null);
  // What the form was opened with, in case the series changes meanwhile
  const [initialForm, setInitialForm] = useState<RecurringEditForm | null>(null);

  const [showInstallment, setShowInstallment] = useState(false);
  const [installmentTotal, setInstallmentTotal] = useState('');
  const [installmentStart, setInstallmentStart] = useState('');

  const [showMerge, setShowMerge] = useState(false);
  const [mergeTargetId, setMergeTargetId] = useState('');

  const [confirmingRemoval, setConfirmingRemoval] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isBusy = Object.values(actions).some((action) => action.isPending);
  const hasEdits =
    editing &&
    form !== null &&
    initialForm !== null &&
    Object.keys(buildRecurringUpdate(initialForm, form)).length > 0;
  const installment = detail && installmentValues(detail);
  const hasInstallment =
    showInstallment &&
    !!installment &&
    (installmentTotal !== installment.total || installmentStart !== installment.start);
  const hasMerge = showMerge && mergeTargetId !== '';

  function openInstallment() {
    if (!installment) return;
    setInstallmentTotal(installment.total);
    setInstallmentStart(installment.start);
    setShowInstallment(true);
  }

  function leaveInstallment() {
    setShowInstallment(false);
    setInstallmentTotal('');
    setInstallmentStart('');
  }

  function leaveMerge() {
    setShowMerge(false);
    setMergeTargetId('');
  }

  /** Callbacks of an action: say that it is done, or why it could not be. */
  function outcome<T>(failure: string, onSuccess: (result: T) => void) {
    setErrorMsg(null);
    return {
      onSuccess,
      onError: (err: Error) => setErrorMsg(err.message || failure),
    };
  }

  function startEditing() {
    if (!detail) return;
    const current = recurringEditForm(detail);
    setForm(current);
    setInitialForm(current);
    setEditing(true);
    setErrorMsg(null);
  }

  function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!detail || !form || !initialForm) return;
    const data = buildRecurringUpdate(initialForm, form);
    if (Object.keys(data).length === 0) {
      setEditing(false);
      return;
    }
    actions.update.mutate(
      { id: detail.id, data },
      outcome('No se pudo guardar.', () => {
        setEditing(false);
        onActionMessage('Serie actualizada');
      }),
    );
  }

  function handleSaveInstallment(e: React.FormEvent) {
    e.preventDefault();
    if (!detail) return;
    const total = parseInt(installmentTotal, 10);
    if (!total || total < 1) return;
    actions.setInstallment.mutate(
      {
        id: detail.id,
        total,
        startDate: installmentStart || null,
      },
      outcome('No se pudo guardar el plan a plazos.', () => {
        setShowInstallment(false);
        onActionMessage('Plan a plazos guardado');
      }),
    );
  }

  function handleMerge() {
    if (!detail || !mergeTargetId) return;
    actions.merge.mutate(
      { source_id: detail.id, target_id: mergeTargetId },
      outcome('No se pudieron fusionar.', () => {
        onActionMessage('Series fusionadas correctamente');
        close();
      }),
    );
  }

  function handleRemove() {
    if (!detail) return;
    actions.remove.mutate(
      detail.id,
      outcome('No se pudo eliminar.', () => {
        onActionMessage('Serie manual eliminada');
        close();
      }),
    );
  }

  const candidates = detail ? mergeCandidates(detail, allSeries) : [];

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasEdits || hasInstallment || hasMerge}
      busy={
        (actions.merge.isPending && 'Fusionando las series…') ||
        (actions.remove.isPending && 'Eliminando la serie…') ||
        (isBusy && 'Guardando los cambios…')
      }
      // The first Escape leaves the form, not the panel.
      onEscape={editing && !hasEdits ? () => setEditing(false) : undefined}
      className="sheet m-0 ml-auto h-dvh max-h-none w-full max-w-lg flex-col bg-white p-0 shadow-2xl backdrop:bg-black/30 backdrop:backdrop-blur-sm open:flex"
    >
      {/* Header */}
      <div className="sheet-head flex items-start justify-between gap-3 border-b border-[#f3f4f3] px-6 py-5">
        <div className="min-w-0">
          <p className="text-[11px] font-bold uppercase tracking-widest text-[#9ca3af]">
            {detail ? statusLabel(detail.status) : 'Detalle'}
          </p>
          <h2 id={titleId} className="mt-0.5 truncate text-xl font-extrabold text-[#303333]">
            {detail ? name(detail.display_name) : 'Cargando…'}
          </h2>
        </div>
        <div className="flex items-center gap-1.5">
          {detail && !editing && (
            <button
              type="button"
              onClick={startEditing}
              disabled={isBusy}
              className="inline-flex items-center gap-1 rounded-xl bg-[#f3f4f3] px-3 py-1.5 text-xs font-semibold text-[#303333] hover:bg-[#edeeed]"
            >
              <Pencil size={12} />
              Editar
            </button>
          )}
          <CloseButton
            aria-label="Cerrar panel"
            className="rounded-xl p-1.5 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333]"
          >
            <X size={18} />
          </CloseButton>
        </div>
      </div>

      {/* Out of the scroll: the button that failed may be far below */}
      {errorMsg && (
        <p
          role="alert"
          className="border-b border-red-100 bg-red-50 px-6 py-3 text-xs font-medium text-red-600"
        >
          {problem(errorMsg)}
        </p>
      )}

      {/* Scrollable body: on a phone it is the whole sheet that scrolls */}
      <div className="flex-1 overflow-y-auto px-6 py-5 space-y-6 movil:flex-none movil:overflow-visible movil:px-5 movil:pb-[calc(1.25rem+var(--safe-bottom))]">
        {isLoading && (
          <div className="space-y-3">
            <div className="h-20 animate-pulse rounded-2xl bg-[#f3f4f3]" />
            <div className="h-36 animate-pulse rounded-2xl bg-[#f3f4f3]" />
          </div>
        )}

        {isError && (
          <p className="text-sm text-red-600">
            No se pudo cargar el detalle de esta serie.
          </p>
        )}

        {detail && (
          <>
            {/* Key figures card */}
            <div className="rounded-2xl bg-[#f7f8f7] p-4">
              <div className="flex items-baseline justify-between gap-2">
                <div className="tabular-nums">
                  <p
                    className={`text-2xl font-extrabold ${
                      detail.direction === 'CRDT' ? 'text-[#1a6b3c]' : 'text-[#303333]'
                    }`}
                  >
                    {detail.direction === 'CRDT' ? '+' : ''}
                    <Amount value={detail.amount} currency={detail.currency} />
                  </p>
                  <ConvertedAmount
                    held={detail.currency}
                    converted={detail.converted_amount}
                    currency={mainCurrency}
                    as="p"
                    className="text-xs text-[#5d605f]"
                  />
                </div>
                <div className="text-right text-xs text-[#5d605f]">
                  <p className="font-semibold text-[#303333]">
                    {periodicityLabel(detail.periodicity)}
                  </p>
                  <p>
                    Próximo:{' '}
                    {formatDate(parseLocalDate(detail.next_predicted_date), {
                      day: 'numeric',
                      month: 'short',
                      year: 'numeric',
                    })}
                  </p>
                </div>
              </div>

              {detail.previous_amount && detail.price_changed_at && (
                <p className="mt-2 rounded-lg bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-800">
                  Cambio de importe desde{' '}
                  <Amount value={detail.previous_amount} currency={detail.currency} /> el{' '}
                  {formatDate(parseLocalDate(detail.price_changed_at), {
                    day: 'numeric',
                    month: 'short',
                    year: 'numeric',
                  })}
                  .
                </p>
              )}

              {detail.is_installment && detail.installment_total != null && (
                <p className="mt-2 text-xs font-semibold text-[#0060ad]">
                  Plan a plazos: {detail.installment_paid ?? 0} / {detail.installment_total}{' '}
                  cuotas
                  {detail.installment_start_date &&
                    ` (desde ${formatDate(parseLocalDate(detail.installment_start_date), {
                      day: 'numeric',
                      month: 'short',
                      year: 'numeric',
                    })})`}
                </p>
              )}

              {detail.contract_end_date && (
                <p className="mt-1.5 text-xs text-[#5d605f]">
                  Renovación / fin de contrato:{' '}
                  <strong className="text-[#303333]">
                    {formatDate(parseLocalDate(detail.contract_end_date), {
                      day: 'numeric',
                      month: 'short',
                      year: 'numeric',
                    })}
                  </strong>
                </p>
              )}

              {detail.notes && (
                <p className="mt-2 text-xs text-[#5d605f] whitespace-pre-wrap">
                  {sentence(detail.notes)}
                </p>
              )}

              {detail.signals && detail.signals.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {detail.signals.map((sig) => (
                    <span
                      key={sig}
                      className="rounded-md bg-white px-2 py-0.5 text-[10px] font-semibold text-[#5d605f]"
                    >
                      {signalLabel(sig)}
                    </span>
                  ))}
                </div>
              )}
            </div>

            {/* Inline edit form */}
            {editing && form && (
              <form
                onSubmit={handleSaveEdit}
                className="space-y-3 rounded-2xl border border-[#e5e7eb] p-4"
              >
                <p className="text-xs font-bold uppercase tracking-wider text-[#5d605f]">
                  Editar serie
                </p>
                <DialogFields className="space-y-3">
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
                      value={form.display_name}
                      onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                      className={`w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20 ${coverField(form.display_name)}`}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label
                        htmlFor={`${fieldId}-amount`}
                        className="mb-1 block text-xs font-semibold text-[#5d605f]"
                      >
                        Importe ({detail.currency})
                      </label>
                      <AmountInput
                        id={`${fieldId}-amount`}
                        type="number"
                        step="0.01"
                        min="0.01"
                        required
                        wrapperClassName="w-full text-sm"
                        value={form.amount}
                        onChange={(e) => setForm({ ...form, amount: e.target.value })}
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm tabular-nums text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor={`${fieldId}-periodicity`}
                        className="mb-1 block text-xs font-semibold text-[#5d605f]"
                      >
                        Periodicidad
                      </label>
                      <select
                        id={`${fieldId}-periodicity`}
                        value={form.periodicity}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            periodicity: e.target.value as RecurringPeriodicity,
                          })
                        }
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      >
                        {PERIODICITIES.map((p) => (
                          <option key={p} value={p}>
                            {periodicityLabel(p)}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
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
                        value={form.next_predicted_date}
                        onChange={(e) =>
                          setForm({ ...form, next_predicted_date: e.target.value })
                        }
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor={`${fieldId}-anchor`}
                        className="mb-1 block text-xs font-semibold text-[#5d605f]"
                      >
                        Ancla calendario
                      </label>
                      <select
                        id={`${fieldId}-anchor`}
                        value={form.anchor_type}
                        onChange={(e) =>
                          setForm({
                            ...form,
                            anchor_type: e.target.value as RecurringAnchorType,
                          })
                        }
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      >
                        {(Object.keys(ANCHOR_LABELS) as RecurringAnchorType[]).map((at) => (
                          <option key={at} value={at}>
                            {ANCHOR_LABELS[at]}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label
                        htmlFor={`${fieldId}-category`}
                        className="mb-1 block text-xs font-semibold text-[#5d605f]"
                      >
                        Categoría
                      </label>
                      <select
                        id={`${fieldId}-category`}
                        value={form.category_id}
                        onChange={(e) => setForm({ ...form, category_id: e.target.value })}
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      >
                        <option value="">Sin categoría</option>
                        <CategoryOptions
                          categories={selectableCategories(categories ?? [], detail.category_id)}
                          first={detail.direction === 'CRDT' ? 'income' : 'expense'}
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
                        value={form.contract_end_date}
                        onChange={(e) =>
                          setForm({ ...form, contract_end_date: e.target.value })
                        }
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor={`${fieldId}-notes`}
                      className="mb-1 block text-xs font-semibold text-[#5d605f]"
                    >
                      Notas
                    </label>
                    <textarea
                      id={`${fieldId}-notes`}
                      rows={2}
                      value={form.notes}
                      onChange={(e) => setForm({ ...form, notes: e.target.value })}
                      className={`w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none ${coverField(form.notes)}`}
                    />
                  </div>

                </DialogFields>

                <div className="flex justify-end gap-2 pt-1">
                  <CloseButton
                    onLeave={() => setEditing(false)}
                    hasChanges={hasEdits}
                    className="rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333]"
                  >
                    Cancelar
                  </CloseButton>
                  <button
                    type="submit"
                    disabled={isBusy}
                    className="inline-flex items-center gap-1 rounded-xl bg-[#0060ad] px-4 py-2 text-xs font-bold text-white hover:opacity-90 disabled:opacity-50"
                  >
                    <Check size={13} />
                    Guardar cambios
                  </button>
                </div>
              </form>
            )}

            {/* Lifecycle actions */}
            <div className="space-y-2.5">
              <p className="text-[11px] font-bold uppercase tracking-wider text-[#9ca3af]">
                Acciones
              </p>
              <div className="flex flex-wrap gap-2">
                {detail.status === 'suggested' && (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() =>
                      actions.confirm.mutate(
                        detail.id,
                        outcome('No se pudo confirmar.', () =>
                          onActionMessage('Serie confirmada'),
                        ),
                      )
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[#1a6b3c] px-3.5 py-2 text-xs font-bold text-white hover:opacity-90 disabled:opacity-50"
                  >
                    <Check size={13} />
                    Confirmar
                  </button>
                )}

                {(detail.status === 'active' || detail.status === 'overdue') && (
                  <>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
                        actions.pause.mutate(
                          detail.id,
                          outcome('No se pudo pausar.', () =>
                            onActionMessage('Serie pausada', detail.id),
                          ),
                        )
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333] hover:bg-[#edeeed] disabled:opacity-50"
                    >
                      <Pause size={13} />
                      Pausar
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() =>
                        actions.end.mutate(
                          detail.id,
                          outcome('No se pudo dar de baja.', () =>
                            onActionMessage('Marcada como baja', detail.id),
                          ),
                        )
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-800 hover:bg-amber-100 disabled:opacity-50"
                    >
                      <PowerOff size={13} />
                      Me he dado de baja
                    </button>
                  </>
                )}

                {(detail.status === 'paused' ||
                  detail.status === 'ended' ||
                  detail.status === 'rejected') && (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() =>
                      actions.resume.mutate(
                        detail.id,
                        outcome('No se pudo reactivar.', (updated: RecurringCharge) =>
                          onActionMessage(
                            reactivatedMessage({
                              ...updated,
                              display_name: name(updated.display_name),
                            }),
                          ),
                        ),
                      )
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[#1a6b3c] px-3.5 py-2 text-xs font-bold text-white hover:opacity-90 disabled:opacity-50"
                  >
                    <Play size={13} />
                    {detail.status === 'rejected' ? 'Deshacer' : 'Reactivar'}
                  </button>
                )}

                <CloseButton
                  onLeave={showInstallment ? leaveInstallment : openInstallment}
                  hasChanges={hasInstallment}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[#e8f0f8] px-3.5 py-2 text-xs font-semibold text-[#0060ad] hover:bg-[#d9e6f3]"
                >
                  <CreditCard size={13} />
                  Es un plazo
                </CloseButton>

                {candidates.length > 0 && (
                  <CloseButton
                    onLeave={showMerge ? leaveMerge : () => setShowMerge(true)}
                    hasChanges={hasMerge}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333] hover:bg-[#edeeed]"
                  >
                    <GitMerge size={13} />
                    Fusionar
                  </CloseButton>
                )}

                {detail.status !== 'rejected' && (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() =>
                      detail.source === 'manual'
                        ? setConfirmingRemoval(true)
                        : actions.reject.mutate(
                            detail.id,
                            outcome('No se pudo descartar.', () => {
                              onActionMessage('Marcada como no recurrente', detail.id);
                              close();
                            }),
                          )
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl bg-red-50 px-3.5 py-2 text-xs font-semibold text-red-600 hover:bg-red-100 disabled:opacity-50"
                  >
                    {detail.source === 'manual' ? (
                      <>
                        <Trash2 size={13} />
                        Eliminar
                      </>
                    ) : (
                      <>
                        <XCircle size={13} />
                        No es recurrente
                      </>
                    )}
                  </button>
                )}
              </div>

              {/* There is no way back from a removal */}
              {confirmingRemoval && (
                <div className="space-y-2.5 rounded-xl border border-red-100 bg-red-50 p-3.5">
                  <p className="text-xs font-bold text-red-700">
                    ¿Eliminar «{name(detail.display_name)}»?
                  </p>
                  <p className="text-[11px] text-[#5d605f]">
                    No se puede deshacer. Tus movimientos no se borran.
                  </p>
                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => setConfirmingRemoval(false)}
                      disabled={isBusy}
                      className="rounded-lg px-3 py-1.5 text-xs text-[#5d605f]"
                    >
                      Cancelar
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={handleRemove}
                      className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-bold text-white disabled:opacity-50"
                    >
                      Eliminar serie
                    </button>
                  </div>
                </div>
              )}

              {/* Installment inline form */}
              {showInstallment && (
                <form
                  onSubmit={handleSaveInstallment}
                  className="rounded-xl border border-blue-100 bg-blue-50/40 p-3.5 space-y-2.5"
                >
                  <p className="text-xs font-bold text-[#0060ad]">
                    Configurar plan a plazos
                  </p>
                  <DialogFields className="grid grid-cols-2 gap-2.5">
                    <div>
                      <label
                        htmlFor={`${fieldId}-total`}
                        className="mb-1 block text-[11px] font-semibold text-[#5d605f]"
                      >
                        Total de cuotas
                      </label>
                      <input
                        id={`${fieldId}-total`}
                        type="number"
                        min={1}
                        max={600}
                        required
                        value={installmentTotal}
                        onChange={(e) => setInstallmentTotal(e.target.value)}
                        className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2.5 py-1.5 text-xs"
                      />
                    </div>
                    <div>
                      <label
                        htmlFor={`${fieldId}-start`}
                        className="mb-1 block text-[11px] font-semibold text-[#5d605f]"
                      >
                        Desde la fecha
                      </label>
                      {detail.occurrences.length > 0 ? (
                        <select
                          id={`${fieldId}-start`}
                          value={installmentStart}
                          onChange={(e) => setInstallmentStart(e.target.value)}
                          className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2 py-1.5 text-xs"
                        >
                          {detail.occurrences.map((occ) => (
                            <option key={occ.id} value={occ.date}>
                              {formatDate(parseLocalDate(occ.date), {
                                day: 'numeric',
                                month: 'short',
                                year: 'numeric',
                              })}{' '}
                              ({formatAmountText(occ.amount, occ.currency)})
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id={`${fieldId}-start`}
                          type="date"
                          value={installmentStart}
                          onChange={(e) => setInstallmentStart(e.target.value)}
                          className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2 py-1.5 text-xs"
                        />
                      )}
                    </div>
                  </DialogFields>
                  <div className="flex justify-end gap-2">
                    <CloseButton
                      onLeave={leaveInstallment}
                      hasChanges={hasInstallment}
                      className="text-xs text-[#5d605f]"
                    >
                      Cancelar
                    </CloseButton>
                    <button
                      type="submit"
                      disabled={isBusy}
                      className="rounded-lg bg-[#0060ad] px-3 py-1.5 text-xs font-bold text-white disabled:opacity-50"
                    >
                      Guardar plazo
                    </button>
                  </div>
                </form>
              )}

              {/* Merge selector */}
              {showMerge && (
                <div className="rounded-xl border border-[#e5e7eb] bg-[#faf9f8] p-3.5 space-y-2.5">
                  <p className="text-xs font-bold text-[#303333]">
                    Fusionar esta serie dentro de otra
                  </p>
                  <p className="text-[11px] text-[#5d605f]">
                    Todos los movimientos vinculados pasarán a la serie destino.
                  </p>
                  <select
                    aria-label="Serie destino"
                    value={mergeTargetId}
                    onChange={(e) => setMergeTargetId(e.target.value)}
                    disabled={isBusy}
                    className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2.5 py-2 text-xs"
                  >
                    <option value="">Selecciona la serie destino…</option>
                    {candidates.map((s) => (
                      <option key={s.id} value={s.id}>
                        {name(s.display_name)} ({formatAmountText(s.amount, s.currency)} ·{' '}
                        {periodicityLabel(s.periodicity)})
                      </option>
                    ))}
                  </select>
                  <div className="flex justify-end gap-2">
                    <CloseButton
                      onLeave={leaveMerge}
                      hasChanges={hasMerge}
                      className="text-xs text-[#5d605f]"
                    >
                      Cancelar
                    </CloseButton>
                    <button
                      type="button"
                      disabled={!mergeTargetId || isBusy}
                      onClick={handleMerge}
                      className="rounded-lg bg-[#0060ad] px-3 py-1.5 text-xs font-bold text-white disabled:opacity-50"
                    >
                      Fusionar series
                    </button>
                  </div>
                </div>
              )}
            </div>

            {/* Real linked occurrences */}
            <div>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-[#9ca3af]">
                Historial de movimientos reales ({detail.occurrences.length})
              </h3>
              {detail.occurrences.length === 0 ? (
                <p className="mt-3 rounded-xl bg-[#f7f8f7] px-4 py-6 text-center text-xs text-[#5d605f]">
                  Aún no hay movimientos bancarios vinculados a esta serie.
                </p>
              ) : (
                <div className="mt-2.5 divide-y divide-[#f3f4f3] rounded-2xl border border-[#f0f1f0]">
                  {detail.occurrences.map((occ) => (
                    <div
                      key={occ.id}
                      className="flex items-center justify-between gap-3 px-3.5 py-3"
                    >
                      <div className="min-w-0">
                        <p className="text-xs font-bold text-[#303333]">
                          {formatDate(parseLocalDate(occ.date), {
                            day: 'numeric',
                            month: 'short',
                            year: 'numeric',
                          })}
                          <span className="ml-2 font-normal text-[#5d605f]">
                            {occ.bank_name}
                            {occ.account_iban
                              ? ` · ${hidden ? maskIban(occ.account_iban) : occ.account_iban}`
                              : ''}
                          </span>
                        </p>
                        <p className="mt-0.5 truncate text-xs text-[#5d605f]">
                          {occ.description ? sentence(occ.description) : 'Movimiento'}
                          {occ.match_method === 'manual' && (
                            <span className="ml-1.5 rounded bg-[#e8f0f8] px-1.5 py-0.5 text-[10px] font-semibold text-[#0060ad]">
                              Manual
                            </span>
                          )}
                        </p>
                      </div>
                      <div className="flex shrink-0 items-center gap-2">
                        <div className="text-right tabular-nums">
                          <p className="text-xs font-bold text-[#303333]">
                            <Amount value={occ.amount} currency={occ.currency} />
                          </p>
                          <ConvertedAmount
                            held={occ.currency}
                            converted={occ.converted_amount}
                            currency={mainCurrency}
                            as="p"
                            className="text-[10px] text-[#5d605f]"
                          />
                        </div>
                        <button
                          type="button"
                          title="Desvincular movimiento"
                          aria-label={`Desvincular el movimiento del ${formatDate(parseLocalDate(occ.date), { day: 'numeric', month: 'long' })}`}
                          disabled={isBusy || isChangingMovement}
                          onClick={() =>
                            actions.unlinkOccurrence.mutate(
                              {
                                chargeId: detail.id,
                                transactionId: occ.transaction_id,
                              },
                              outcome('No se pudo desvincular.', () =>
                                onActionMessage('Movimiento desvinculado'),
                              ),
                            )
                          }
                          className="rounded-lg p-1.5 text-[#9ca3af] hover:bg-red-50 hover:text-red-600 disabled:opacity-50"
                        >
                          <Unlink size={13} />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
      {children}
    </ModalDialog>
  );
}
