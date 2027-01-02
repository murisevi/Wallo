'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  CategoryDialog,
  type CategoryTarget,
} from '@/components/features/categories/CategoryDialog';
import { PhoneCard } from '@/components/features/mobile/PhoneList';
import { Toast } from '@/components/features/Toast';
import { targetOf } from '@/components/features/transactions/category-target';
import { MovementRow } from '@/components/features/transactions/MovementRow';
import { MovementSheet } from '@/components/features/transactions/MovementSheet';
import { useCategories } from '@/hooks/useCategories';
import { useMinuteTick } from '@/hooks/useMinuteTick';
import { useOpenedMovement } from '@/hooks/useOpenedMovement';
import { useSheetSteps } from '@/hooks/useSheetSteps';
import { shortDayLabel } from '@/lib/movements';
import { categorySavedLabel } from '@/lib/suggestions';
import type { AccountSummary, Transaction } from '@/types';

interface RecentMovementsProps {
  movements: Transaction[];
  accounts: AccountSummary[];
  /** These are the last ones, and not those from before something changed. */
  isSettled: boolean;
}

/** The last movements in Inicio on a phone, with the same sheet as in Movimientos. */
export function RecentMovements({ movements, accounts, isSettled }: RecentMovementsProps) {
  useMinuteTick(); // What was "Hoy" may be "Ayer" when the phone is unlocked.
  const { entry, openSheet, closeSheet } = useSheetSteps('/dashboard');
  const { sheet } = entry;
  const openedId = typeof sheet === 'object' ? sheet.movement : undefined;
  const open = useCallback((movement: string) => openSheet({ movement }), [openSheet]);
  const opened = useOpenedMovement({ movements, openedId, isSettled, onGone: closeSheet });

  const [editing, setEditing] = useState<CategoryTarget | null>(null);
  // Going back closes the sheet, and with it what was open over it.
  if (editing && !openedId) setEditing(null);

  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    if (!message) return;
    const timer = setTimeout(() => setMessage(null), 3000);
    return () => clearTimeout(timer);
  }, [message]);
  const tellSaved = (changed: number) => setMessage(categorySavedLabel(changed));
  const notice = message && (
    <Toast
      message={message}
      type="success"
      onClose={() => setMessage(null)}
      look="movements"
      isInSheet={Boolean(opened)}
    />
  );

  return (
    <>
      <PhoneCard>
        {movements.map((txn) => (
          <MovementRow
            key={txn.id}
            transaction={txn}
            onOpen={open}
            day={shortDayLabel(txn.date)}
          />
        ))}
      </PhoneCard>
      {opened && (
        <MovementSheet
          transaction={opened}
          bankName={accounts.find(({ id }) => id === opened.account_id)?.bank_name}
          onEdit={() => setEditing(targetOf(opened))}
          onCategorySaved={tellSaved}
          onDone={setMessage}
          onClose={closeSheet}
          notice={notice}
        />
      )}
      {opened && (
        <CategoryEditor
          target={editing}
          onClose={() => setEditing(null)}
          onSaved={tellSaved}
        />
      )}
      {!opened && notice}
    </>
  );
}

interface CategoryEditorProps {
  /** Null while it is closed. */
  target: CategoryTarget | null;
  onClose: () => void;
  onSaved: (changed: number) => void;
}

/** The categories are asked for when a sheet opens, and not each time that Inicio does. */
function CategoryEditor({ target, onClose, onSaved }: CategoryEditorProps) {
  const { data: categories } = useCategories();
  if (!target || !categories) return null;
  return (
    <CategoryDialog target={target} categories={categories} onClose={onClose} onSaved={onSaved} />
  );
}
