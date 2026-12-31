'use client';

import { useEffect, useState } from 'react';
import { ChevronRight, Store } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useAcceptSuggestions, useUnconfirmedMerchants } from '@/hooks/useTransactions';
import { CategoryBadge } from '@/components/features/CategoryBadge';
import { Amount } from '@/components/features/amounts';
import { categoryLabel } from '@/lib/categories';
import { formatDate } from '@/lib/format';
import {
  acceptedMessage,
  isDecidedOneByOne,
  movementsLabel,
  seenSuggestions,
} from '@/lib/suggestions';
import type { UnconfirmedMerchant } from '@/types/categories';

const FIRST_ONES = 5;

interface UnconfirmedMerchantsProps {
  visible: boolean;
  /** The user wants to see its movements, because the name is not enough. */
  onOpen: (merchant: UnconfirmedMerchant) => void;
  /** The user wants to choose the category by hand. */
  onChoose: (merchant: UnconfirmedMerchant) => void;
  onDone: (message: string) => void;
  onFailed: (message: string) => void;
  /** Called once the visible list finishes loading/refreshing so focus can recover if needed. */
  onListReady?: () => void;
}

/** What is waiting. In a shop with everything, the purchase that comes next. */
function gapsOf(merchant: UnconfirmedMerchant): React.ReactNode {
  const { movements, date, amount, currency } = merchant;
  const gaps = `${movements} sin categoría`;
  if (!isDecidedOneByOne(merchant) || !date || !amount || !currency) return gaps;
  return (
    <>
      {gaps}, de una en una. La última, del{' '}
      {formatDate(new Date(`${date}T00:00:00`), { day: 'numeric', month: 'short' })}:{' '}
      <Amount value={Math.abs(Number(amount))} currency={currency} />
    </>
  );
}

/** The shops that Wallo is not sure about. Without any, it shows nothing. */
export function UnconfirmedMerchants({
  visible,
  onOpen,
  onChoose,
  onDone,
  onFailed,
  onListReady,
}: UnconfirmedMerchantsProps) {
  const [showAll, setShowAll] = useState(false);
  const { shop } = useAmountText();
  const { data: merchants, isFetching } = useUnconfirmedMerchants(visible);
  const confirm = useAcceptSuggestions();

  useEffect(() => {
    if (visible && !isFetching && merchants !== undefined) onListReady?.();
  }, [visible, isFetching, merchants, onListReady]);

  if (!visible || !merchants?.length) return null;

  // Until the new list arrives, the shops just confirmed are still in this one.
  const busy = confirm.isPending || isFetching;
  const shown = showAll ? merchants : merchants.slice(0, FIRST_ONES);
  // Those that sell a bit of everything are never confirmed all at once.
  const suggested = shown.filter(
    (merchant) => merchant.suggested_category && !isDecidedOneByOne(merchant),
  );

  function handleConfirm(merchant: UnconfirmedMerchant) {
    const label = shop(merchant.name, 'Comercio sin confirmar');
    const { suggested_category } = merchant;
    confirm.mutate(seenSuggestions([merchant]), {
      onSuccess: ({ accepted, also_updated }) =>
        accepted
          ? onDone(
              `${label}: ${movementsLabel(1 + also_updated)} en ${
                suggested_category && categoryLabel(suggested_category)
              }`,
            )
          : onFailed(`${label} ha cambiado mientras tanto. No se ha confirmado.`),
      onError: () => onFailed('No se pudo confirmar la categoría'),
    });
  }

  function handleConfirmAll() {
    confirm.mutate(seenSuggestions(suggested), {
      onSuccess: (result) =>
        (result.accepted ? onDone : onFailed)(acceptedMessage(result)),
      onError: () => onFailed('No se pudieron confirmar las sugerencias'),
    });
  }

  return (
    <section
      aria-labelledby="unconfirmed-title"
      className="rounded-2xl bg-white p-5 shadow-card"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2
            id="unconfirmed-title"
            tabIndex={-1}
            className="rounded text-base font-bold text-[#303333] outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/40"
          >
            Por confirmar
          </h2>
          <p className="mt-0.5 text-xs text-[#5d605f]">
            Wallo no está seguro de estos comercios. Pulsa en uno para ver sus movimientos. Tu
            respuesta vale para todos, salvo en los que venden de todo.
          </p>
        </div>
        {suggested.length > 1 && (
          <button
            type="button"
            onClick={handleConfirmAll}
            disabled={busy}
            className="self-start whitespace-nowrap rounded-xl bg-[#f3f4f3] px-4 py-2 text-xs font-semibold text-[#303333] transition-colors hover:bg-[#edeeed] disabled:opacity-60 sm:self-auto"
          >
            Confirmar las {suggested.length} sugerencias
          </button>
        )}
      </div>

      <ul className="mt-3 divide-y divide-[#f3f4f3]">
        {shown.map((merchant) => {
          const label = shop(merchant.name, 'Comercio sin confirmar');
          return (
            <li
              key={merchant.transaction_id}
              className="flex flex-col gap-2.5 py-3 sm:flex-row sm:items-center sm:gap-4"
            >
              <button
                type="button"
                data-unconfirmed-shop={merchant.transaction_id}
                onClick={() => onOpen(merchant)}
                title={label}
                aria-label={`Ver movimientos sin categoría de ${label} (${merchant.movements})`}
                className="group -mx-2 -my-1 flex min-w-0 flex-1 items-center gap-3 rounded-xl px-2 py-1 text-left transition-colors hover:bg-[#faf9f8]"
              >
                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[#f3f4f3]">
                  <Store size={15} className="text-[#5d605f]" />
                </span>
                <span className="min-w-0">
                  <span className="block truncate text-sm font-semibold text-[#303333] transition-colors group-hover:text-[#0060ad]">
                    {label}
                  </span>
                  <span className="block text-xs text-[#5d605f]">{gapsOf(merchant)}</span>
                </span>
                <ChevronRight
                  size={15}
                  aria-hidden
                  className="ml-auto shrink-0 text-[#9ca3af] transition-colors group-hover:text-[#0060ad] sm:ml-0"
                />
              </button>
              <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
                {merchant.suggested_category && (
                  <>
                    <CategoryBadge
                      name={categoryLabel(merchant.suggested_category)}
                      color={merchant.suggested_category.color}
                      method="merchant_suggested"
                    />
                    <button
                      type="button"
                      onClick={() => handleConfirm(merchant)}
                      disabled={busy}
                      aria-label={`Confirmar ${categoryLabel(merchant.suggested_category)} para ${label}`}
                      className="rounded-lg bg-[#0060ad] px-2.5 py-1.5 text-xs font-bold text-white transition-all hover:opacity-90 disabled:opacity-60 sm:px-3"
                    >
                      Confirmar
                    </button>
                  </>
                )}
                <button
                  type="button"
                  onClick={() => onChoose(merchant)}
                  disabled={busy}
                  aria-label={`Elegir la categoría de ${label}`}
                  className="rounded-lg bg-[#f3f4f3] px-2.5 py-1.5 text-xs font-medium text-[#303333] transition-colors hover:bg-[#edeeed] disabled:opacity-60 sm:px-3"
                >
                  {merchant.suggested_category ? 'Elegir otra' : 'Elegir categoría'}
                </button>
              </div>
            </li>
          );
        })}
      </ul>

      {merchants.length > FIRST_ONES && (
        <button
          type="button"
          onClick={() => setShowAll(!showAll)}
          aria-expanded={showAll}
          className="mt-2 text-xs font-semibold text-[#0060ad] hover:underline"
        >
          {showAll ? 'Ver menos' : `Ver los ${merchants.length} comercios`}
        </button>
      )}
    </section>
  );
}
