import assert from 'node:assert/strict';
import { it } from 'node:test';
import {
  budgetableCategories,
  categoryLabel,
  groupCategories,
  searchCategories,
  selectableCategories,
} from '@/lib/categories';
import type { Category } from '@/types/categories';

function category(name: string, values: Partial<Category> = {}): Category {
  return {
    id: name,
    name,
    icon: 'tag',
    color: '#123456',
    type: 'expense',
    is_custom: false,
    ...values,
  };
}

const food = category('Alimentación', {
  display_name: 'Supermercado y alimentación',
  aliases: ['compra', 'súper'],
  quick_order: 1,
});
const bars = category('Restaurantes y Bares', {
  display_name: 'Bares y restaurantes',
  description: 'Cafés, copas y comedor.',
  aliases: ['cena', 'menú'],
  quick_order: 2,
});
const digital = category('Suscripciones', {
  description: 'Cuotas de vídeo, aplicaciones y nube.',
  aliases: ['almacenamiento'],
});
const home = category('Vivienda', { display_name: 'Alquiler e hipoteca', quick_order: 3 });
const furniture = category('Muebles y hogar', { aliases: ['vivienda'] });
const former = category('Ocio y Cenas', { selectable: false, budgetable: false });
const mine = category('Ágora', { is_custom: true });
const all = [mine, food, former, furniture, bars, digital, home];
const names = (categories: Category[]) => categories.map((each) => each.name);

it('shows the name for the user, or the internal one with a former server', () => {
  assert.equal(categoryLabel(food), 'Supermercado y alimentación');
  assert.equal(categoryLabel({ name: 'Ropa' }), 'Ropa');
});

it('a former category is only offered where it already is', () => {
  assert.ok(!names(selectableCategories(all)).includes('Ocio y Cenas'));
  assert.ok(names(selectableCategories(all, former.id)).includes('Ocio y Cenas'));
});

it('only some can have a budget', () => {
  const salary = category('Nómina', { type: 'income' });
  assert.deepEqual(names(budgetableCategories([salary, former, food])), ['Alimentación']);
});

it('puts the suggestion first, and each category only once', () => {
  const offered = selectableCategories(all);
  const { pinned, usual, rest } = groupCategories(offered, bars.id, bars.id);
  assert.deepEqual(names(pinned), ['Restaurantes y Bares']);
  assert.deepEqual(names(usual), ['Alimentación', 'Vivienda']);
  assert.deepEqual(names(rest), ['Ágora', 'Muebles y hogar', 'Suscripciones']);
});

it('keeps the current one in sight, without moving the usual ones', () => {
  const offered = selectableCategories(all);
  assert.deepEqual(names(groupCategories(offered, bars.id, mine.id).pinned), [
    'Restaurantes y Bares',
    'Ágora',
  ]);
  const { pinned, usual } = groupCategories(offered, 'gone', bars.id);
  assert.deepEqual(names(pinned), []);
  assert.deepEqual(names(usual), ['Alimentación', 'Restaurantes y Bares', 'Vivienda']);
});

it('with a former server, which has no usual ones, it shows all of them', () => {
  const { usual, rest } = groupCategories([category('Ropa'), category('Ocio')]);
  assert.deepEqual([names(usual), names(rest)], [['Ocio', 'Ropa'], []]);
});

it('finds a category by the start of the words, without accents', () => {
  const find = (query: string) => names(searchCategories(selectableCategories(all), query));
  assert.deepEqual(find('cena'), ['Restaurantes y Bares']);
  assert.deepEqual(find('almacena'), ['Suscripciones']);
  assert.deepEqual(find('SUPER'), ['Alimentación']);
  assert.deepEqual(find('nube'), ['Suscripciones']);
  assert.deepEqual(find('agora'), ['Ágora']);
  // The former name finds both, and first the one that is called so.
  assert.deepEqual(find('vivienda'), ['Vivienda', 'Muebles y hogar']);
  // What is in the title goes before what is only an example.
  assert.deepEqual(find('restaurantes bar'), ['Restaurantes y Bares']);
  assert.deepEqual(find('restaurantes cine'), []);
  assert.deepEqual(find('xyz'), []);
  assert.equal(find('  ').length, all.length - 1);
});
