'use client';

import { useState } from 'react';
import { ChevronLeft, ChevronRight, Plus, Pencil } from 'lucide-react';
import { HeaderAction } from '@/components/features/mobile/MobileHeader';
import {
  useBudgetSummary,
  useCopyPreviousBudgets,
  useCopySource,
} from '@/hooks/useBudgets';
import { BudgetSummaryCard } from '@/components/features/budgets/BudgetSummaryCard';
import { BudgetCategoryCard } from '@/components/features/budgets/BudgetCategoryCard';
import { CopyBudgetBanner } from '@/components/features/budgets/CopyBudgetBanner';
import { NewBudgetModal } from '@/components/features/budgets/NewBudgetModal';
import { PhoneBudgets, PhoneBudgetSummary } from '@/components/features/budgets/PhoneBudgets';
import { PendingNotice } from '@/components/features/PendingNotice';
import { UnconvertedNotice } from '@/components/features/UnconvertedNotice';
import { UpdatingArea } from '@/components/features/UpdatingArea';
import { EditBudgetsModal } from '@/components/features/budgets/EditBudgetsModal';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useSheetSteps } from '@/hooks/useSheetSteps';

const MONTH_NAMES = [
  'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
  'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre',
];

type BudgetWindow = 'new-budget' | 'edit-budgets';

function Skeleton({ className }: { className?: string }) {
  return <div className={`animate-pulse rounded-lg bg-gray-200 ${className ?? ''}`} />;
}

function BudgetSkeleton() {
  return (
    <div className="space-y-6 movil:space-y-3.5">
      <Skeleton className="h-36 w-full" />
      <div className="space-y-3">
        {[1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-20 w-full" />)}
      </div>
    </div>
  );
}

export default function BudgetsPage() {
  const { problem } = useAmountText();
  const isPhone = useIsPhone();
  const today = new Date();
  const [month, setMonth] = useState(today.getMonth() + 1);
  const [year, setYear] = useState(today.getFullYear());
  // On a phone each window is one more step, so that going back closes only the window.
  const { entry, openSheet, closeSheet } = useSheetSteps('/budgets');
  const [computerWindow, setComputerWindow] = useState<BudgetWindow | null>(null);
  const openedWindow = entry.sheet ?? computerWindow;
  const [dismissedCopy, setDismissedCopy] = useState(false);

  const { data, isLoading, isError, isPlaceholderData, refetch } = useBudgetSummary(month, year);

  // Find the most recent previous month with budgets (up to 6 months back)
  const currentIsEmpty =
    !isLoading && !isError && !isPlaceholderData && (data?.budgets.length ?? 0) === 0;
  const { data: copySource } = useCopySource(month, year, currentIsEmpty);

  const showCopyBanner = currentIsEmpty && !dismissedCopy && !!copySource;

  const copyMutation = useCopyPreviousBudgets();
  const [copyError, setCopyError] = useState('');

  function prevMonthNav() {
    if (month === 1) { setMonth(12); setYear((y) => y - 1); }
    else setMonth((m) => m - 1);
    setDismissedCopy(false);
    setCopyError('');
  }

  function nextMonthNav() {
    if (month === 12) { setMonth(1); setYear((y) => y + 1); }
    else setMonth((m) => m + 1);
    setDismissedCopy(false);
    setCopyError('');
  }

  async function handleCopy() {
    setCopyError('');
    try {
      await copyMutation.mutateAsync({ month, year });
    } catch (err: unknown) {
      setCopyError(err instanceof Error ? err.message : 'Error al copiar los presupuestos.');
    }
  }

  function openWindow(opened: BudgetWindow) {
    if (isPhone) openSheet(opened);
    else setComputerWindow(opened);
  }

  function closeWindow() {
    setComputerWindow(null);
    if (entry.sheet) closeSheet();
  }

  const usedCategoryIds = new Set(data?.budgets.map((b) => b.category_id) ?? []);

  return (
    <div className="space-y-6 movil:space-y-3">
      {/* Header */}
      {data && (data.budgets.length > 0 || showCopyBanner) && (
        <HeaderAction
          label="Nuevo presupuesto"
          icon={Plus}
          onClick={() => openWindow('new-budget')}
          disabled={isPlaceholderData}
        />
      )}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="movil:sr-only">
          <p className="text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
            Resumen Mensual
          </p>
          <h1 className="mt-0.5 text-3xl font-extrabold tracking-tight text-[#303333]">
            Presupuestos
          </h1>
        </div>

        {/* Month selector */}
        <div className="flex shrink-0 items-center gap-2 rounded-full border border-[#e8e9e8] bg-white px-3 py-2 shadow-sm movil:w-full movil:justify-between movil:border-transparent movil:bg-transparent movil:p-0 movil:shadow-none">
          <button
            type="button"
            aria-label="Mes anterior"
            onClick={prevMonthNav}
            className="flex h-7 w-7 movil:h-11 movil:w-11 items-center justify-center rounded-full text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            <ChevronLeft size={16} aria-hidden="true" />
          </button>
          <span className="min-w-[130px] text-center text-sm font-semibold text-[#303333] movil:text-base movil:font-bold">
            {MONTH_NAMES[month - 1]} {year}
          </span>
          <button
            type="button"
            aria-label="Mes siguiente"
            onClick={nextMonthNav}
            className="flex h-7 w-7 movil:h-11 movil:w-11 items-center justify-center rounded-full text-[#5d605f] hover:bg-[#f3f4f3] transition-colors"
          >
            <ChevronRight size={16} aria-hidden="true" />
          </button>
        </div>
      </div>

      {/* Error */}
      {isError && (
        <div className="rounded-2xl bg-white px-6 py-8 text-center shadow-card-md">
          <p className="text-sm font-medium text-red-600">
            No se pudieron cargar los presupuestos.
          </p>
          <button
            onClick={() => refetch()}
            className="mt-3 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all movil:min-h-11"
          >
            Reintentar
          </button>
        </div>
      )}

      {/* Loading */}
      {isLoading && !isError && <BudgetSkeleton />}

      {/* Content */}
      {!isLoading && !isError && data && (
        <UpdatingArea updating={isPlaceholderData}>
          <div className="space-y-6 movil:space-y-3.5">
            <UnconvertedNotice currencies={data.unconverted_currencies} />

            {/* Resumen global */}
            {data.budgets.length > 0 &&
              (isPhone ? <PhoneBudgetSummary data={data} /> : <BudgetSummaryCard data={data} />)}
            <PendingNotice count={data.pending_count} />

            {/* Banner copiar mes anterior */}
            {showCopyBanner && copySource && (
              <CopyBudgetBanner
                month={month}
                copySource={copySource}
                isCopying={copyMutation.isPending}
                onCopy={handleCopy}
                onDismiss={() => setDismissedCopy(true)}
              />
            )}
            {copyError && (
              <p className="rounded-xl bg-red-50 px-4 py-3 text-sm font-medium text-red-600">
                {problem(copyError)}
              </p>
            )}

            {/* Lista de categorías */}
            <div>
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3 movil:mb-0">
                <h2 className="text-base font-extrabold text-[#303333] movil:sr-only">Categorías</h2>
                {!isPhone && (data.budgets.length > 0 || showCopyBanner) && (
                  <div className="flex items-center gap-2">
                    {data.budgets.length > 0 && (
                      <button
                        onClick={() => openWindow('edit-budgets')}
                        disabled={isPlaceholderData}
                        aria-label="Editar presupuestos"
                        className="flex items-center gap-1.5 rounded-full border border-[#e8e9e8] bg-white px-3 py-2.5 text-sm font-semibold text-[#303333] shadow-sm transition-colors hover:bg-[#f3f4f3] sm:px-4"
                      >
                        <Pencil size={15} />
                        <span>Editar<span className="hidden sm:inline"> presupuestos</span></span>
                      </button>
                    )}
                    <button
                      onClick={() => openWindow('new-budget')}
                      disabled={isPlaceholderData}
                      aria-label="Nuevo presupuesto"
                      className="flex items-center gap-1.5 rounded-full bg-[#0060ad] px-3 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-[#0052a3] sm:px-4"
                    >
                      <Plus size={16} />
                      <span>Nuevo<span className="hidden sm:inline"> presupuesto</span></span>
                    </button>
                  </div>
                )}
              </div>

              {data.budgets.length === 0 && !showCopyBanner ? (
                <div className="rounded-2xl bg-white px-6 py-14 text-center shadow-card">
                  <p className="text-sm text-[#5d605f]">
                    No tienes presupuestos para este mes.
                  </p>
                  <button
                    onClick={() => openWindow('new-budget')}
                    className="mt-4 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-[#0060ad] to-[#68abff] px-5 py-2.5 text-sm font-bold text-white hover:opacity-90 transition-all movil:min-h-11"
                  >
                    <Plus size={14} />
                    Crear tu primer presupuesto
                  </button>
                </div>
              ) : isPhone ? (
                data.budgets.length > 0 && (
                  <PhoneBudgets
                    budgets={data.budgets}
                    isDisabled={isPlaceholderData}
                    onEdit={() => openWindow('edit-budgets')}
                  />
                )
              ) : (
                <div className="space-y-3">
                  {data.budgets.map((b) => (
                    <BudgetCategoryCard key={b.id} budget={b} />
                  ))}
                </div>
              )}
            </div>
          </div>
        </UpdatingArea>
      )}

      {/* Modales */}
      {openedWindow === 'new-budget' && (
        <NewBudgetModal
          month={month}
          year={year}
          usedCategoryIds={usedCategoryIds}
          onClose={closeWindow}
        />
      )}
      {openedWindow === 'edit-budgets' && data && !isPlaceholderData && (
        <EditBudgetsModal
          budgets={data.budgets}
          onClose={closeWindow}
        />
      )}
    </div>
  );
}
