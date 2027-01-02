import { useAmountText } from '@/hooks/useHiddenAmounts';
import { categoryLabel } from '@/lib/categories';
import type { Category } from '@/types/categories';

interface CategoryOptionsProps {
  categories: Category[];
  /** Which kind goes first, if it is known. */
  first?: Category['type'];
}

const byLabel = (a: Category, b: Category) =>
  categoryLabel(a).localeCompare(categoryLabel(b), 'es');

/** The options of a <select>, in groups. */
export function CategoryOptions({ categories, first = 'expense' }: CategoryOptionsProps) {
  const { sentence } = useAmountText();
  const isFormer = (each: Category) => each.selectable === false;
  const ofType = (type: Category['type']) =>
    categories.filter((each) => each.type === type && !isFormer(each));
  const expenses = { label: 'Gastos', options: ofType('expense') };
  const income = { label: 'Ingresos', options: ofType('income') };
  const groups = [
    ...(first === 'income' ? [income, expenses] : [expenses, income]),
    { label: 'Antiguas', options: categories.filter(isFormer) },
  ];
  return groups
    .filter((group) => group.options.length > 0)
    .map(({ label, options }) => (
      <optgroup key={label} label={label}>
        {options.sort(byLabel).map((each) => (
          <option key={each.id} value={each.id}>
            {sentence(categoryLabel(each))}
            {each.is_custom ? ' (tuya)' : ''}
          </option>
        ))}
      </optgroup>
    ));
}
