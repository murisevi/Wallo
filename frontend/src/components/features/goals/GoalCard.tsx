'use client';

import { useState } from 'react';
import {
  PiggyBank, Wallet, Home, Car, Plane, Heart, Star, Shield,
  GraduationCap, Laptop, Gift, Music, Camera, Book, Coffee,
  Sun, Umbrella, Anchor, Target, Trophy, Plus, Pencil, Trash2,
  type LucideIcon,
} from 'lucide-react';
import { GoalProgressBar } from './GoalProgressBar';
import { ContributionPanel } from './ContributionPanel';
import { ContributionHistory } from './ContributionHistory';
import { Amount } from '@/components/features/amounts';
import type { SavingsGoal } from '@/types/goals';
import { formatDate } from '@/lib/format';

const GOAL_ICONS: Record<string, LucideIcon> = {
  'piggy-bank': PiggyBank, wallet: Wallet, home: Home, car: Car, plane: Plane,
  heart: Heart, star: Star, shield: Shield, 'graduation-cap': GraduationCap,
  laptop: Laptop, gift: Gift, music: Music, camera: Camera, book: Book,
  coffee: Coffee, sun: Sun, umbrella: Umbrella, anchor: Anchor, target: Target,
  trophy: Trophy,
};

const PACE_LABELS: Record<string, { label: string; cls: string }> = {
  ahead: { label: 'Adelantado', cls: 'bg-green-100 text-green-700' },
  on_track: { label: 'En ritmo', cls: 'bg-blue-100 text-blue-700' },
  at_risk: { label: 'En riesgo', cls: 'bg-orange-100 text-orange-700' },
};

interface GoalCardProps {
  goal: SavingsGoal;
  onContribute: (id: string, amount: number, note: string | null) => void;
  onEdit: (goal: SavingsGoal) => void;
  onDelete: (goal: SavingsGoal) => void;
  /** A change of this goal is on its way: until it is in the list, no other can start. */
  isChanging?: boolean;
}

export function GoalCard({ goal, onContribute, onEdit, onDelete, isChanging }: GoalCardProps) {
  const [showPanel, setShowPanel] = useState(false);
  const Icon = GOAL_ICONS[goal.icon] ?? PiggyBank;
  const pace = goal.pace_status ? PACE_LABELS[goal.pace_status] : null;
  const daysLeft = goal.days_remaining;

  let deadlineText: { text: string; cls: string } | null = null;
  if (daysLeft !== null) {
    if (daysLeft < 0) {
      deadlineText = { text: `Vencido hace ${Math.abs(daysLeft)} días`, cls: 'text-red-600' };
    } else if (daysLeft <= 7) {
      deadlineText = { text: `Quedan ${daysLeft} días`, cls: 'text-orange-500' };
    } else {
      deadlineText = { text: `Quedan ${daysLeft} días`, cls: 'text-[#5d605f]' };
    }
  }

  return (
    <div
      className="rounded-2xl bg-white shadow-card overflow-hidden"
      style={{ borderLeft: `4px solid ${goal.color}` }}
    >
      <div className="p-4">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <Icon size={20} style={{ color: goal.color }} className="shrink-0" />
            <span className="truncate font-semibold text-[#303333]">{goal.name}</span>
            {pace && (
              <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${pace.cls}`}>
                {pace.label}
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {isChanging && (
              <span role="status" className="text-xs text-[#9ca3af]">Guardando...</span>
            )}
            <button
              type="button"
              aria-label={`Editar objetivo ${goal.name}`}
              aria-disabled={isChanging}
              onClick={() => onEdit(goal)}
              className="flex h-7 w-7 items-center justify-center rounded-lg text-[#5d605f] hover:bg-[#f3f4f3] hover:text-[#303333] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 aria-disabled:opacity-50 transition-colors"
            >
              <Pencil size={13} aria-hidden="true" />
            </button>
            <button
              type="button"
              aria-label={`Eliminar objetivo ${goal.name}`}
              aria-disabled={isChanging}
              onClick={() => onDelete(goal)}
              className="flex h-7 w-7 items-center justify-center rounded-lg text-[#5d605f] hover:bg-red-50 hover:text-red-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/40 aria-disabled:opacity-50 transition-colors"
            >
              <Trash2 size={13} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div className="mt-3">
          <div className="mb-1 flex items-center justify-between">
            <span className="text-xs text-[#5d605f]">
              <Amount value={goal.current_amount} currency="EUR" /> de{' '}
              <Amount value={goal.target_amount} currency="EUR" />
            </span>
            <span className="text-xs font-semibold" style={{ color: goal.color }}>
              {goal.percentage.toFixed(0)}%
            </span>
          </div>
          <GoalProgressBar percentage={goal.percentage} />
        </div>

        <p className="mt-2 text-xs text-[#9ca3af]">{goal.motivational_message}</p>

        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
          {deadlineText && (
            <span className={deadlineText.cls}>{deadlineText.text}</span>
          )}
          {goal.estimated_completion_date && (
            <span className="text-[#9ca3af]">
              Estimado:{' '}
              {formatDate(new Date(goal.estimated_completion_date), {
                day: 'numeric', month: 'short', year: 'numeric',
              })}
            </span>
          )}
        </div>

        {goal.status === 'active' && (
          <>
            {showPanel ? (
              <ContributionPanel
                onSubmit={(amount, note) => {
                  onContribute(goal.id, amount, note);
                  setShowPanel(false);
                }}
                onCancel={() => setShowPanel(false)}
                isLoading={isChanging}
              />
            ) : (
              <button
                type="button"
                onClick={() => setShowPanel(true)}
                className="mt-3 flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed border-[#cce8d7] py-2 text-sm font-medium text-[#0060ad] hover:border-[#0060ad] hover:bg-[#f0f7ff] transition-colors"
              >
                <Plus size={14} aria-hidden="true" />
                Reservar
              </button>
            )}
          </>
        )}

        {goal.status === 'completed' && (
          <div className="mt-3 flex items-center justify-center gap-1.5 rounded-xl bg-green-50 py-2 text-sm font-medium text-green-700">
            ¡Objetivo cumplido!
          </div>
        )}

        <ContributionHistory
          goalId={goal.id}
          recentContributions={goal.recent_contributions}
        />
      </div>
    </div>
  );
}
