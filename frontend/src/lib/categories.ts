import type { Category } from '@/types/categories';

/** The value of the category filter for the movements without one. */
export const UNCATEGORIZED = 'uncategorized';
export const NO_CATEGORY_LABEL = 'Sin categoría';

/** What the user reads. The name is internal and may be older. */
export function categoryLabel(category: Pick<Category, 'name' | 'display_name'>): string {
  return category.display_name || category.name;
}

/**
 * The ones that can be chosen now, and the one that it already has: a former category
 * must not disappear from its own movement.
 */
export function selectableCategories(
  categories: Category[],
  currentId?: string | null,
): Category[] {
  return categories.filter((each) => each.selectable !== false || each.id === currentId);
}

export function budgetableCategories(categories: Category[]): Category[] {
  return categories.filter((each) => each.type === 'expense' && each.budgetable !== false);
}

const byLabel = (a: Category, b: Category) =>
  categoryLabel(a).localeCompare(categoryLabel(b), 'es');

export interface CategoryGroups {
  /** The suggestion, and the current one if it would be hidden with the rest. */
  pinned: Category[];
  usual: Category[];
  rest: Category[];
}

/** Each category once: what comes first is not repeated below. */
export function groupCategories(
  categories: Category[],
  suggestedId?: string | null,
  currentId?: string | null,
): CategoryGroups {
  const suggested = categories.filter((each) => each.id === suggestedId);
  const current = categories.filter(
    (each) => each.id === currentId && each.id !== suggestedId && each.quick_order == null,
  );
  const pinned = [...suggested, ...current];
  const others = categories.filter((each) => !pinned.includes(each));
  const usual = others
    .filter((each) => each.quick_order != null)
    .sort((a, b) => (a.quick_order ?? 0) - (b.quick_order ?? 0));
  const rest = others.filter((each) => each.quick_order == null).sort(byLabel);
  // Without places, all of them are equally usual.
  return usual.length ? { pinned, usual, rest } : { pinned, usual: rest, rest: [] };
}

function wordsOf(text: string): string[] {
  const plain = text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase();
  return plain.match(/[\p{L}\p{N}]+/gu) ?? [];
}

/**
 * Those with words that start with each one of the query, the best first: "cena" is not
 * in "almacenamiento". It also looks in the examples and in the former names.
 */
export function searchCategories(categories: Category[], query: string): Category[] {
  const wanted = wordsOf(query);
  const found = categories.flatMap((category) => {
    const places = [
      wordsOf(categoryLabel(category)),
      wordsOf([category.name, ...(category.aliases ?? [])].join(' ')),
      wordsOf(category.description ?? ''),
    ];
    const ranks = wanted.map((word) =>
      places.findIndex((words) => words.some((each) => each.startsWith(word))),
    );
    return ranks.includes(-1) ? [] : [{ category, rank: Math.max(0, ...ranks) }];
  });
  return found
    .sort((a, b) => a.rank - b.rank || byLabel(a.category, b.category))
    .map((each) => each.category);
}
