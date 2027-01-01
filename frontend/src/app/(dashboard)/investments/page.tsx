'use client';

import { useEffect, useRef, useState, type FormEvent } from 'react';
import dynamic from 'next/dynamic';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  Loader2,
  Lock,
  RefreshCw,
  Settings2,
  ShieldCheck,
} from 'lucide-react';
import {
  useDisconnectBroker,
  useInvestmentConnection,
  useIsSyncingInvestments,
  useSyncInvestments,
  useSyncInvestmentsWhenDue,
  useUpdateConnection,
} from '@/hooks/useInvestments';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { ApiError } from '@/lib/api';
import { queries } from '@/lib/queries';
import { preloadCharts } from '@/components/charts';
import { ActivityTab } from '@/components/features/investments/ActivityTab';
import { BrokerDisconnectNotice } from '@/components/features/investments/BrokerDisconnectNotice';
import { ConnectionStatus } from '@/components/features/investments/ConnectionStatus';
import { IncomeTab } from '@/components/features/investments/IncomeTab';
import { OverviewTab } from '@/components/features/investments/OverviewTab';
import { PerformanceTab } from '@/components/features/investments/PerformanceTab';
import { PortfolioTab } from '@/components/features/investments/PortfolioTab';
import {
  validateQueryId,
  validateToken,
} from '@/components/features/investments/format';
import type {
  InvestmentConnectionResponse,
  InvestmentPeriod,
} from '@/types/investments';
import InvestmentsLoading from './loading';

// Most visits need neither of them.
const ConnectWizard = dynamic(
  () =>
    import('@/components/features/investments/ConnectWizard').then((m) => m.ConnectWizard),
  { loading: () => <InvestmentsLoading /> },
);
const ManageConnectionDialog = dynamic(() =>
  import('@/components/features/investments/ManageConnectionDialog').then(
    (m) => m.ManageConnectionDialog,
  ),
);

type InvestmentsTab = 'overview' | 'performance' | 'portfolio' | 'income' | 'activity';

const TABS: { id: InvestmentsTab; label: string }[] = [
  { id: 'overview', label: 'Resumen' },
  { id: 'performance', label: 'Rendimiento' },
  { id: 'portfolio', label: 'Cartera' },
  { id: 'income', label: 'Ingresos y costes' },
  { id: 'activity', label: 'Actividad' },
];

function ErrorWithoutDataView({
  connection,
}: {
  connection: InvestmentConnectionResponse;
}) {
  const { problem } = useAmountText();
  const [token, setToken] = useState('');
  const [queryId, setQueryId] = useState(connection.query_id);
  const [expiresAt, setExpiresAt] = useState(connection.token_expires_at ?? '');
  const [validationError, setValidationError] = useState<string | null>(null);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);

  const updateConnection = useUpdateConnection();
  const disconnectBroker = useDisconnectBroker();

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setValidationError(null);

    const trimmedToken = token.trim();
    const trimmedQueryId = queryId.trim();

    if (trimmedToken) {
      const tokenErr = validateToken(trimmedToken);
      if (tokenErr) {
        setValidationError(tokenErr);
        return;
      }
    }

    const queryErr = validateQueryId(trimmedQueryId);
    if (queryErr) {
      setValidationError(queryErr);
      return;
    }

    const payload: {
      token?: string;
      query_id?: string;
      token_expires_at?: string | null;
    } = {
      query_id: trimmedQueryId,
      token_expires_at: expiresAt || null,
    };
    if (trimmedToken) payload.token = trimmedToken;

    updateConnection.mutate(
      { data: payload, resync: true },
      // Once saved it is not kept here. Until then, the user may have to send it again.
      { onSuccess: () => setToken('') },
    );
  }

  const formError =
    validationError ??
    (updateConnection.isError
      ? updateConnection.error instanceof Error
        ? updateConnection.error.message
        : 'No se pudieron validar las credenciales.'
      : (disconnectBroker.error?.message ?? null));

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-[#303333] sm:text-3xl movil:sr-only">
          Inversiones
        </h1>
        <p className="mt-1 text-sm text-[#5d605f]">
          Tu conexión necesita cambios antes de poder importar el historial.
        </p>
      </div>

      <div
        role="alert"
        className="flex items-start gap-3 rounded-3xl bg-amber-50 p-5 text-sm text-amber-900"
      >
        <AlertCircle size={20} className="mt-0.5 shrink-0 text-amber-600" />
        <div>
          <p className="font-semibold">Error al conectar con Interactive Brokers</p>
          <p className="mt-1 text-amber-800">
            {problem(
              connection.last_error_message ??
                'Revisa tu token y la configuración de la consulta en Client Portal.',
            )}
          </p>
        </div>
      </div>

      <form
        onSubmit={handleSubmit}
        autoComplete="off"
        className="space-y-5 rounded-3xl bg-white p-6 shadow-card sm:p-8"
      >
        <h2 className="text-base font-bold text-[#303333]">
          Actualiza tus datos de acceso
        </h2>

        {formError && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-2xl bg-red-50 px-4 py-3 text-sm text-red-700"
          >
            <AlertCircle size={16} className="mt-0.5 shrink-0" />
            <span>{formError}</span>
          </div>
        )}

        <fieldset
          disabled={updateConnection.isPending}
          className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2"
        >
          <div className="sm:col-span-2">
            <label
              htmlFor="recover-token"
              className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
            >
              Nuevo token Flex
            </label>
            <input
              id="recover-token"
              name="recover-ibkr-token"
              type="password"
              autoComplete="off"
              spellCheck={false}
              inputMode="numeric"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Déjalo vacío si el token sigue siendo válido"
              className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
            />
          </div>

          <div>
            <label
              htmlFor="recover-query-id"
              className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
            >
              ID de consulta
            </label>
            <input
              id="recover-query-id"
              name="recover-query-id"
              type="text"
              autoComplete="off"
              inputMode="numeric"
              required
              value={queryId}
              onChange={(e) => setQueryId(e.target.value)}
              className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
            />
          </div>

          <div>
            <label
              htmlFor="recover-expires-at"
              className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
            >
              Caducidad del token (opcional)
            </label>
            <input
              id="recover-expires-at"
              name="recover-expires-at"
              type="date"
              value={expiresAt}
              onChange={(e) => setExpiresAt(e.target.value)}
              className="mt-1.5 w-full rounded-2xl bg-[#faf9f8] px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/20 focus:bg-white focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
            />
          </div>
        </fieldset>

        <div className="flex items-center gap-2 text-xs text-[#5d605f]">
          <Lock size={14} className="shrink-0 text-[#0060ad]" />
          <span>Es un acceso de solo lectura. Wallo no puede operar ni mover dinero.</span>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
          {!confirmDisconnect ? (
            <button
              type="button"
              onClick={() => setConfirmDisconnect(true)}
              className="text-xs font-semibold text-red-600 hover:text-red-700 transition-colors"
            >
              Desconectar cuenta
            </button>
          ) : (
            <div className="flex flex-wrap items-center gap-2 text-xs text-[#303333]">
              <BrokerDisconnectNotice />
              <button
                type="button"
                onClick={() => disconnectBroker.mutate()}
                disabled={disconnectBroker.isPending}
                className="rounded-full bg-red-600 px-3 py-1 font-semibold text-white hover:bg-red-700"
              >
                Confirmar
              </button>
              <button
                type="button"
                onClick={() => setConfirmDisconnect(false)}
                className="rounded-full bg-[#f3f4f3] px-3 py-1 font-medium text-[#303333]"
              >
                Cancelar
              </button>
            </div>
          )}

          <button
            type="submit"
            disabled={updateConnection.isPending}
            className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-6 py-2.5 text-sm font-semibold text-white hover:opacity-95 disabled:opacity-60 transition-opacity"
          >
            <ShieldCheck size={16} />
            {updateConnection.isPending ? 'Comprobando…' : 'Guardar y reintentar'}
          </button>
        </div>
      </form>
    </div>
  );
}

export default function InvestmentsPage() {
  const { problem } = useAmountText();
  const {
    data: connection,
    isLoading,
    isError,
    refetch,
  } = useInvestmentConnection();
  const syncInvestments = useSyncInvestments();
  const syncWhenDue = useSyncInvestmentsWhenDue();
  const running = useIsSyncingInvestments() || syncInvestments.isPending;

  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<InvestmentsTab>('overview');
  const [period, setPeriod] = useState<InvestmentPeriod>('1y');
  const [showManageDialog, setShowManageDialog] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);

  // The layout has already asked when the app was opened. This is for a tab left open
  // since then. At most once per visit.
  const autoSyncedRef = useRef(false);
  const needsSync = Boolean(
    connection?.last_report_date &&
      connection.needs_sync &&
      connection.sync_status === 'idle',
  );

  useEffect(() => {
    if (needsSync && !autoSyncedRef.current) {
      autoSyncedRef.current = true;
      syncWhenDue('return');
    }
  }, [needsSync, syncWhenDue]);

  const hasData = Boolean(connection?.last_report_date);
  useEffect(() => {
    // Download the charts code while the figures are on their way, not after them.
    if (hasData) preloadCharts();
  }, [hasData]);

  function prefetchTab(tab: InvestmentsTab) {
    const options = {
      overview: () => queryClient.prefetchQuery(queries.investmentOverview(period)),
      performance: () => queryClient.prefetchQuery(queries.investmentPerformance(period)),
      portfolio: () => queryClient.prefetchQuery(queries.investmentPortfolio()),
      income: () => queryClient.prefetchQuery(queries.investmentCashflows()),
      activity: () => queryClient.prefetchQuery(queries.investmentActivity(1, 20)),
    };
    void options[tab]();
  }

  function handleManualSync() {
    setSyncError(null);
    syncInvestments.mutate(undefined, {
      onError: (err) => {
        if (err instanceof ApiError && err.status === 409) return;
        setSyncError(
          err instanceof Error
            ? err.message
            : 'No se pudo iniciar la actualización.',
        );
      },
    });
  }

  if (isLoading) return <InvestmentsLoading />;

  if (isError) {
    return (
      <div className="rounded-3xl bg-white p-10 text-center shadow-card">
        <p className="text-sm text-red-600">
          Error al cargar la sección de inversiones.
        </p>
        <button
          type="button"
          onClick={() => void refetch()}
          className="mt-4 rounded-full bg-[#f3f4f3] px-5 py-2 text-sm font-medium text-[#303333] hover:bg-[#edeeed]"
        >
          Reintentar
        </button>
      </div>
    );
  }

  // 1. No connection → wizard
  if (!connection) {
    return <ConnectWizard />;
  }

  // 2. Error without data → message + recovery form
  if (connection.status === 'error' && !connection.last_report_date) {
    return <ErrorWithoutDataView connection={connection} />;
  }

  // 3. First load (connected, no report date yet, no blocking error)
  if (!connection.last_report_date) {
    return (
      <div className="mx-auto max-w-xl space-y-6">
        <div className="rounded-3xl bg-white p-8 text-center shadow-card sm:p-10">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-[#e8f0f8] text-[#0060ad]">
            <Loader2 size={26} className={running ? 'animate-spin' : ''} />
          </div>
          <h1 className="mt-5 text-xl font-bold text-[#303333]">
            Estamos trayendo tu historial. Puede tardar unos minutos.
          </h1>
          <p className="mt-2 text-sm text-[#5d605f]">
            Interactive Brokers prepara el extracto de los últimos años y Wallo lo irá guardando en cuanto llegue. Esta página se actualizará sola.
          </p>

          {connection.last_error_message && (
            <p className="mt-4 rounded-2xl bg-amber-50 px-4 py-3 text-xs text-amber-800">
              {problem(connection.last_error_message)}
            </p>
          )}

          {syncError && (
            <p role="alert" className="mt-4 text-xs font-medium text-red-600">
              {problem(syncError)}
            </p>
          )}

          <div className="mt-6 flex flex-wrap justify-center gap-2">
            {!running && (
              <button
                type="button"
                onClick={handleManualSync}
                className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-semibold text-white"
              >
                <RefreshCw size={15} />
                Reintentar ahora
              </button>
            )}
            <button
              type="button"
              onClick={() => setShowManageDialog(true)}
              className="inline-flex items-center gap-1.5 rounded-full bg-[#f3f4f3] px-5 py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed]"
            >
              <Settings2 size={15} />
              Gestionar conexión
            </button>
          </div>
        </div>

        {showManageDialog && (
          <ManageConnectionDialog
            connection={connection}
            onClose={() => setShowManageDialog(false)}
          />
        )}
      </div>
    );
  }

  // 4. Connected with data (active or error-with-data) → tabs
  return (
    <div key={connection.id} className="space-y-6 pb-16 movil:pb-0">
      <ConnectionStatus
        connection={connection}
        onSync={handleManualSync}
        onManage={() => setShowManageDialog(true)}
        isSyncing={running}
        syncError={syncError}
      />

      {/* Section tabs */}
      <div
        role="tablist"
        aria-label="Secciones de inversiones"
        className="flex gap-1.5 overflow-x-auto pb-1"
      >
        {TABS.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setActiveTab(tab.id)}
              onPointerEnter={() => prefetchTab(tab.id)}
              onFocus={() => prefetchTab(tab.id)}
              className={`shrink-0 whitespace-nowrap rounded-full px-4 py-2 text-sm font-semibold transition-colors ${
                active
                  ? 'bg-[#0060ad] text-white'
                  : 'bg-[#f3f4f3] text-[#5d605f] hover:bg-[#edeeed] hover:text-[#303333]'
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Active tab panel */}
      {activeTab === 'overview' && (
        <OverviewTab period={period} onPeriodChange={setPeriod} />
      )}
      {activeTab === 'performance' && (
        <PerformanceTab period={period} onPeriodChange={setPeriod} />
      )}
      {activeTab === 'portfolio' && (
        <PortfolioTab emptySections={connection.empty_sections} />
      )}
      {activeTab === 'income' && (
        <IncomeTab emptySections={connection.empty_sections} />
      )}
      {activeTab === 'activity' && (
        <ActivityTab emptySections={connection.empty_sections} />
      )}

      {/* Legal disclaimer */}
      <p className="pt-2 text-center text-xs text-[#5d605f]">
        Información basada en tus datos de Interactive Brokers. No es asesoramiento financiero.
      </p>

      {showManageDialog && (
        <ManageConnectionDialog
          connection={connection}
          onClose={() => setShowManageDialog(false)}
        />
      )}
    </div>
  );
}
