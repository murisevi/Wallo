import type { BankInstitution } from '@/types';

export const ALL_COUNTRIES = 'ALL' as const;
export const DEFAULT_BANK_COUNTRY = 'ES' as const;
export const ENABLE_BANKING_CP_URL = 'https://enablebanking.com/cp/applications';

export interface BankCountryOption {
  code: string;
  name: string;
}

/**
 * European countries supported by Enable Banking (EEA + UK).
 * Spain appears first as the default; the rest are sorted alphabetically in Spanish.
 */
export const ENABLE_BANKING_COUNTRIES: readonly BankCountryOption[] = [
  { code: 'ES', name: 'España' },
  { code: 'DE', name: 'Alemania' },
  { code: 'AT', name: 'Austria' },
  { code: 'BE', name: 'Bélgica' },
  { code: 'BG', name: 'Bulgaria' },
  { code: 'CY', name: 'Chipre' },
  { code: 'HR', name: 'Croacia' },
  { code: 'DK', name: 'Dinamarca' },
  { code: 'SK', name: 'Eslovaquia' },
  { code: 'SI', name: 'Eslovenia' },
  { code: 'EE', name: 'Estonia' },
  { code: 'FI', name: 'Finlandia' },
  { code: 'FR', name: 'Francia' },
  { code: 'GR', name: 'Grecia' },
  { code: 'HU', name: 'Hungría' },
  { code: 'IE', name: 'Irlanda' },
  { code: 'IS', name: 'Islandia' },
  { code: 'IT', name: 'Italia' },
  { code: 'LV', name: 'Letonia' },
  { code: 'LI', name: 'Liechtenstein' },
  { code: 'LT', name: 'Lituania' },
  { code: 'LU', name: 'Luxemburgo' },
  { code: 'MT', name: 'Malta' },
  { code: 'NO', name: 'Noruega' },
  { code: 'NL', name: 'Países Bajos' },
  { code: 'PL', name: 'Polonia' },
  { code: 'PT', name: 'Portugal' },
  { code: 'GB', name: 'Reino Unido' },
  { code: 'CZ', name: 'República Checa' },
  { code: 'RO', name: 'Rumanía' },
  { code: 'SE', name: 'Suecia' },
];

const COUNTRY_NAME_BY_CODE = new Map(
  ENABLE_BANKING_COUNTRIES.map((country) => [country.code, country.name]),
);

/** Return the Spanish display name for an ISO-2 country code, or the code itself. */
export function countryName(code: string): string {
  const upper = code.trim().toUpperCase();
  if (upper === ALL_COUNTRIES) return 'Todos los países';
  return COUNTRY_NAME_BY_CODE.get(upper) ?? upper;
}

/** The address of a logo if it can be shown, or null. The provider sends it as it is. */
export function usableLogo(logo: string | null): string | null {
  return logo && URL.canParse(logo) && new URL(logo).protocol === 'https:' ? logo : null;
}

/** Unique identifier for a bank + country pair (the same name can exist in several countries). */
export function institutionKey(bank: Pick<BankInstitution, 'name' | 'country'>): string {
  return `${bank.country.toUpperCase()}::${bank.name}`;
}

/** Fold case, accents, and Nordic/German letters so bank search matches forgivingly. */
export function normalizeBankSearch(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/ø/g, 'o')
    .replace(/æ/g, 'ae')
    .replace(/å/g, 'a')
    .replace(/ß/g, 'ss')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

/** Filter institutions by search text and sort alphabetically by name, then country. */
export function filterAndSortInstitutions(
  institutions: readonly BankInstitution[],
  search: string,
): BankInstitution[] {
  const query = normalizeBankSearch(search);
  const filtered = query
    ? institutions.filter((bank) => normalizeBankSearch(bank.name).includes(query))
    : [...institutions];

  return filtered.sort(
    (a, b) =>
      a.name.localeCompare(b.name, 'es', { sensitivity: 'base' }) ||
      a.country.localeCompare(b.country, 'en'),
  );
}
