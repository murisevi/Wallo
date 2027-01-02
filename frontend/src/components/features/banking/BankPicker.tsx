'use client';

import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ExternalLink, Globe, Loader2, Search } from 'lucide-react';
import { BankLogo } from '@/components/features/banking/BankLogo';
import { useBankTrip } from '@/hooks/useBankTrip';
import { useInstitutions } from '@/hooks/useConnections';
import { useDialogOperation } from '@/components/features/ModalDialog';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { bankingApi } from '@/lib/api';
import type { BankReturnPath } from '@/lib/banking-state';
import {
  ALL_COUNTRIES,
  DEFAULT_BANK_COUNTRY,
  ENABLE_BANKING_COUNTRIES,
  ENABLE_BANKING_CP_URL,
  countryName,
  filterAndSortInstitutions,
  institutionKey,
} from '@/lib/countries';
import type { BankInstitution } from '@/types';

interface BankPickerProps {
  /** Layout: 'grid' for /banking/connect, 'list' for the Settings modal. */
  variant: 'grid' | 'list';
  /** Where to redirect after a successful bank callback. */
  returnTo?: BankReturnPath;
}

export function BankPicker({ variant, returnTo = '/dashboard' }: BankPickerProps) {
  const [country, setCountry] = useState<string>(DEFAULT_BANK_COUNTRY);
  const [search, setSearch] = useState('');
  const [connectingKey, setConnectingKey] = useState<string | null>(null);
  const { problem } = useAmountText();
  const goToBank = useBankTrip(returnTo);
  const [isAsking, setIsAsking] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);

  // Until its page is known. Then the bank takes over, and on an iPhone with the app installed
  // it opens on top: when the user closes it, this window has to let them go. Going back leaves
  // this page, and with it the trip to the bank.
  useDialogOperation(isAsking && 'Abriendo la página del banco…', true);

  const {
    data: institutions,
    isLoading,
    isError,
    error,
    refetch,
  } = useInstitutions(country);

  const banks = useMemo(
    () => filterAndSortInstitutions(institutions ?? [], search),
    [institutions, search],
  );

  useEffect(() => {
    // Going back from the bank may bring this page as it was left: waiting for it.
    function handleShow(event: PageTransitionEvent) {
      if (event.persisted) setConnectingKey(null);
    }
    window.addEventListener('pageshow', handleShow);
    return () => window.removeEventListener('pageshow', handleShow);
  }, []);

  async function handleConnect(bank: BankInstitution) {
    const key = institutionKey(bank);
    setConnectingKey(key);
    setConnectError(null);
    setIsAsking(true);
    try {
      await goToBank(() => bankingApi.connect(bank.name, bank.country));
    } catch (err) {
      setConnectError(err instanceof Error ? err.message : 'Error al conectar con el banco.');
      setConnectingKey(null);
    } finally {
      setIsAsking(false);
    }
  }

  const trimmedSearch = search.trim();
  const canSearchAllCountries = country !== ALL_COUNTRIES && trimmedSearch.length > 0;
  const isGrid = variant === 'grid';

  return (
    <div className={isGrid ? 'space-y-6' : 'space-y-3'}>
      {/* Country selector + search */}
      <div className={isGrid ? 'grid gap-3 sm:grid-cols-[220px_1fr]' : 'space-y-2.5'}>
        <div className="relative">
          <Globe
            size={15}
            className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#5d605f]"
          />
          <select
            aria-label="País del banco"
            value={country}
            onChange={(e) => {
              setCountry(e.target.value);
              setConnectError(null);
            }}
            disabled={connectingKey !== null}
            className={`w-full appearance-none rounded-xl pr-9 pl-10 text-sm font-medium text-[#303333] outline-none transition-all disabled:opacity-60 ${
              isGrid
                ? 'bg-[#f3f4f3] py-3 ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/25'
                : 'bg-[#F5F5F5] py-2.5 focus:ring-2 focus:ring-[#0060ad]/20'
            }`}
          >
            <option value={ALL_COUNTRIES}>Todos los países (Europa)</option>
            {ENABLE_BANKING_COUNTRIES.map((option) => (
              <option key={option.code} value={option.code}>
                {option.name} ({option.code})
              </option>
            ))}
          </select>
          <ChevronDown
            size={14}
            className="pointer-events-none absolute right-3.5 top-1/2 -translate-y-1/2 text-[#5d605f]"
          />
        </div>

        <div className="relative">
          <Search
            size={15}
            className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-[#5d605f]"
          />
          <input
            type="text"
            placeholder="Buscar banco…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className={`w-full rounded-xl pr-4 pl-10 text-sm text-[#303333] placeholder:text-[#5d605f]/60 outline-none transition-all ${
              isGrid
                ? 'bg-[#f3f4f3] py-3 ring-1 ring-transparent focus:ring-2 focus:ring-[#0060ad]/25'
                : 'bg-[#F5F5F5] py-2.5 focus:ring-2 focus:ring-[#0060ad]/20'
            }`}
          />
        </div>
      </div>

      {/* Connect action error */}
      {connectError && (
        <div
          className={`rounded-xl bg-red-50 text-red-700 ${
            isGrid ? 'px-5 py-4 text-sm' : 'px-4 py-2.5 text-xs'
          }`}
        >
          {problem(connectError)}
        </div>
      )}

      {/* Results */}
      <div className={isGrid ? undefined : 'max-h-72 overflow-y-auto pr-0.5 movil:max-h-none movil:overflow-visible'}>
        {isLoading ? (
          <div className={`flex flex-col items-center justify-center gap-2 ${isGrid ? 'py-16' : 'py-10'}`}>
            <Loader2 size={isGrid ? 28 : 22} className="animate-spin text-[#0060ad]" />
            {country === ALL_COUNTRIES && (
              <p className="text-xs text-[#5d605f]">Cargando bancos europeos…</p>
            )}
          </div>
        ) : isError ? (
          <div className="rounded-2xl bg-red-50 px-5 py-6 text-center">
            <p className="text-sm font-semibold text-red-700">
              No se pudieron cargar los bancos.
            </p>
            <p className="mt-1 text-xs text-red-600">
              {problem(error instanceof Error ? error.message : 'Error desconocido')}
            </p>
            <button
              type="button"
              onClick={() => refetch()}
              className="mt-4 rounded-xl bg-red-100 px-4 py-2 text-xs font-semibold text-red-700 hover:bg-red-200 transition-colors"
            >
              Reintentar
            </button>
          </div>
        ) : banks.length === 0 ? (
          <div className={`text-center ${isGrid ? 'py-14' : 'py-8'}`}>
            <p className="text-sm text-[#5d605f]">
              {trimmedSearch
                ? country === ALL_COUNTRIES
                  ? `No se encontraron bancos para «${trimmedSearch}».`
                  : `No se encontraron bancos para «${trimmedSearch}» en ${countryName(country)}.`
                : 'No hay bancos disponibles.'}
            </p>
            {canSearchAllCountries && (
              <button
                type="button"
                onClick={() => setCountry(ALL_COUNTRIES)}
                className="mt-3 inline-flex items-center gap-1.5 rounded-xl bg-[#0060ad]/10 px-4 py-2 text-xs font-semibold text-[#0060ad] hover:bg-[#0060ad]/15 transition-colors"
              >
                <Globe size={13} />
                Buscar «{trimmedSearch}» en todos los países
              </button>
            )}
          </div>
        ) : isGrid ? (
          <div className="grid gap-3 sm:grid-cols-2">
            {banks.map((bank) => {
              const key = institutionKey(bank);
              const isConnecting = connectingKey === key;
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => handleConnect(bank)}
                  disabled={connectingKey !== null}
                  className="flex items-center gap-4 rounded-2xl bg-white px-5 py-4 text-left shadow-card-md transition-all hover:shadow-card-lg disabled:opacity-60"
                >
                  <BankLogo logo={bank.logo} size={36} />

                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-bold text-[#303333]">{bank.name}</p>
                    <p className="mt-0.5 text-xs text-[#5d605f]">
                      {countryName(bank.country)} ({bank.country.toUpperCase()})
                    </p>
                  </div>

                  {isConnecting ? (
                    <Loader2 size={15} className="shrink-0 animate-spin text-[#0060ad]" />
                  ) : (
                    <span className="shrink-0 rounded-full bg-[#f3f4f3] px-2 py-0.5 text-[11px] font-semibold text-[#5d605f]">
                      {bank.country.toUpperCase()}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        ) : (
          <div className="space-y-1 pt-0.5">
            {banks.map((bank) => {
              const key = institutionKey(bank);
              const isConnecting = connectingKey === key;
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => handleConnect(bank)}
                  disabled={connectingKey !== null}
                  className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left hover:bg-[#F5F5F5] disabled:opacity-60 transition-colors"
                >
                  <BankLogo logo={bank.logo} size={28} />
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-[#1a1a1a]">
                    {bank.name}
                  </span>
                  <span className="shrink-0 rounded-full bg-gray-100 px-2 py-0.5 text-[11px] font-semibold text-gray-500">
                    {bank.country.toUpperCase()}
                  </span>
                  {isConnecting && (
                    <Loader2 size={14} className="shrink-0 animate-spin text-[#0060ad]" />
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Restricted Mode helper note */}
      <p className="flex flex-wrap items-center gap-1 text-xs text-[#5d605f]">
        <span>
          ¿Usas Enable Banking personal? Recuerda vincular antes tu cuenta en el
        </span>
        <a
          href={ENABLE_BANKING_CP_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-0.5 font-semibold text-[#0060ad] hover:underline"
        >
          Control Panel de Enable Banking
          <ExternalLink size={11} />
        </a>
        <span>.</span>
      </p>
    </div>
  );
}
