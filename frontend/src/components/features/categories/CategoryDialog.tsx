'use client';

import { useState } from 'react';
import { X } from 'lucide-react';
import { CloseButton, DialogFields, ModalDialog } from '@/components/features/ModalDialog';
import { Amount } from '@/components/features/amounts';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useHasChanged } from '@/hooks/useHasChanged';
import { useIsPhone } from '@/hooks/useIsPhone';
import { useIsChangingMovement } from '@/hooks/useMovementChange';
import { useModalDialog } from '@/hooks/useModalDialog';
import { useSetTransactionCategory } from '@/hooks/useTransactions';
import { selectableCategories } from '@/lib/categories';
import { followsByDefault, onlyThisReason } from '@/lib/category-scope';
import { formatDate } from '@/lib/format';
import type { Category, CorrectionScope } from '@/types/categories';
import { CategoryPicker } from './CategoryPicker';

/** What the user is choosing a category for: a movement, or a shop in all of them. */
export interface CategoryTarget {
  transactionId: string;
  title: string;
  isIncome: boolean;
  scope: CorrectionScope;
  categoryId: string | null;
  suggestedId: string | null;
  /** To tell the movement apart, when only the name of its shop was in sight. */
  movement?: { date: string; amount: string; currency: string };
  /** From the list of shops, where a gap or an income make no sense. */
  isShop?: boolean;
}

interface CategoryDialogProps {
  target: CategoryTarget;
  categories: Category[];
  onClose: () => void;
  onSaved: (changed: number) => void;
}

export function CategoryDialog({ target, categories, onClose, onSaved }: CategoryDialogProps) {
  const { sentence, name, problem } = useAmountText();
  const { dialogRef, titleId, close } = useModalDialog();
  const { categoryId, suggestedId, isIncome, isShop = false } = target;
  const current = categoryId ?? undefined;
  // Undefined until there is something to save: null is choosing to leave the gap.
  const [selected, setSelected] = useState<string | null | undefined>(
    current ?? suggestedId ?? undefined,
  );
  // On a phone, what depends on the category comes after choosing it. A suggestion is enough.
  const isPhone = useIsPhone();
  const [isListOpen, setIsListOpen] = useState(current !== undefined || !suggestedId);
  const isChoosing = isPhone && isListOpen;
  // What the user says of the others. Until then, it depends on the category.
  const [saidFollow, setSaidFollow] = useState<boolean | null>(null);
  const mutation = useSetTransactionCategory();
  const isChanging = useIsChangingMovement();

  const hasChanges = useHasChanged(selected, saidFollow);

  const offered = selectableCategories(categories, categoryId);
  const chosen = offered.find((each) => each.id === selected) ?? null;
  const ownType = isIncome ? 'income' : 'expense';
  const [showsOther, setShowsOther] = useState(chosen !== null && chosen.type !== ownType);
  const listed = offered.filter((each) => (each.type === ownType) !== showsOther);

  const onlyThisBecause = onlyThisReason(target, chosen);
  const follows = !onlyThisBecause && (saidFollow ?? followsByDefault(target, chosen));

  function handleSave() {
    if (selected === undefined) return;
    mutation.mutate(
      { transactionId: target.transactionId, categoryId: selected, onlyThis: !follows },
      {
        onSuccess: (changed) => {
          onSaved(changed);
          close();
        },
      },
    );
  }

  function handleOther() {
    setShowsOther(!showsOther);
    // What was chosen in the other list would be saved without seeing it.
    setSelected(current);
    setIsListOpen(true);
  }

  const forAll = (
    <ScopeOption
      key="all"
      checked={follows}
      onSelect={() => setSaidFollow(true)}
      label={
        target.scope === 'merchant_default'
          ? 'Todos los de este comercio'
          : 'Todos los de este comercio o persona'
      }
      hint="También los anteriores que no hayas corregido, los próximos y, si es una cadena, sus otras tiendas."
    />
  );
  const forThis = (
    <ScopeOption
      key="this"
      checked={!follows}
      onSelect={() => setSaidFollow(false)}
      label="Solo este movimiento"
      hint="Los demás siguen igual."
    />
  );

  return (
    <ModalDialog
      dialogRef={dialogRef}
      titleId={titleId}
      onClose={onClose}
      hasChanges={hasChanges}
      busy={mutation.isPending && 'Guardando la categoría…'}
      className="sheet m-auto max-h-[calc(100dvh-1.5rem)] w-[calc(100vw-1.5rem)] max-w-md overflow-y-auto rounded-2xl bg-white p-0 text-left shadow-2xl backdrop:bg-black/30 backdrop:backdrop-blur-sm"
    >
      <div className="p-4 sm:p-6">
        <div className="sheet-head mb-3 flex items-start justify-between gap-3">
          <div className="min-w-0">
            <h2
              id={titleId}
              className="text-xs font-bold uppercase tracking-widest text-[#5d605f]"
            >
              {isShop ? 'Elegir categoría' : 'Editar categoría'}
            </h2>
            <p className="mt-0.5 truncate text-sm font-semibold text-[#303333]">
              {isShop ? name(target.title, 'Comercio sin confirmar') : sentence(target.title)}
            </p>
            {target.movement && (
              <p className="text-xs text-[#5d605f]">
                {formatDate(new Date(`${target.movement.date}T00:00:00`), {
                  day: 'numeric',
                  month: 'long',
                  year: 'numeric',
                })}
                {' · '}
                <Amount value={target.movement.amount} currency={target.movement.currency} />
              </p>
            )}
          </div>
          <CloseButton
            aria-label="Cerrar"
            className="rounded-lg p-1 text-[#5d605f] transition-colors hover:bg-[#f3f4f3] hover:text-[#303333]"
          >
            <X size={16} />
          </CloseButton>
        </div>

        <div className="sheet-body">
          <DialogFields>
            <CategoryPicker
              key={String(showsOther)}
              categories={listed}
              value={selected}
              onChange={setSelected}
              suggestedId={suggestedId}
              allowNone={!isShop}
              isOpen={isListOpen}
              onOpenChange={setIsListOpen}
            />
            {!isShop && (!isPhone || isChoosing) && (
              <button
                type="button"
                onClick={handleOther}
                className="mt-1 rounded-lg px-1 py-1 text-xs font-semibold text-[#0060ad] hover:underline movil:min-h-11"
              >
                {isIncome
                  ? showsOther
                    ? 'No es una devolución'
                    : 'Me devuelven un gasto'
                  : showsOther
                    ? 'Ver las categorías de gastos'
                    : 'Ver las categorías de ingresos'}
              </button>
            )}

            {selected === undefined || isChoosing ? null : onlyThisBecause ? (
              <p className="mt-3 text-xs text-[#5d605f]">{onlyThisBecause}</p>
            ) : (
              <fieldset className="mt-3 space-y-0.5">
                <legend className="mb-1 text-[10px] font-bold uppercase tracking-widest text-[#5d605f]">
                  Aplicar a
                </legend>
                {target.scope === 'merchant_default' ? [forAll, forThis] : [forThis, forAll]}
              </fieldset>
            )}
          </DialogFields>
        </div>

        <div className="sheet-actions mt-4">
          <div className="flex gap-2">
            <CloseButton className="flex-1 rounded-xl bg-[#f3f4f3] py-2.5 text-sm font-medium text-[#303333] transition-colors hover:bg-[#edeeed]">
              Cancelar
            </CloseButton>
            <button
              type="button"
              onClick={handleSave}
              disabled={isChanging || selected === undefined || isChoosing}
              className="flex-1 rounded-xl bg-gradient-to-r from-[#0060ad] to-[#68abff] py-2.5 text-sm font-bold text-white transition-all hover:opacity-90 disabled:opacity-60"
            >
              {isChanging ? 'Guardando…' : 'Guardar'}
            </button>
          </div>
          {mutation.isError && (
            <p role="alert" className="mt-2 text-center text-xs text-red-600">
              {problem(mutation.error.message)}
            </p>
          )}
        </div>
      </div>
    </ModalDialog>
  );
}

interface ScopeOptionProps {
  checked: boolean;
  onSelect: () => void;
  label: string;
  hint: string;
}

function ScopeOption({ checked, onSelect, label, hint }: ScopeOptionProps) {
  return (
    <label className="flex cursor-pointer items-start gap-2.5 rounded-xl px-2 py-1.5 hover:bg-[#f3f4f3]">
      <input
        type="radio"
        name="category-scope"
        checked={checked}
        onChange={onSelect}
        className="mt-0.5 accent-[#0060ad]"
      />
      <span>
        <span className="block text-sm font-medium text-[#303333]">{label}</span>
        <span className="block text-xs text-[#5d605f]">{hint}</span>
      </span>
    </label>
  );
}
