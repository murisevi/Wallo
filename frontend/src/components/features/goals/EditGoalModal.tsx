'use client';

import { useEffect, useId, useRef, useState } from 'react';
import {
  PiggyBank, Wallet, Home, Car, Plane, Heart, Star, Shield,
  GraduationCap, Laptop, Gift, Music, Camera, Book, Coffee,
  Sun, Umbrella, Anchor, Target, Trophy, X, type LucideIcon,
} from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useHasChanged } from '@/hooks/useHasChanged';
import { useModalDialog } from '@/hooks/useModalDialog';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { AmountInput } from '@/components/features/amounts';
import type { GoalUpdate, SavingsGoal } from '@/types/goals';

const ICONS: { name: string; label: string; Icon: LucideIcon }[] = [
  { name: 'piggy-bank', label: 'Hucha', Icon: PiggyBank },
  { name: 'wallet', label: 'Cartera', Icon: Wallet },
  { name: 'home', label: 'Casa', Icon: Home },
  { name: 'car', label: 'Coche', Icon: Car },
  { name: 'plane', label: 'Avión', Icon: Plane },
  { name: 'heart', label: 'Corazón', Icon: Heart },
  { name: 'star', label: 'Estrella', Icon: Star },
  { name: 'shield', label: 'Escudo', Icon: Shield },
  { name: 'graduation-cap', label: 'Educación', Icon: GraduationCap },
  { name: 'laptop', label: 'Portátil', Icon: Laptop },
  { name: 'gift', label: 'Regalo', Icon: Gift },
  { name: 'music', label: 'Música', Icon: Music },
  { name: 'camera', label: 'Cámara', Icon: Camera },
  { name: 'book', label: 'Libro', Icon: Book },
  { name: 'coffee', label: 'Café', Icon: Coffee },
  { name: 'sun', label: 'Sol', Icon: Sun },
  { name: 'umbrella', label: 'Paraguas', Icon: Umbrella },
  { name: 'anchor', label: 'Ancla', Icon: Anchor },
  { name: 'target', label: 'Diana', Icon: Target },
  { name: 'trophy', label: 'Trofeo', Icon: Trophy },
];

const COLORS: { value: string; label: string }[] = [
  { value: '#EF4444', label: 'Rojo' },
  { value: '#F59E0B', label: 'Ámbar' },
  { value: '#F97316', label: 'Naranja' },
  { value: '#10B981', label: 'Verde' },
  { value: '#3B82F6', label: 'Azul' },
  { value: '#6366F1', label: 'Índigo' },
  { value: '#8B5CF6', label: 'Morado' },
  { value: '#EC4899', label: 'Rosa' },
  { value: '#14B8A6', label: 'Turquesa' },
  { value: '#6B7280', label: 'Gris' },
  { value: '#84CC16', label: 'Lima' },
  { value: '#06B6D4', label: 'Cian' },
];

interface EditGoalModalProps {
  goal: SavingsGoal;
  onSubmit: (id: string, data: GoalUpdate) => void;
  onMarkCompleted: (id: string) => void;
  onCancel: () => void;
  isLoading?: boolean;
  /** Why it could not be saved. */
  error?: string;
}

export function EditGoalModal({
  goal,
  onSubmit,
  onMarkCompleted,
  onCancel,
  isLoading,
  error,
}: EditGoalModalProps) {
  const { dialogRef, titleId } = useModalDialog();
  const { name: shownName, problem, coverField } = useAmountText();
  const fieldId = useId();
  const completeTriggerRef = useRef<HTMLButtonElement>(null);
  const confirmCancelRef = useRef<HTMLButtonElement>(null);
  const hasToggledConfirm = useRef(false);

  const [name, setName] = useState(goal.name);
  const [targetAmount, setTargetAmount] = useState(goal.target_amount);
  const [monthlyContribution, setMonthlyContribution] = useState(
    goal.monthly_contribution ?? '',
  );
  const [deadline, setDeadline] = useState(goal.deadline ?? '');
  const [icon, setIcon] = useState(goal.icon);
  const [color, setColor] = useState(goal.color);
  const hasChanges = useHasChanged(name, targetAmount, monthlyContribution, deadline, icon, color);
  const [confirmComplete, setConfirmComplete] = useState(false);

  useEffect(() => {
    if (!hasToggledConfirm.current) return;
    if (confirmComplete) confirmCancelRef.current?.focus();
    else completeTriggerRef.current?.focus();
  }, [confirmComplete]);

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const target = parseFloat(targetAmount.replace(',', '.'));
    if (!name.trim() || !target || target <= 0) return;
    onSubmit(goal.id, {
      name: name.trim(),
      target_amount: target,
      icon,
      color,
      monthly_contribution: monthlyContribution
        ? parseFloat(monthlyContribution.replace(',', '.'))
        : null,
      deadline: deadline || null,
    });
  }

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onCancel}
      hasChanges={hasChanges}
      busy={isLoading && 'Guardando el objetivo…'}
      onEscape={
        confirmComplete
          ? () => {
              hasToggledConfirm.current = true;
              setConfirmComplete(false);
            }
          : undefined
      }
      className="sheet m-auto max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 shadow-xl backdrop:bg-black/40"
    >
      <div>
        <div className="sheet-head flex items-center justify-between border-b border-[#f3f4f3] px-5 py-4">
          <h2 id={titleId} className="font-semibold text-[#303333]">Editar objetivo</h2>
          <CloseButton aria-label="Cerrar" className="text-[#5d605f] hover:text-[#303333]">
            <X size={20} aria-hidden="true" />
          </CloseButton>
        </div>

        <form onSubmit={handleSubmit} className="max-h-[70vh] overflow-y-auto p-5 space-y-4">
          <div className="sheet-body">
            <DialogFields className="space-y-4">
            <div>
              <label htmlFor={`${fieldId}-name`} className="mb-1 block text-xs font-medium text-[#5d605f]">
                Nombre *
              </label>
              <input
                id={`${fieldId}-name`}
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                maxLength={100}
                required
                className={`w-full rounded-xl border border-[#e0e7ef] px-3 py-2.5 text-sm outline-none focus:ring-2 focus:ring-[#3B82F6]/20 ${coverField(name)}`}
              />
            </div>
            <div>
              <label htmlFor={`${fieldId}-target`} className="mb-1 block text-xs font-medium text-[#5d605f]">
                Importe objetivo (€) *
              </label>
              <AmountInput
                id={`${fieldId}-target`}
                type="number"
                wrapperClassName="w-full text-sm"
                value={targetAmount}
                onChange={(e) => setTargetAmount(e.target.value)}
                min="0.01"
                step="0.01"
                required
                className="w-full rounded-xl border border-[#e0e7ef] px-3 py-2.5 text-sm outline-none focus:ring-2 focus:ring-[#3B82F6]/20"
              />
            </div>
            <div>
              <label htmlFor={`${fieldId}-monthly`} className="mb-1 block text-xs font-medium text-[#5d605f]">
                Aportación mensual (€) — opcional
              </label>
              <AmountInput
                id={`${fieldId}-monthly`}
                type="number"
                wrapperClassName="w-full text-sm"
                value={monthlyContribution}
                onChange={(e) => setMonthlyContribution(e.target.value)}
                min="0.01"
                step="0.01"
                className="w-full rounded-xl border border-[#e0e7ef] px-3 py-2.5 text-sm outline-none focus:ring-2 focus:ring-[#3B82F6]/20"
              />
            </div>
            <div>
              <label htmlFor={`${fieldId}-deadline`} className="mb-1 block text-xs font-medium text-[#5d605f]">
                Fecha límite — opcional
              </label>
              <input
                id={`${fieldId}-deadline`}
                type="date"
                value={deadline}
                onChange={(e) => setDeadline(e.target.value)}
                className="w-full rounded-xl border border-[#e0e7ef] px-3 py-2.5 text-sm outline-none focus:ring-2 focus:ring-[#3B82F6]/20"
              />
            </div>
            <fieldset>
              <legend className="mb-2 block text-xs font-medium text-[#5d605f]">Icono</legend>
              <div className="grid grid-cols-6 gap-1 sm:grid-cols-10">
                {ICONS.map(({ name: n, label, Icon }) => (
                  <button
                    key={n}
                    type="button"
                    aria-label={`Icono ${label}`}
                    aria-pressed={icon === n}
                    onClick={() => setIcon(n)}
                    className={`flex h-9 w-9 items-center justify-center rounded-lg transition-colors ${
                      icon === n ? 'bg-[#e8f0f8]' : 'hover:bg-[#f3f4f3]'
                    }`}
                  >
                    <Icon size={18} aria-hidden="true" style={{ color: icon === n ? color : '#5d605f' }} />
                  </button>
                ))}
              </div>
            </fieldset>
            <fieldset>
              <legend className="mb-2 block text-xs font-medium text-[#5d605f]">Color</legend>
              <div className="flex flex-wrap gap-2">
                {COLORS.map(({ value: c, label }) => (
                  <button
                    key={c}
                    type="button"
                    aria-label={`Color ${label}`}
                    aria-pressed={color === c}
                    onClick={() => setColor(c)}
                    className={`h-7 w-7 rounded-full transition-transform ${
                      color === c ? 'scale-125 ring-2 ring-offset-1 ring-[#303333]' : ''
                    }`}
                    style={{ backgroundColor: c }}
                  />
                ))}
              </div>
            </fieldset>

            {goal.status === 'active' && (
              <div className="rounded-xl border border-green-200 bg-green-50 p-3">
                {confirmComplete ? (
                  <div>
                    <p className="text-sm text-green-800">
                      ¿Marcar &quot;{shownName(goal.name)}&quot; como completado? El objetivo quedará registrado
                      en tu historial.
                    </p>
                    <div className="mt-2 flex gap-2">
                      <button
                        ref={confirmCancelRef}
                        type="button"
                        onClick={() => {
                          hasToggledConfirm.current = true;
                          setConfirmComplete(false);
                        }}
                        className="flex-1 rounded-lg border border-green-300 py-1.5 text-xs font-medium text-green-700"
                      >
                        Cancelar
                      </button>
                      <button
                        type="button"
                        onClick={() => onMarkCompleted(goal.id)}
                        disabled={isLoading}
                        className="flex-1 rounded-lg bg-green-600 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                      >
                        Confirmar
                      </button>
                    </div>
                  </div>
                ) : (
                  <button
                    ref={completeTriggerRef}
                    type="button"
                    onClick={() => {
                      hasToggledConfirm.current = true;
                      setConfirmComplete(true);
                    }}
                    className="w-full text-sm font-medium text-green-700 hover:underline"
                  >
                    Marcar como completado ✓
                  </button>
                )}
              </div>
            )}

            </DialogFields>
          </div>
          {error && (
            <p role="alert" className="text-xs font-medium text-red-600">
              {problem(error)}
            </p>
          )}
          <div className="sheet-actions flex gap-3 pt-2">
            <CloseButton className="flex-1 rounded-xl border border-[#edeeed] py-2.5 text-sm font-medium text-[#5d605f] hover:bg-[#f3f4f3] transition-colors">
              Cancelar
            </CloseButton>
            <button
              type="submit"
              disabled={isLoading}
              className="flex-1 rounded-xl bg-[#0060ad] py-2.5 text-sm font-semibold text-white hover:bg-[#0052a3] disabled:opacity-50 transition-colors"
            >
              {isLoading ? 'Guardando...' : 'Guardar cambios'}
            </button>
          </div>
        </form>
      </div>
    </ModalDialog>
  );
}
