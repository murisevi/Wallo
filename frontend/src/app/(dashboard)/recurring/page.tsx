'use client';

import { Suspense, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import {
  Calendar,
  ChevronDown,
  ChevronUp,
  List,
  Plus,
  RefreshCw,
  RotateCcw,
  Sparkles,
  X,
} from 'lucide-react';
import { HeaderAction } from '@/components/features/mobile/MobileHeader';
import { useAuth } from '@/providers/auth-provider';
import { useDashboard } from '@/hooks/useDashboard';
import {
  useRecurringChargeActions,
  useRecurringColdStartHints,
  useRecurringList,
} from '@/hooks/useRecurringCharges';
import { RecurringCalendar } from '@/components/features/recurring/RecurringCalendar';
import {
  RecurringCreateModal,
  type RecurringCreateInitialValues,
} from '@/components/features/recurring/RecurringCreateModal';
import { RecurringDetailDrawer } from '@/components/features/recurring/RecurringDetailDrawer';
import { RecurringList } from '@/components/features/recurring/RecurringList';
import { RecurringReviewQueue } from '@/components/features/recurring/RecurringReviewQueue';
import { RecurringSummaryCards } from '@/components/features/recurring/RecurringSummaryCards';
import { Amount } from '@/components/features/amounts';
import { formatDate, parseLocalDate } from '@/lib/format';
import { reactivatedMessage, signalLabel, suggestNextDate } from '@/lib/recurring';
import RecurringLoading from './loading';

type TabKey = 'active' | 'suggested' | 'archive';
type ViewMode = 'list' | 'calendar';

interface ToastState {
  message: string;
  isError?: boolean;
  undoChargeId?: string;
}

function parseTab(raw: string | null): TabKey {
  if (raw === 'suggested' || raw === 'archive') return raw;
  return 'active';
}

function RecurringContent() {
  const { user } = useAuth();
  const searchParams = useSearchParams();
  const urlTab = parseTab(searchParams.get('tab'));
  const urlId = searchParams.get('id');
  const urlKey = `${urlTab}|${urlId ?? ''}`;

  const [lastUrlKey, setLastUrlKey] = useState(urlKey);
  const [tab, setTab] = useState<TabKey>(urlTab);
  const [selectedId, setSelectedId] = useState<string | null>(urlId);
  if (lastUrlKey !== urlKey) {
    setLastUrlKey(urlKey);
    setTab(urlTab);
    if (urlId) setSelectedId(urlId);
  }

  const [viewMode, setViewMode] = useState<ViewMode>('list');
  const [showCreate, setShowCreate] = useState(false);
  const [createInitial, setCreateInitial] = useState<
    RecurringCreateInitialValues | undefined
  >(undefined);
  const [hintsOpen, setHintsOpen] = useState(false);
  const [toast, setToast] = useState<ToastState | null>(null);

  const { data, isLoading, isError, refetch } = useRecurringList({
    include_ended: true,
  });
  const { data: coldStartHints } = useRecurringColdStartHints(tab === 'suggested');
  const { data: dashboard } = useDashboard();
  const actions = useRecurringChargeActions();

  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(timer);
  }, [toast]);

  function notify(message: string, undoChargeId?: string) {
    setToast({ message, undoChargeId });
  }

  const onError = (err: Error) =>
    setToast({ message: err.message || 'No se pudo guardar el cambio.', isError: true });

  function openCreate() {
    setCreateInitial(undefined);
    setShowCreate(true);
  }

  function handleUndo() {
    if (!toast?.undoChargeId) return;
    const id = toast.undoChargeId;
    setToast(null);
    actions.resume.mutate(id, {
      onSuccess: () => notify('Acción deshecha'),
      onError,
    });
  }

  if (isLoading) return <RecurringLoading />;

  if (isError || !data) {
    return (
      <div className="rounded-2xl bg-white px-8 py-12 text-center shadow-card-md">
        <p className="text-sm font-medium text-red-600">
          No se pudieron cargar tus pagos y cobros recurrentes.
        </p>
        <button
          type="button"
          onClick={() => refetch()}
          className="mt-4 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90"
        >
          <RefreshCw size={14} />
          Reintentar
        </button>
      </div>
    );
  }

  const mainCurrency = data.summary.currency || user?.currency || 'EUR';
  const activeItems = data.items.filter(
    (c) => c.status === 'active' || c.status === 'overdue',
  );
  const suggestedItems = data.items.filter((c) => c.status === 'suggested');
  const archiveItems = data.items.filter(
    (c) =>
      c.status === 'paused' ||
      c.status === 'ended' ||
      c.status === 'rejected' ||
      c.status === 'suspended',
  );

  // 6 seconds to undo
  const notice = toast && (
    <div
      role={toast.isError ? 'alert' : 'status'}
      className={`fixed bottom-6 left-6 right-6 z-50 flex items-center gap-3 rounded-2xl px-5 py-3.5 text-sm font-medium text-white shadow-lg sm:left-auto ${
        toast.isError ? 'bg-red-700' : 'bg-[#1a3a1a]'
      }`}
    >
      <span>{toast.message}</span>
      {toast.undoChargeId && (
        <button
          type="button"
          onClick={handleUndo}
          className="inline-flex items-center gap-1 rounded-lg bg-white/15 px-2.5 py-1 text-xs font-bold text-white hover:bg-white/25"
        >
          <RotateCcw size={12} />
          Deshacer
        </button>
      )}
      <button
        type="button"
        onClick={() => setToast(null)}
        aria-label="Cerrar aviso"
        className="opacity-70 hover:opacity-100"
      >
        <X size={14} />
      </button>
    </div>
  );

  return (
    <div className="space-y-6 pb-16 movil:pb-0">
      {/* Header */}
      <HeaderAction label="Añadir recurrente" icon={Plus} onClick={openCreate} />
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between movil:contents">
        <div className="movil:sr-only">
          <h1 className="text-3xl font-extrabold tracking-tight text-[#303333]">
            Pagos y cobros recurrentes
          </h1>
          <p className="mt-1 text-sm text-[#5d605f]">
            Suscripciones, suministros, alquileres, plazos e ingresos periódicos bajo control.
          </p>
        </div>

        <button
          type="button"
          onClick={openCreate}
          className="inline-flex items-center justify-center gap-2 self-start rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white shadow-sm transition-opacity hover:opacity-90 movil:hidden"
        >
          <Plus size={16} />
          Añadir recurrente
        </button>
      </div>

      {/* KPI Summary Cards */}
      <RecurringSummaryCards
        summary={data.summary}
        availableBalance={dashboard?.available_balance ?? null}
      />

      {/* Tabs + View switcher */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="inline-flex flex-wrap gap-1 rounded-2xl bg-white p-1.5 shadow-card self-start">
          <button
            type="button"
            onClick={() => setTab('active')}
            className={`rounded-xl px-4 py-2 text-xs font-bold transition-all ${
              tab === 'active'
                ? 'bg-[#0060ad] text-white shadow-sm'
                : 'text-[#5d605f] hover:text-[#303333]'
            }`}
          >
            Activos ({activeItems.length})
          </button>
          <button
            type="button"
            onClick={() => setTab('suggested')}
            className={`inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-bold transition-all ${
              tab === 'suggested'
                ? 'bg-[#0060ad] text-white shadow-sm'
                : 'text-[#5d605f] hover:text-[#303333]'
            }`}
          >
            Por revisar
            {suggestedItems.length > 0 && (
              <span
                className={`rounded-full px-1.5 py-0.5 text-[10px] font-extrabold ${
                  tab === 'suggested'
                    ? 'bg-white/20 text-white'
                    : 'bg-amber-100 text-amber-800'
                }`}
              >
                {suggestedItems.length}
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={() => setTab('archive')}
            className={`rounded-xl px-4 py-2 text-xs font-bold transition-all ${
              tab === 'archive'
                ? 'bg-[#0060ad] text-white shadow-sm'
                : 'text-[#5d605f] hover:text-[#303333]'
            }`}
          >
            Archivo ({archiveItems.length})
          </button>
        </div>

        {tab === 'active' && (
          <div className="inline-flex rounded-xl bg-white p-1 shadow-card self-start">
            <button
              type="button"
              onClick={() => setViewMode('list')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition-all ${
                viewMode === 'list'
                  ? 'bg-[#e8f0f8] text-[#0060ad]'
                  : 'text-[#5d605f] hover:text-[#303333]'
              }`}
            >
              <List size={14} />
              Lista
            </button>
            <button
              type="button"
              onClick={() => setViewMode('calendar')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition-all ${
                viewMode === 'calendar'
                  ? 'bg-[#e8f0f8] text-[#0060ad]'
                  : 'text-[#5d605f] hover:text-[#303333]'
              }`}
            >
              <Calendar size={14} />
              Calendario
            </button>
          </div>
        )}
      </div>

      {/* Tab Content */}
      {tab === 'active' &&
        (viewMode === 'list' ? (
          <RecurringList
            items={activeItems}
            mainCurrency={mainCurrency}
            mode="active"
            onSelect={(charge) => setSelectedId(charge.id)}
          />
        ) : (
          <RecurringCalendar
            items={activeItems}
            mainCurrency={mainCurrency}
            onSelect={(charge) => setSelectedId(charge.id)}
          />
        ))}

      {tab === 'suggested' && (
        <div className="space-y-6">
          <RecurringReviewQueue
            items={suggestedItems}
            mainCurrency={mainCurrency}
            isBusy={actions.confirm.isPending || actions.reject.isPending}
            onConfirm={(charge) =>
              actions.confirm.mutate(charge.id, {
                onSuccess: () => notify(`«${charge.display_name}» confirmado`),
                onError,
              })
            }
            onReject={(charge) =>
              actions.reject.mutate(charge.id, {
                onSuccess: () =>
                  notify(`«${charge.display_name}» descartado`, charge.id),
                onError,
              })
            }
            onInspect={(charge) => setSelectedId(charge.id)}
          />

          {/* Optional collapsible section for 1-occurrence hard banking signals */}
          {coldStartHints && coldStartHints.length > 0 && (
            <section className="rounded-2xl bg-white shadow-card-md overflow-hidden">
              <button
                type="button"
                onClick={() => setHintsOpen((open) => !open)}
                aria-expanded={hintsOpen}
                className="flex w-full items-center justify-between gap-3 px-5 py-4 text-left transition-colors hover:bg-[#faf9f8]"
              >
                <div className="flex items-center gap-2.5">
                  <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#e8f0f8] text-[#0060ad]">
                    <Sparkles size={15} />
                  </div>
                  <div>
                    <p className="text-sm font-bold text-[#303333]">
                      Detectados por tipo de operación (1 solo movimiento)
                    </p>
                    <p className="text-xs text-[#5d605f]">
                      {coldStartHints.length}{' '}
                      {coldStartHints.length === 1
                        ? 'sugerencia con señal bancaria directa'
                        : 'sugerencias con señal bancaria directa'}
                    </p>
                  </div>
                </div>
                {hintsOpen ? (
                  <ChevronUp size={16} className="text-[#5d605f]" />
                ) : (
                  <ChevronDown size={16} className="text-[#5d605f]" />
                )}
              </button>

              {hintsOpen && (
                <div className="divide-y divide-[#f3f4f3] border-t border-[#f3f4f3]">
                  {coldStartHints.map((hint) => {
                    const isCredit = hint.direction === 'CRDT';
                    return (
                      <div
                        key={hint.txn_id}
                        className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-bold text-[#303333]">
                              {hint.display_name}
                            </span>
                            <span className="rounded-md bg-[#e8f0f8] px-2 py-0.5 text-[10px] font-semibold text-[#0060ad]">
                              {signalLabel(hint.reason)}
                            </span>
                          </div>
                          <p className="mt-1 text-xs text-[#5d605f]">
                            {formatDate(parseLocalDate(hint.date), {
                              day: 'numeric',
                              month: 'short',
                              year: 'numeric',
                            })}
                            {' · '}
                            {hint.bank_name}
                          </p>
                        </div>

                        <div className="flex flex-wrap items-center gap-2 sm:justify-end">
                          <span
                            className={`mr-2 text-sm font-extrabold tabular-nums ${
                              isCredit ? 'text-[#1a6b3c]' : 'text-[#303333]'
                            }`}
                          >
                            {isCredit ? '+' : ''}
                            <Amount value={hint.amount} currency={hint.currency} />
                          </span>
                          <button
                            type="button"
                            onClick={() => {
                              setCreateInitial({
                                display_name: hint.display_name,
                                amount: hint.amount,
                                currency: hint.currency,
                                direction: hint.direction,
                                periodicity: 'MONTHLY',
                                next_predicted_date: suggestNextDate(
                                  hint.date,
                                  'MONTHLY',
                                ),
                                account_id: hint.account_id,
                                seed_transaction_id: hint.txn_id,
                              });
                              setShowCreate(true);
                            }}
                            className="rounded-xl bg-[#1a6b3c] px-3.5 py-1.5 text-xs font-bold text-white hover:opacity-90"
                          >
                            Seguir como recurrente
                          </button>
                          <button
                            type="button"
                            disabled={actions.dismissColdStartHint.isPending}
                            onClick={() =>
                              actions.dismissColdStartHint.mutate(hint.txn_id, {
                                onSuccess: () =>
                                  notify(`Sugerencia «${hint.display_name}» ignorada`),
                                onError,
                              })
                            }
                            className="rounded-xl bg-[#f3f4f3] px-3 py-1.5 text-xs font-semibold text-[#5d605f] hover:bg-[#edeeed] disabled:opacity-50"
                          >
                            Ignorar
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}
        </div>
      )}

      {tab === 'archive' && (
        <RecurringList
          items={archiveItems}
          mainCurrency={mainCurrency}
          mode="archive"
          onSelect={(charge) => setSelectedId(charge.id)}
          isResuming={actions.resume.isPending}
          onResume={(charge) =>
            actions.resume.mutate(charge.id, {
              onSuccess: (updated) => notify(reactivatedMessage(updated)),
              onError,
            })
          }
        />
      )}

      {/* Detail Drawer */}
      {selectedId && (
        <RecurringDetailDrawer
          key={selectedId}
          chargeId={selectedId}
          mainCurrency={mainCurrency}
          allSeries={data.items}
          onClose={() => setSelectedId(null)}
          onActionMessage={notify}
        >
          {notice}
        </RecurringDetailDrawer>
      )}

      {/* Manual Create Modal */}
      {showCreate && (
        <RecurringCreateModal
          defaultCurrency={mainCurrency}
          initialValues={createInitial}
          onClose={() => {
            setShowCreate(false);
            setCreateInitial(undefined);
          }}
          onCreated={(msg) => notify(msg)}
        />
      )}

      {!selectedId && notice}
    </div>
  );
}

export default function RecurringPage() {
  return (
    <Suspense fallback={<RecurringLoading />}>
      <RecurringContent />
    </Suspense>
  );
}
