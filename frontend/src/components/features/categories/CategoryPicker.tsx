'use client';

import { useId, useState } from 'react';
import { ChevronDown, ChevronUp, Search } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import {
  categoryLabel,
  groupCategories,
  NO_CATEGORY_LABEL,
  searchCategories,
} from '@/lib/categories';
import type { Category } from '@/types/categories';
import { CategoryIcon } from './CategoryIcon';

interface CategoryPickerProps {
  /** Only the ones that make sense here. */
  categories: Category[];
  /** Null without a category, undefined until the user chooses. */
  value: string | null | undefined;
  onChange: (categoryId: string | null) => void;
  /** What Wallo thinks that it is: it goes first. */
  suggestedId?: string | null;
  /** Whether it can be left without a category. */
  allowNone?: boolean;
}

/**
 * The usual categories first, and the rest under a button or by searching. The examples
 * of each one are always in sight.
 */
export function CategoryPicker({
  categories,
  value,
  onChange,
  suggestedId = null,
  allowNone = false,
}: CategoryPickerProps) {
  const { sentence } = useAmountText();
  const name = useId();
  const [query, setQuery] = useState('');
  // The list must not move under the finger: this is what was chosen when it opened.
  const [openedWith] = useState(value);
  const { pinned, usual, rest } = groupCategories(categories, suggestedId, openedWith);
  const [showsRest, setShowsRest] = useState(false);

  const isSearching = query.trim() !== '';
  const shown = isSearching
    ? searchCategories(categories, query)
    : [...pinned, ...usual, ...(showsRest ? rest : [])];
  const chosen = categories.find((each) => each.id === value);

  function noteOf(category: Category): string | null {
    if (category.id === suggestedId) return 'Sugerencia';
    if (category.id === openedWith) return 'Actual';
    return category.is_custom ? 'Tuya' : null;
  }

  return (
    <div>
      <div className="relative">
        <Search
          size={14}
          aria-hidden="true"
          className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
        />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== 'Enter') return;
            event.preventDefault(); // It may be inside a form
            if (isSearching && shown.length > 0) onChange(shown[0].id);
          }}
          placeholder="Buscar categoría o ejemplo"
          aria-label="Buscar categoría o ejemplo"
          autoComplete="off"
          className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-9 pr-3 text-sm text-[#303333] outline-none transition-all placeholder:text-[#5d605f]/70 focus:ring-2 focus:ring-[#0060ad]/30"
        />
      </div>

      <fieldset className="mt-2 max-h-[min(22rem,42vh)] min-w-0 overflow-y-auto p-0.5">
        <legend className="sr-only">Categoría</legend>
        {shown.map((category) => (
          <Choice
            key={category.id}
            name={name}
            isChosen={value === category.id}
            onChoose={() => onChange(category.id)}
            category={category}
            label={sentence(categoryLabel(category))}
            example={category.description && sentence(category.description)}
            note={noteOf(category)}
          />
        ))}
        {isSearching && shown.length === 0 && (
          <p className="px-3 py-4 text-sm text-[#5d605f]">
            Ninguna coincide. Prueba con otra palabra, como «cena» o «luz».
          </p>
        )}
        {!isSearching && rest.length > 0 && (
          <button
            type="button"
            onClick={() => setShowsRest(!showsRest)}
            aria-expanded={showsRest}
            className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm font-semibold text-[#0060ad] hover:bg-[#f3f4f3]"
          >
            <span className="flex w-8 justify-center">
              {showsRest ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
            </span>
            {showsRest ? 'Ver menos' : `Más categorías (${rest.length})`}
          </button>
        )}
        {!isSearching && allowNone && (
          <Choice
            name={name}
            isChosen={value === null}
            onChoose={() => onChange(null)}
            category={null}
            label={NO_CATEGORY_LABEL}
            example="Todavía no sabes qué es."
            note={null}
          />
        )}
      </fieldset>

      {/* Always, so that a screen reader says it when it appears. */}
      <p aria-live="polite" className="px-1 text-xs text-[#5d605f]">
        {chosen && !shown.includes(chosen) && (
          <span className="mt-2 block">
            Elegida: <strong className="text-[#303333]">{sentence(categoryLabel(chosen))}</strong>
          </span>
        )}
      </p>
    </div>
  );
}

interface ChoiceProps {
  name: string;
  isChosen: boolean;
  onChoose: () => void;
  category: Category | null;
  label: string;
  example?: string;
  note: string | null;
}

function Choice({ name, isChosen, onChoose, category, label, example, note }: ChoiceProps) {
  return (
    <label
      className={`relative flex cursor-pointer items-center gap-3 rounded-xl px-3 py-2 transition-colors has-focus-visible:ring-2 has-focus-visible:ring-[#0060ad]/60 ${
        isChosen ? 'bg-[#0060ad]/10 ring-1 ring-[#0060ad]/20' : 'hover:bg-[#f3f4f3]'
      }`}
    >
      <input
        type="radio"
        name={name}
        checked={isChosen}
        onChange={onChoose}
        className="sr-only"
      />
      <CategoryIcon category={category} className="h-8 w-8" size={14} />
      <span className="min-w-0 flex-1">
        <span
          className={`flex items-center gap-2 text-sm ${
            isChosen ? 'font-semibold text-[#0060ad]' : 'text-[#303333]'
          }`}
        >
          {label}
          {note && (
            <span className="shrink-0 rounded-full bg-[#e8f0f8] px-2 py-0.5 text-[10px] font-bold text-[#0060ad]">
              {note}
            </span>
          )}
        </span>
        {example && <span className="block text-xs leading-snug text-[#5d605f]">{example}</span>}
      </span>
    </label>
  );
}
