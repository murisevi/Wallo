'use client';

import { useRef, useState } from 'react';
import { Plus, ChevronDown, ChevronUp } from 'lucide-react';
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

export default function GoalsPage() {
  const { sentence } = useAmountText();
  const { data: summary, isLoading, isError, isFetching, refetch } = useGoals();
  const createGoal = useCreateGoal();
  const updateGoal = useUpdateGoal();
  const deleteGoal = useDeleteGoal();
  const addContribution = useAddContribution();

  const nextSessionIdRef = useRef(0);

  const [newModalSession, setNewModalSession] = useState<number | null>(null);
  const newModalSessionRef = useRef<number | null>(null);
  const submittingNewSessionRef = useRef<number | null>(null);
  const [pendingNewSession, setPendingNewSession] = useState<number | null>(null);
  const [createError, setCreateError] = useState<string | null>(null);

  const [editingModal, setEditingModal] = useState<{ session: number; goal: SavingsGoal } | null>(null);
  const editSessionRef = useRef<number | null>(null);
  const submittingEditSessionRef = useRef<number | null>(null);
  const [pendingEditSession, setPendingEditSession] = useState<number | null>(null);
  const [editError, setEditError] = useState<string | null>(null);

  const [deletingModal, setDeletingModal] = useState<{ session: number; goal: SavingsGoal } | null>(null);
  const deleteSessionRef = useRef<number | null>(null);
  const submittingDeleteSessionRef = useRef<number | null>(null);
  const [pendingDeleteSession, setPendingDeleteSession] = useState<number | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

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

  function openNewModal() {
    const session = ++nextSessionIdRef.current;
    newModalSessionRef.current = session;
    setNewModalSession(session);
    setCreateError(null);
  }

  function closeNewModal() {
    newModalSessionRef.current = null;
    setNewModalSession(null);
    setCreateError(null);
  }

  function openEditModal(goal: SavingsGoal) {
    const session = ++nextSessionIdRef.current;
    editSessionRef.current = session;
    setEditingModal({ session, goal });
    setEditError(null);
  }

  function closeEditModal() {
    editSessionRef.current = null;
    setEditingModal(null);
    setEditError(null);
  }

  function openDeleteModal(goal: SavingsGoal) {
    const session = ++nextSessionIdRef.current;
    deleteSessionRef.current = session;
    setDeletingModal({ session, goal });
    setDeleteError(null);
  }

  function closeDeleteModal() {
    deleteSessionRef.current = null;
    setDeletingModal(null);
    setDeleteError(null);
  }

  async function handleCreate(data: GoalCreate) {
    const session = newModalSessionRef.current;
    if (session === null || submittingNewSessionRef.current === session) return;
    submittingNewSessionRef.current = session;
    setPendingNewSession(session);
    setCreateError(null);
    try {
      await createGoal.mutateAsync(data);
      if (newModalSessionRef.current === session) {
        closeNewModal();
      }
    } catch (error) {
      if (newModalSessionRef.current === session) {
        setCreateError(goalErrorMessage(error, 'No se pudo crear el objetivo.'));
      }
    } finally {
      if (submittingNewSessionRef.current === session) {
        submittingNewSessionRef.current = null;
      }
      setPendingNewSession((current) => (current === session ? null : current));
    }
  }

  async function submitEdit(id: string, data: GoalUpdate) {
    const session = editSessionRef.current;
    if (session === null || submittingEditSessionRef.current === session) return;
    submittingEditSessionRef.current = session;
    setPendingEditSession(session);
    setEditError(null);
    try {
      await updateGoal.mutateAsync({ id, data });
      if (editSessionRef.current === session) {
        closeEditModal();
      }
    } catch (error) {
      if (editSessionRef.current === session) {
        setEditError(goalErrorMessage(error, 'No se pudieron guardar los cambios.'));
      }
    } finally {
      if (submittingEditSessionRef.current === session) {
        submittingEditSessionRef.current = null;
      }
      setPendingEditSession((current) => (current === session ? null : current));
    }
  }

  function handleUpdate(id: string, data: GoalUpdate) {
    void submitEdit(id, data);
  }

  function handleMarkCompleted(id: string) {
    void submitEdit(id, { status: 'completed' });
  }

  async function handleDelete() {
    const session = deleteSessionRef.current;
    if (!deletingModal || session === null || submittingDeleteSessionRef.current === session) return;
    submittingDeleteSessionRef.current = session;
    setPendingDeleteSession(session);
    setDeleteError(null);
    try {
      await deleteGoal.mutateAsync(deletingModal.goal.id);
      if (deleteSessionRef.current === session) {
        closeDeleteModal();
      }
    } catch (error) {
      if (deleteSessionRef.current === session) {
        setDeleteError(goalErrorMessage(error, 'No se pudo eliminar el objetivo.'));
      }
    } finally {
      if (submittingDeleteSessionRef.current === session) {
        submittingDeleteSessionRef.current = null;
      }
      setPendingDeleteSession((current) => (current === session ? null : current));
    }
  }

  function handleContribute(id: string, amount: number, note: string | null) {
    setContributionError(null);
    addContribution.mutate(
      { id, data: { amount, note } },
      {
        onError: (error) => {
          setContributionError(
            error instanceof Error ? error.message : 'No se pudo reservar el dinero.',
          );
        },
      },
    );
  }

  return (
    <div className="space-y-6 pb-32">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold text-[#303333]">Objetivos de ahorro</h1>
        <button
          onClick={openNewModal}
          className="flex items-center gap-2 rounded-full bg-[#0060ad] px-4 py-2.5 text-sm font-semibold text-white hover:bg-[#0052a3] transition-colors"
        >
          <Plus size={16} />
          Nuevo objetivo
        </button>
      </div>

      {!hasGoals ? (
        <GoalEmptyState onCreateClick={openNewModal} />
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
                    onEdit={openEditModal}
                    onDelete={openDeleteModal}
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
                      onEdit={openEditModal}
                      onDelete={openDeleteModal}
                    />
                  ))}
                </div>
              )}
            </section>
          )}
        </>
      )}

      {newModalSession !== null && (
        <NewGoalModal
          key={newModalSession}
          onSubmit={(data) => void handleCreate(data)}
          onCancel={closeNewModal}
          isLoading={pendingNewSession === newModalSession}
          error={createError ? sentence(createError) : null}
        />
      )}
      {editingModal && (
        <EditGoalModal
          key={editingModal.session}
          goal={editingModal.goal}
          onSubmit={handleUpdate}
          onMarkCompleted={handleMarkCompleted}
          onCancel={closeEditModal}
          isLoading={pendingEditSession === editingModal.session}
          error={editError ? sentence(editError) : null}
        />
      )}
      {deletingModal && (
        <DeleteGoalDialog
          key={deletingModal.session}
          goal={deletingModal.goal}
          onConfirm={() => void handleDelete()}
          onCancel={closeDeleteModal}
          isLoading={pendingDeleteSession === deletingModal.session}
          error={deleteError ? sentence(deleteError) : null}
        />
      )}
    </div>
  );
}
