'use client';

import { useState } from 'react';
import { Plus, ChevronDown, ChevronUp } from 'lucide-react';
import { useGoals, useCreateGoal, useUpdateGoal, useDeleteGoal, useAddContribution } from '@/hooks/useGoals';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { GoalSummaryCard } from '@/components/features/goals/GoalSummaryCard';
import { GoalCard } from '@/components/features/goals/GoalCard';
import { GoalEmptyState } from '@/components/features/goals/GoalEmptyState';
import { NewGoalModal } from '@/components/features/goals/NewGoalModal';
import { EditGoalModal } from '@/components/features/goals/EditGoalModal';
import { DeleteGoalDialog } from '@/components/features/goals/DeleteGoalDialog';
import { NEW_GOAL, useGoalChanges } from '@/components/features/goals/goalChanges';
import GoalsLoading from './loading';
import type { GoalCreate, GoalUpdate, SavingsGoal } from '@/types/goals';

const ENGLISH_ERROR_MESSAGES = new Set([
  'Bad Request',
  'Unauthorized',
  'Forbidden',
  'Not Found',
  'Conflict',
  'Unprocessable Entity',
  'Unprocessable Content',
  'Too Many Requests',
  'Internal Server Error',
  'Bad Gateway',
  'Service Unavailable',
  'Gateway Timeout',
  'Goal not found',
]);

function goalErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error) {
    const message = error.message.replace(/^Value error,\s*/i, '').trim();
    if (message && !ENGLISH_ERROR_MESSAGES.has(message)) return message;
  }
  return fallback;
}

interface GoalWindow {
  goal: SavingsGoal;
  error: string | null;
}

/** Leave the window alone if by now it belongs to another goal. */
function ifStillOn(id: string, next: (open: GoalWindow) => GoalWindow | null) {
  return (open: GoalWindow | null) => (open?.goal.id === id ? next(open) : open);
}

export default function GoalsPage() {
  const { sentence } = useAmountText();
  const { data: summary, isLoading, isError, isFetching, refetch } = useGoals();
  const createGoal = useCreateGoal();
  const updateGoal = useUpdateGoal();
  const deleteGoal = useDeleteGoal();
  const addContribution = useAddContribution();

  const { changing, change } = useGoalChanges();
  const isCreating = changing.includes(NEW_GOAL);

  const [creating, setCreating] = useState<{ error: string | null } | null>(null);
  const [editing, setEditing] = useState<GoalWindow | null>(null);
  const [deleting, setDeleting] = useState<GoalWindow | null>(null);
  const [completedExpanded, setCompletedExpanded] = useState(false);
  const [contributionError, setContributionError] = useState<string | null>(null);

  if (isLoading) return <GoalsLoading />;

  const activeGoals = summary?.goals.filter((g) => g.status === 'active') ?? [];
  const completedGoals = summary?.goals.filter((g) => g.status === 'completed') ?? [];
  const hasGoals = (summary?.goals.length ?? 0) > 0;

  function openNewModal() {
    if (!isCreating) setCreating({ error: null });
  }

  function openEditModal(goal: SavingsGoal) {
    if (!changing.includes(goal.id)) setEditing({ goal, error: null });
  }

  function openDeleteModal(goal: SavingsGoal) {
    if (!changing.includes(goal.id)) setDeleting({ goal, error: null });
  }

  function handleCreate(data: GoalCreate) {
    setCreating({ error: null });
    void change(NEW_GOAL, () => createGoal.mutateAsync(data), {
      onSaved: () => setCreating(null),
      onError: (error) => {
        const message = goalErrorMessage(error, 'No se pudo crear el objetivo.');
        setCreating((open) => open && { error: message });
      },
    });
  }

  function handleUpdate(id: string, data: GoalUpdate) {
    setEditing(ifStillOn(id, (open) => ({ ...open, error: null })));
    void change(id, () => updateGoal.mutateAsync({ id, data }), {
      onSaved: () => setEditing(ifStillOn(id, () => null)),
      onError: (error) => {
        const message = goalErrorMessage(error, 'No se pudieron guardar los cambios.');
        setEditing(ifStillOn(id, (open) => ({ ...open, error: message })));
      },
    });
  }

  function handleDelete(id: string) {
    setDeleting(ifStillOn(id, (open) => ({ ...open, error: null })));
    void change(id, () => deleteGoal.mutateAsync(id), {
      onSaved: () => setDeleting(ifStillOn(id, () => null)),
      onError: (error) => {
        const message = goalErrorMessage(error, 'No se pudo eliminar el objetivo.');
        setDeleting(ifStillOn(id, (open) => ({ ...open, error: message })));
      },
    });
  }

  function handleContribute(id: string, amount: number, note: string | null) {
    setContributionError(null);
    void change(id, () => addContribution.mutateAsync({ id, data: { amount, note } }), {
      onError: (error) =>
        setContributionError(
          error instanceof Error ? error.message : 'No se pudo reservar el dinero.',
        ),
    });
  }

  return (
    <div className="space-y-6 pb-32">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold text-[#303333]">Objetivos de ahorro</h1>
        <button
          onClick={openNewModal}
          aria-disabled={isCreating}
          className="flex items-center gap-2 rounded-full bg-[#0060ad] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#0052a3] aria-disabled:opacity-50 transition-colors"
        >
          <Plus size={16} />
          {isCreating ? 'Creando...' : 'Nuevo objetivo'}
        </button>
      </div>

      {contributionError && (
        <div className="rounded-xl border border-orange-200 bg-orange-50 px-4 py-3 text-sm font-medium text-orange-700">
          {sentence(contributionError)}
        </div>
      )}

      {isError ? (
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
      ) : !hasGoals ? (
        <GoalEmptyState onCreateClick={openNewModal} isCreating={isCreating} />
      ) : (
        <>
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
                    onEdit={openEditModal}
                    onDelete={openDeleteModal}
                    isChanging={changing.includes(goal.id)}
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
                      onEdit={openEditModal}
                      onDelete={openDeleteModal}
                      isChanging={changing.includes(goal.id)}
                    />
                  ))}
                </div>
              )}
            </section>
          )}
        </>
      )}

      {creating && (
        <NewGoalModal
          onSubmit={handleCreate}
          onCancel={() => setCreating(null)}
          isLoading={isCreating}
          error={creating.error && sentence(creating.error)}
        />
      )}
      {editing && (
        <EditGoalModal
          key={editing.goal.id}
          goal={editing.goal}
          onSubmit={handleUpdate}
          onMarkCompleted={(id) => handleUpdate(id, { status: 'completed' })}
          onCancel={() => setEditing(null)}
          isLoading={changing.includes(editing.goal.id)}
          error={editing.error && sentence(editing.error)}
        />
      )}
      {deleting && (
        <DeleteGoalDialog
          key={deleting.goal.id}
          goal={deleting.goal}
          onConfirm={() => handleDelete(deleting.goal.id)}
          onCancel={() => setDeleting(null)}
          isLoading={changing.includes(deleting.goal.id)}
          error={deleting.error && sentence(deleting.error)}
        />
      )}
    </div>
  );
}
