'use client';

import { useState } from 'react';
import { Plus, ChevronDown, ChevronUp } from 'lucide-react';
import { HeaderAction } from '@/components/features/mobile/MobileHeader';
import { useGoals, useCreateGoal, useUpdateGoal, useDeleteGoal, useAddContribution } from '@/hooks/useGoals';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { GoalSummaryCard } from '@/components/features/goals/GoalSummaryCard';
import { GoalCard } from '@/components/features/goals/GoalCard';
import { GoalEmptyState } from '@/components/features/goals/GoalEmptyState';
import { NewGoalModal } from '@/components/features/goals/NewGoalModal';
import { EditGoalModal } from '@/components/features/goals/EditGoalModal';
import { DeleteGoalDialog } from '@/components/features/goals/DeleteGoalDialog';
import GoalsLoading from './loading';
import type { GoalCreate, GoalUpdate, SavingsGoal } from '@/types/goals';

export default function GoalsPage() {
  const { sentence } = useAmountText();
  const { data: summary, isLoading, isError, isFetching, refetch } = useGoals();
  const createGoal = useCreateGoal();
  const updateGoal = useUpdateGoal();
  const deleteGoal = useDeleteGoal();
  const addContribution = useAddContribution();

  const [showNewModal, setShowNewModal] = useState(false);
  const [editingGoal, setEditingGoal] = useState<SavingsGoal | null>(null);
  const [deletingGoal, setDeletingGoal] = useState<SavingsGoal | null>(null);
  const [completedExpanded, setCompletedExpanded] = useState(false);
  const [contributionError, setContributionError] = useState<string | null>(null);

  if (isLoading) return <GoalsLoading />;

  if (isError) {
    return (
      <div className="rounded-2xl bg-white px-6 py-8 text-center shadow-card-md">
        <p role="alert" className="text-sm font-medium text-red-600">
          No se pudieron cargar los objetivos.
        </p>
        <button
          type="button"
          onClick={() => void refetch()}
          disabled={isFetching}
          className="mt-3 rounded-full bg-[#0060ad] px-5 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-[#0052a3] disabled:opacity-60"
        >
          {isFetching ? 'Reintentando…' : 'Reintentar'}
        </button>
      </div>
    );
  }

  const activeGoals = summary?.goals.filter((g) => g.status === 'active') ?? [];
  const completedGoals = summary?.goals.filter((g) => g.status === 'completed') ?? [];
  const hasGoals = (summary?.goals.length ?? 0) > 0;

  // Each window starts without what failed in the one before.
  function openNew() {
    createGoal.reset();
    setShowNewModal(true);
  }

  function openEdit(goal: SavingsGoal) {
    updateGoal.reset();
    setEditingGoal(goal);
  }

  function openDelete(goal: SavingsGoal) {
    deleteGoal.reset();
    setDeletingGoal(goal);
  }

  function handleCreate(data: GoalCreate) {
    createGoal.mutate(data, { onSuccess: () => setShowNewModal(false) });
  }

  function handleUpdate(id: string, data: GoalUpdate) {
    updateGoal.mutate({ id, data }, { onSuccess: () => setEditingGoal(null) });
  }

  function handleMarkCompleted(id: string) {
    updateGoal.mutate(
      { id, data: { status: 'completed' } },
      { onSuccess: () => setEditingGoal(null) },
    );
  }

  function handleDelete() {
    if (!deletingGoal) return;
    deleteGoal.mutate(deletingGoal.id, { onSuccess: () => setDeletingGoal(null) });
  }

  function handleContribute(
    id: string,
    amount: number,
    note: string | null,
    onSaved: () => void,
  ) {
    setContributionError(null);
    addContribution.mutate(
      { id, data: { amount, note } },
      {
        onSuccess: onSaved,
        onError: (error) => {
          setContributionError(
            error instanceof Error ? error.message : 'No se pudo reservar el dinero.',
          );
        },
      },
    );
  }

  return (
    <div className="space-y-6 pb-32 movil:pb-0">
      <HeaderAction label="Nuevo objetivo" icon={Plus} onClick={openNew} />
      <div className="flex items-center justify-between movil:contents">
        <h1 className="text-2xl font-bold text-[#303333] movil:sr-only">Objetivos de ahorro</h1>
        <button
          onClick={openNew}
          className="flex items-center gap-2 rounded-full bg-[#0060ad] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#0052a3] transition-colors movil:hidden"
        >
          <Plus size={16} />
          Nuevo objetivo
        </button>
      </div>

      {!hasGoals ? (
        <GoalEmptyState onCreateClick={openNew} />
      ) : (
        <>
          {contributionError && (
            <div className="rounded-xl border border-orange-200 bg-orange-50 px-4 py-3 text-sm font-medium text-orange-700">
              {sentence(contributionError)}
            </div>
          )}

          {summary && (
            <GoalSummaryCard
              summary={summary}
              completedExpanded={completedExpanded}
              onToggleCompleted={() => setCompletedExpanded((p) => !p)}
            />
          )}

          {activeGoals.length > 0 && (
            <section>
              <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-[#9ca3af]">
                Objetivos activos
              </h2>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                {activeGoals.map((goal) => (
                  <GoalCard
                    key={goal.id}
                    goal={goal}
                    onContribute={handleContribute}
                    onEdit={openEdit}
                    onDelete={openDelete}
                    isContributing={addContribution.isPending}
                  />
                ))}
              </div>
            </section>
          )}

          {completedGoals.length > 0 && (
            <section>
              <button
                onClick={() => setCompletedExpanded((p) => !p)}
                className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-[#9ca3af] hover:text-[#5d605f] transition-colors"
              >
                Completados ({completedGoals.length})
                {completedExpanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              </button>
              {completedExpanded && (
                <div className="grid grid-cols-1 gap-4 opacity-75 md:grid-cols-2 lg:grid-cols-3">
                  {completedGoals.map((goal) => (
                    <GoalCard
                      key={goal.id}
                      goal={goal}
                      onContribute={handleContribute}
                      onEdit={openEdit}
                      onDelete={openDelete}
                    />
                  ))}
                </div>
              )}
            </section>
          )}
        </>
      )}

      {showNewModal && (
        <NewGoalModal
          onSubmit={handleCreate}
          onCancel={() => setShowNewModal(false)}
          isLoading={createGoal.isPending}
          error={createGoal.error?.message}
        />
      )}
      {editingGoal && (
        <EditGoalModal
          goal={editingGoal}
          onSubmit={handleUpdate}
          onMarkCompleted={handleMarkCompleted}
          onCancel={() => setEditingGoal(null)}
          isLoading={updateGoal.isPending}
          error={updateGoal.error?.message}
        />
      )}
      {deletingGoal && (
        <DeleteGoalDialog
          goal={deletingGoal}
          onConfirm={handleDelete}
          onCancel={() => setDeletingGoal(null)}
          isLoading={deleteGoal.isPending}
          error={deleteGoal.error?.message}
        />
      )}
    </div>
  );
}
