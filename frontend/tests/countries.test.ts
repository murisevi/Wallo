import assert from 'node:assert/strict';
import { it } from 'node:test';
import {
  ALL_COUNTRIES,
  countryName,
  filterAndSortInstitutions,
  institutionKey,
  normalizeBankSearch,
  usableLogo,
} from '@/lib/countries';
import type { BankInstitution } from '@/types';

const SAMPLE: BankInstitution[] = [
  { name: 'Danske Bank', country: 'FI', logo: null },
  { name: 'Danske Bank', country: 'DK', logo: null },
  { name: 'CaixaBank', country: 'ES', logo: null },
  { name: 'Nørresundby Bank', country: 'DK', logo: null },
  { name: 'Ábanca', country: 'ES', logo: null },
  { name: 'Ålandsbanken', country: 'FI', logo: null },
];

it('normalizes accents and Nordic characters for forgiving bank search', () => {
  assert.equal(normalizeBankSearch('  Nørresundby  '), 'norresundby');
  assert.equal(normalizeBankSearch('Ålandsbanken'), 'alandsbanken');
  assert.equal(normalizeBankSearch('Sæby Bank'), 'saeby bank');
  assert.equal(normalizeBankSearch('Ábanca'), 'abanca');
});

it('sorts alphabetically by name and breaks ties by country', () => {
  const sorted = filterAndSortInstitutions(SAMPLE, '');
  assert.deepEqual(
    sorted.map((b) => `${b.name} (${b.country})`),
    [
      'Ábanca (ES)',
      'Ålandsbanken (FI)',
      'CaixaBank (ES)',
      'Danske Bank (DK)',
      'Danske Bank (FI)',
      'Nørresundby Bank (DK)',
    ],
  );
});

it('filters multi-country banks and matches Nordic names typed in ASCII', () => {
  const danske = filterAndSortInstitutions(SAMPLE, 'danske');
  assert.deepEqual(
    danske.map((b) => institutionKey(b)),
    ['DK::Danske Bank', 'FI::Danske Bank'],
  );

  const nordic = filterAndSortInstitutions(SAMPLE, 'norresundby');
  assert.deepEqual(
    nordic.map((b) => b.name),
    ['Nørresundby Bank'],
  );
});

it('resolves Spanish country names and ALL label', () => {
  assert.equal(countryName('dk'), 'Dinamarca');
  assert.equal(countryName('ES'), 'España');
  assert.equal(countryName(ALL_COUNTRIES), 'Todos los países');
  assert.equal(countryName('xx'), 'XX');
});

it('only shows the logos that can be downloaded safely', () => {
  const logo = 'https://enablebanking.com/brands/ES/Banco%20Santander/';
  assert.equal(usableLogo(logo), logo);
  for (const value of [null, '', 'logo.png', '//cdn.test/a.png', 'http://banco.test/a.png', 'javascript:alert(1)']) {
    assert.equal(usableLogo(value), null);
  }
});
