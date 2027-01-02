'use client';

import { useId, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronUp, Search } from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useIsPhone } from '@/hooks/useIsPhone';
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

interface PhoneCategoryPickerProps extends CategoryPickerProps {
  /** Whether the list is open. If not, only what was chosen is seen, to change it. */
  isOpen: boolean;
  onOpenChange: (isOpen: boolean) => void;
  /** They cannot be chosen because they are already used: searching for them says so. */
  used?: Category[];
}

/**
 * The usual categories first, and the rest under a button or by searching. The examples
 * of each one are always in sight. On a phone, choosing one closes the list.
 */
export function CategoryPicker({
  isOpen,
  onOpenChange,
  used,
  ...props
}: PhoneCategoryPickerProps) {
  const isPhone = useIsPhone();
  return isPhone ? (
    <PhonePicker {...props} isOpen={isOpen} onOpenChange={onOpenChange} used={used} />
  ) : (
    <ComputerPicker {...props} />
  );
}

/** What to show in the list, the same on a phone and on a computer. */
function useCategoryList({
  categories,
  value,
  suggestedId = null,
}: Pick<CategoryPickerProps, 'categories' | 'value' | 'suggestedId'>) {
  const { sentence } = useAmountText();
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

  function describe(category: Category) {
    return {
      category,
      label: sentence(categoryLabel(category)),
      example: category.description && sentence(category.description),
      note: noteOf(category),
    };
  }

  return { query, setQuery, isSearching, shown, rest, showsRest, setShowsRest, chosen, describe };
}

/**
 * The list takes the whole sheet, which moves as one and keeps its height while the user
 * searches. What is chosen takes its place, so that it is always clear which one it is.
 */
function PhonePicker({
  categories,
  value,
  onChange,
  suggestedId,
  allowNone = false,
  isOpen,
  onOpenChange,
  used = [],
}: PhoneCategoryPickerProps) {
  const { sentence } = useAmountText();
  const { query, setQuery, isSearching, shown, rest, showsRest, setShowsRest, chosen, describe } =
    useCategoryList({ categories, value, suggestedId });
  const box = useRef<HTMLDivElement>(null);
  const usedFound = isSearching ? searchCategories(used, query) : [];

  function toggle(opens: boolean) {
    // What was touched goes away: the focus stays here, without a keyboard.
    box.current?.focus({ preventScroll: true });
    setQuery('');
    if (opens && chosen && rest.includes(chosen)) setShowsRest(true);
    onOpenChange(opens);
  }

  function choose(categoryId: string | null) {
    onChange(categoryId);
    toggle(false);
  }

  const none = { category: null, label: NO_CATEGORY_LABEL, note: null };
  return (
    <div ref={box} tabIndex={-1} role="group" aria-label="Categoría" className="outline-none">
      {!isOpen ? (
        <PhoneChoice
          {...(chosen ? describe(chosen) : none)}
          isChosen
          onChoose={() => toggle(true)}
          end={<span className="shrink-0 text-sm font-bold text-[#0060ad]">Cambiar</span>}
        />
      ) : (
        <>
          <SearchField
            query={query}
            onQuery={setQuery}
            onEnter={() => {
              if (isSearching && shown.length > 0) choose(shown[0].id);
            }}
          />
          <div className="mt-2 min-h-[calc(var(--visible-height,100dvh)-10rem)]">
            {shown.map((category) => (
              <PhoneChoice
                key={category.id}
                {...describe(category)}
                isChosen={value === category.id}
                onChoose={() => choose(category.id)}
              />
            ))}
            {usedFound.length > 0 ? (
              <p className="px-3 py-4 text-sm text-[#5d605f]">
                Ya {usedFound.length === 1 ? 'tiene' : 'tienen'} límite este mes:{' '}
                <strong className="text-[#303333]">
                  {usedFound.map((each) => sentence(categoryLabel(each))).join(', ')}
                </strong>
                . Se cambia en «Editar presupuestos».
              </p>
            ) : (
              isSearching && shown.length === 0 && <NothingFound />
            )}
            {!isSearching && rest.length > 0 && (
              <RestButton
                count={rest.length}
                isShown={showsRest}
                onToggle={() => setShowsRest(!showsRest)}
              />
            )}
            {!isSearching && allowNone && (
              <PhoneChoice
                {...none}
                example="Todavía no sabes qué es."
                isChosen={value === null}
                onChoose={() => choose(null)}
              />
            )}
          </div>
        </>
      )}
    </div>
  );
}

function ComputerPicker({
  categories,
  value,
  onChange,
  suggestedId,
  allowNone = false,
}: CategoryPickerProps) {
  const { sentence } = useAmountText();
  const name = useId();
  const { query, setQuery, isSearching, shown, rest, showsRest, setShowsRest, chosen, describe } =
    useCategoryList({ categories, value, suggestedId });

  return (
    <div>
      <SearchField
        query={query}
        onQuery={setQuery}
        onEnter={() => {
          if (isSearching && shown.length > 0) onChange(shown[0].id);
        }}
      />

      <fieldset className="mt-2 max-h-[min(22rem,42vh)] min-w-0 overflow-y-auto p-0.5">
        <legend className="sr-only">Categoría</legend>
        {shown.map((category) => (
          <Choice
            key={category.id}
            name={name}
            isChosen={value === category.id}
            onChoose={() => onChange(category.id)}
            {...describe(category)}
          />
        ))}
        {isSearching && shown.length === 0 && <NothingFound />}
        {!isSearching && rest.length > 0 && (
          <RestButton
            count={rest.length}
            isShown={showsRest}
            onToggle={() => setShowsRest(!showsRest)}
          />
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

interface SearchFieldProps {
  query: string;
  onQuery: (query: string) => void;
  onEnter: () => void;
}

function SearchField({ query, onQuery, onEnter }: SearchFieldProps) {
  return (
    <div className="relative">
      <Search
        size={14}
        aria-hidden="true"
        className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[#5d605f]"
      />
      <input
        type="search"
        value={query}
        onChange={(event) => onQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter') return;
          event.preventDefault(); // It may be inside a form
          onEnter();
        }}
        placeholder="Buscar categoría o ejemplo"
        aria-label="Buscar categoría o ejemplo"
        autoComplete="off"
        className="w-full rounded-xl bg-[#f3f4f3] py-2.5 pl-9 pr-3 text-sm text-[#303333] outline-none transition-all placeholder:text-[#5d605f]/70 focus:ring-2 focus:ring-[#0060ad]/30 movil:min-h-11"
      />
    </div>
  );
}

function NothingFound() {
  return (
    <p className="px-3 py-4 text-sm text-[#5d605f]">
      Ninguna coincide. Prueba con otra palabra, como «cena» o «luz».
    </p>
  );
}

interface RestButtonProps {
  count: number;
  isShown: boolean;
  onToggle: () => void;
}

function RestButton({ count, isShown, onToggle }: RestButtonProps) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={isShown}
      className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm font-semibold text-[#0060ad] hover:bg-[#f3f4f3] movil:min-h-11"
    >
      <span className="flex w-8 justify-center">
        {isShown ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
      </span>
      {isShown ? 'Ver menos' : `Más categorías (${count})`}
    </button>
  );
}

interface ChoiceContentProps {
  isChosen: boolean;
  category: Category | null;
  label: string;
  example?: string;
  note: string | null;
}

interface PhoneChoiceProps extends ChoiceContentProps {
  onChoose: () => void;
  /** What goes at the right. */
  end?: ReactNode;
}

function PhoneChoice({ onChoose, end, ...content }: PhoneChoiceProps) {
  return (
    <button
      type="button"
      // With `end` it is the only one in sight: it opens the list.
      aria-pressed={end ? undefined : content.isChosen}
      onClick={onChoose}
      className={`flex min-h-13 w-full items-center gap-3 rounded-xl px-3 py-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-[#0060ad]/60 ${
        content.isChosen ? 'bg-[#0060ad]/10 ring-1 ring-[#0060ad]/20' : 'active:bg-[#f3f4f3]'
      }`}
    >
      <ChoiceContent {...content} />
      {end}
    </button>
  );
}

interface ChoiceProps extends ChoiceContentProps {
  name: string;
  onChoose: () => void;
}

function Choice({ name, onChoose, ...content }: ChoiceProps) {
  const { isChosen } = content;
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
      <ChoiceContent {...content} />
    </label>
  );
}

function ChoiceContent({ isChosen, category, label, example, note }: ChoiceContentProps) {
  return (
    <>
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
    </>
  );
}
