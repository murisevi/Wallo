'use client';

import { useState } from 'react';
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
import { useCategories } from '@/hooks/useCategories';
import {
  useRecurringChargeActions,
  useRecurringDetail,
} from '@/hooks/useRecurringCharges';
import { convertedLabel, formatCurrency, formatDate, parseLocalDate } from '@/lib/format';
import { periodicityLabel, signalLabel, statusLabel } from '@/lib/recurring';
import type {
  RecurringAnchorType,
  RecurringCharge,
  RecurringPeriodicity,
  RecurringUpdatePayload,
} from '@/types/recurring';

interface RecurringDetailDrawerProps {
  chargeId: string;
  mainCurrency: string;
  allSeries: RecurringCharge[];
  onClose: () => void;
  onActionMessage: (message: string, undoChargeId?: string) => void;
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

export function RecurringDetailDrawer({
  chargeId,
  mainCurrency,
  allSeries,
  onClose,
  onActionMessage,
}: RecurringDetailDrawerProps) {
  const { data: detail, isLoading, isError } = useRecurringDetail(chargeId);
  const { data: categories } = useCategories();
  const actions = useRecurringChargeActions();

  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<{
    display_name: string;
    amount: string;
    periodicity: RecurringPeriodicity;
    next_predicted_date: string;
    anchor_type: RecurringAnchorType;
    anchor_value: string;
    category_id: string;
    contract_end_date: string;
    notes: string;
  } | null>(null);

  const [showInstallment, setShowInstallment] = useState(false);
  const [installmentTotal, setInstallmentTotal] = useState('');
  const [installmentStart, setInstallmentStart] = useState('');

  const [showMerge, setShowMerge] = useState(false);
  const [mergeTargetId, setMergeTargetId] = useState('');

  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  function startEditing() {
    if (!detail) return;
    setForm({
      display_name: detail.display_name,
      amount: detail.amount,
      periodicity: detail.periodicity,
      next_predicted_date: detail.next_predicted_date,
      anchor_type: detail.anchor_type,
      anchor_value: String(detail.anchor_value),
      category_id: detail.category_id ?? '',
      contract_end_date: detail.contract_end_date ?? '',
      notes: detail.notes ?? '',
    });
    setEditing(true);
    setErrorMsg(null);
  }

  function handleSaveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!detail || !form) return;
    setErrorMsg(null);
    const payload: RecurringUpdatePayload = {
      display_name: form.display_name.trim(),
      amount: form.amount,
      periodicity: form.periodicity,
      next_predicted_date: form.next_predicted_date,
      anchor_type: form.anchor_type,
      anchor_value: Number(form.anchor_value) || 1,
      category_id: form.category_id || null,
      contract_end_date: form.contract_end_date || null,
      notes: form.notes.trim() || null,
    };
    actions.update.mutate(
      { id: detail.id, data: payload },
      {
        onSuccess: () => {
          setEditing(false);
          onActionMessage('Serie actualizada');
        },
        onError: (err) => {
          setErrorMsg(err instanceof Error ? err.message : 'No se pudo guardar.');
        },
      },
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
      {
        onSuccess: () => {
          setShowInstallment(false);
          onActionMessage('Plan a plazos guardado');
        },
        onError: (err) => {
          setErrorMsg(err instanceof Error ? err.message : 'Error al guardar plazo.');
        },
      },
    );
  }

  function handleMerge() {
    if (!detail || !mergeTargetId) return;
    actions.merge.mutate(
      { source_id: detail.id, target_id: mergeTargetId },
      {
        onSuccess: () => {
          onActionMessage('Series fusionadas correctamente');
          onClose();
        },
        onError: (err) => {
          setErrorMsg(err instanceof Error ? err.message : 'No se pudieron fusionar.');
        },
      },
    );
  }

  const mergeCandidates = allSeries.filter(
    (s) =>
      s.id !== chargeId &&
      (s.status === 'active' || s.status === 'overdue' || s.status === 'suggested'),
  );

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/30 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside
        aria-label="Detalle de serie recurrente"
        className="flex h-full w-full max-w-lg flex-col bg-white shadow-2xl"
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-[#f3f4f3] px-6 py-5">
          <div className="min-w-0">
            <p className="text-[11px] font-bold uppercase tracking-widest text-[#9ca3af]">
              {detail ? statusLabel(detail.status) : 'Detalle'}
            </p>
            <h2 className="mt-0.5 truncate text-xl font-extrabold text-[#303333]">
              {detail?.display_name ?? 'Cargando…'}
            </h2>
          </div>
          <div className="flex items-center gap-1.5">
            {detail && !editing && (
              <button
                type="button"
                onClick={startEditing}
                className="inline-flex items-center gap-1 rounded-xl bg-[#f3f4f3] px-3 py-1.5 text-xs font-semibold text-[#303333] hover:bg-[#edeeed]"
              >
                <Pencil size={12} />
                Editar
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              aria-label="Cerrar panel"
              className="rounded-xl p-1.5 text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333]"
            >
              <X size={18} />
            </button>
          </div>
        </div>

        {/* Scrollable body */}
        <div className="flex-1 overflow-y-auto px-6 py-5 space-y-6">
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

          {errorMsg && (
            <p role="alert" className="rounded-xl bg-red-50 px-4 py-2.5 text-xs font-medium text-red-600">
              {errorMsg}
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
                      {formatCurrency(detail.amount, detail.currency)}
                    </p>
                    {convertedLabel(detail.currency, detail.converted_amount, mainCurrency) && (
                      <p className="text-xs text-[#5d605f]">
                        {convertedLabel(detail.currency, detail.converted_amount, mainCurrency)}
                      </p>
                    )}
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
                    {formatCurrency(detail.previous_amount, detail.currency)} el{' '}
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
                    {detail.notes}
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
                  <div>
                    <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                      Nombre
                    </label>
                    <input
                      type="text"
                      required
                      value={form.display_name}
                      onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                      className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div>
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Importe ({detail.currency})
                      </label>
                      <input
                        type="number"
                        step="0.01"
                        min="0.01"
                        required
                        value={form.amount}
                        onChange={(e) => setForm({ ...form, amount: e.target.value })}
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm tabular-nums text-[#303333] outline-none focus:ring-2 focus:ring-[#0060ad]/20"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Periodicidad
                      </label>
                      <select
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
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Próxima fecha
                      </label>
                      <input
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
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Ancla calendario
                      </label>
                      <select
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
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Categoría
                      </label>
                      <select
                        value={form.category_id}
                        onChange={(e) => setForm({ ...form, category_id: e.target.value })}
                        className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                      >
                        <option value="">Sin categoría</option>
                        {(categories ?? []).map((cat) => (
                          <option key={cat.id} value={cat.id}>
                            {cat.name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div>
                      <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                        Renovación / fin
                      </label>
                      <input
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
                    <label className="mb-1 block text-xs font-semibold text-[#5d605f]">
                      Notas
                    </label>
                    <textarea
                      rows={2}
                      value={form.notes}
                      onChange={(e) => setForm({ ...form, notes: e.target.value })}
                      className="w-full rounded-xl bg-[#f3f4f3] px-3 py-2 text-sm text-[#303333] outline-none"
                    />
                  </div>

                  <div className="flex justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => setEditing(false)}
                      className="rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333]"
                    >
                      Cancelar
                    </button>
                    <button
                      type="submit"
                      disabled={actions.update.isPending}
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
                      onClick={() =>
                        actions.confirm.mutate(detail.id, {
                          onSuccess: () => onActionMessage('Serie confirmada'),
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#1a6b3c] px-3.5 py-2 text-xs font-bold text-white hover:opacity-90"
                    >
                      <Check size={13} />
                      Confirmar
                    </button>
                  )}

                  {(detail.status === 'active' || detail.status === 'overdue') && (
                    <>
                      <button
                        type="button"
                        onClick={() =>
                          actions.pause.mutate(detail.id, {
                            onSuccess: () =>
                              onActionMessage('Serie pausada', detail.id),
                          })
                        }
                        className="inline-flex items-center gap-1.5 rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333] hover:bg-[#edeeed]"
                      >
                        <Pause size={13} />
                        Pausar
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          actions.end.mutate(detail.id, {
                            onSuccess: () =>
                              onActionMessage('Marcada como baja', detail.id),
                          })
                        }
                        className="inline-flex items-center gap-1.5 rounded-xl bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-800 hover:bg-amber-100"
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
                      onClick={() =>
                        actions.resume.mutate(detail.id, {
                          onSuccess: () => onActionMessage('Serie reactivada'),
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#1a6b3c] px-3.5 py-2 text-xs font-bold text-white hover:opacity-90"
                    >
                      <Play size={13} />
                      Reactivar
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => {
                      setInstallmentTotal(String(detail.installment_total ?? ''));
                      setInstallmentStart(
                        detail.installment_start_date ??
                          detail.first_seen_date ??
                          detail.last_seen_date,
                      );
                      setShowInstallment((v) => !v);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-[#e8f0f8] px-3.5 py-2 text-xs font-semibold text-[#0060ad] hover:bg-[#d9e6f3]"
                  >
                    <CreditCard size={13} />
                    Es un plazo
                  </button>

                  {mergeCandidates.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowMerge((v) => !v)}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-[#f3f4f3] px-3.5 py-2 text-xs font-semibold text-[#303333] hover:bg-[#edeeed]"
                    >
                      <GitMerge size={13} />
                      Fusionar
                    </button>
                  )}

                  {detail.status !== 'rejected' && (
                    <button
                      type="button"
                      onClick={() =>
                        detail.source === 'manual'
                          ? actions.remove.mutate(detail.id, {
                              onSuccess: () => {
                                onActionMessage('Serie manual eliminada');
                                onClose();
                              },
                            })
                          : actions.reject.mutate(detail.id, {
                              onSuccess: () => {
                                onActionMessage('Marcada como no recurrente', detail.id);
                                onClose();
                              },
                            })
                      }
                      className="inline-flex items-center gap-1.5 rounded-xl bg-red-50 px-3.5 py-2 text-xs font-semibold text-red-600 hover:bg-red-100"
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

                {/* Installment inline form */}
                {showInstallment && (
                  <form
                    onSubmit={handleSaveInstallment}
                    className="rounded-xl border border-blue-100 bg-blue-50/40 p-3.5 space-y-2.5"
                  >
                    <p className="text-xs font-bold text-[#0060ad]">
                      Configurar plan a plazos
                    </p>
                    <div className="grid grid-cols-2 gap-2.5">
                      <div>
                        <label className="mb-1 block text-[11px] font-semibold text-[#5d605f]">
                          Total de cuotas
                        </label>
                        <input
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
                        <label className="mb-1 block text-[11px] font-semibold text-[#5d605f]">
                          Desde la fecha
                        </label>
                        {detail.occurrences.length > 0 ? (
                          <select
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
                                ({formatCurrency(occ.amount, occ.currency)})
                              </option>
                            ))}
                          </select>
                        ) : (
                          <input
                            type="date"
                            value={installmentStart}
                            onChange={(e) => setInstallmentStart(e.target.value)}
                            className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2 py-1.5 text-xs"
                          />
                        )}
                      </div>
                    </div>
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setShowInstallment(false)}
                        className="text-xs text-[#5d605f]"
                      >
                        Cancelar
                      </button>
                      <button
                        type="submit"
                        disabled={actions.setInstallment.isPending}
                        className="rounded-lg bg-[#0060ad] px-3 py-1.5 text-xs font-bold text-white"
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
                      value={mergeTargetId}
                      onChange={(e) => setMergeTargetId(e.target.value)}
                      className="w-full rounded-lg border border-[#d0d1d0] bg-white px-2.5 py-2 text-xs"
                    >
                      <option value="">Selecciona la serie destino…</option>
                      {mergeCandidates.map((s) => (
                        <option key={s.id} value={s.id}>
                          {s.display_name} ({formatCurrency(s.amount, s.currency)} ·{' '}
                          {periodicityLabel(s.periodicity)})
                        </option>
                      ))}
                    </select>
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setShowMerge(false)}
                        className="text-xs text-[#5d605f]"
                      >
                        Cancelar
                      </button>
                      <button
                        type="button"
                        disabled={!mergeTargetId || actions.merge.isPending}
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
                    {detail.occurrences.map((occ) => {
                      const approx = convertedLabel(
                        occ.currency,
                        occ.converted_amount,
                        mainCurrency,
                      );
                      return (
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
                                {occ.account_iban ? ` · ${occ.account_iban}` : ''}
                              </span>
                            </p>
                            <p className="mt-0.5 truncate text-xs text-[#5d605f]">
                              {occ.description ?? 'Movimiento'}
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
                                {formatCurrency(occ.amount, occ.currency)}
                              </p>
                              {approx && (
                                <p className="text-[10px] text-[#5d605f]">{approx}</p>
                              )}
                            </div>
                            <button
                              type="button"
                              title="Desvincular movimiento"
                              onClick={() =>
                                actions.unlinkOccurrence.mutate(
                                  {
                                    chargeId: detail.id,
                                    transactionId: occ.transaction_id,
                                  },
                                  {
                                    onSuccess: () =>
                                      onActionMessage('Movimiento desvinculado'),
                                  },
                                )
                              }
                              className="rounded-lg p-1.5 text-[#9ca3af] hover:bg-red-50 hover:text-red-600"
                            >
                              <Unlink size={13} />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
