'use client';

import { useState, type FormEvent } from 'react';
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Lock,
  ShieldCheck,
  AlertCircle,
} from 'lucide-react';
import { useAmountText } from '@/hooks/useHiddenAmounts';
import { useConnectBroker } from '@/hooks/useInvestments';
import { validateQueryId, validateToken } from './format';

const STEPS = [
  { number: 1, title: 'Activa Flex Web Service' },
  { number: 2, title: 'Crea la consulta' },
  { number: 3, title: 'Pega tus datos' },
] as const;

const MANUAL_SECTIONS: {
  spanish: string;
  english: string;
  detail: string;
}[] = [
  {
    spanish: 'Información de la cuenta',
    english: 'Account Information',
    detail:
      'Solo ID de cuenta (Account ID), Alias (Account Alias), Divisa (Currency), Tipo de cuenta (Account Type) y Fecha de apertura (Date Opened). No incluyas nombre ni correo.',
  },
  {
    spanish: 'Resumen del NAV en divisa base',
    english: 'Net Asset Value (NAV) Summary in Base',
    detail: 'Seleccionar todo (Select All).',
  },
  {
    spanish: 'Cambio en el NAV',
    english: 'Change in NAV',
    detail: 'Seleccionar todo (Select All, incluye TWR).',
  },
  {
    spanish: 'Posiciones abiertas',
    english: 'Open Positions',
    detail: 'Opción Resumen (Summary) y Seleccionar todo (Select All).',
  },
  {
    spanish: 'Operaciones',
    english: 'Trades',
    detail: 'Opción Ejecución (Execution) y Seleccionar todo (Select All).',
  },
  {
    spanish: 'Transacciones de efectivo',
    english: 'Cash Transactions',
    detail: 'Todos los tipos, opción Detalle (Detail) y Seleccionar todo (Select All).',
  },
  {
    spanish: 'Transferencias',
    english: 'Transfers',
    detail: 'Seleccionar todo (Select All).',
  },
  {
    spanish: 'Dividendos devengados pendientes',
    english: 'Open Dividend Accruals',
    detail: 'Seleccionar todo (Select All).',
  },
  {
    spanish: 'Tipos de cambio',
    english: 'Currency Conversion Rates',
    detail:
      'Activa «Incluir tipos de cambio: Sí» (Include Currency Rates: Yes) en la configuración general, o selecciona toda la sección si aparece aparte.',
  },
];

const GENERAL_SETTINGS: { label: string; value: string }[] = [
  { label: 'Formato (Format)', value: 'XML' },
  { label: 'Periodo (Period)', value: 'Últimos 365 días naturales (Last 365 Calendar Days)' },
  { label: 'Formato de fecha (Date Format)', value: 'yyyyMMdd' },
  { label: 'Formato de hora (Time Format)', value: 'HHmmss' },
  { label: 'Separador fecha/hora (Date/Time Separator)', value: '; (punto y coma)' },
  { label: 'Incluir tipos de cambio (Include Currency Rates)', value: 'Sí (Yes)' },
  {
    label: 'Mostrar alias en lugar de ID de cuenta (Display Account Alias in Place of Account ID)',
    value: 'No',
  },
  { label: 'Desglosar por día (Breakout by Day)', value: 'No' },
];

export function ConnectWizard() {
  const { problem } = useAmountText();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [token, setToken] = useState('');
  const [queryId, setQueryId] = useState('');
  const [expiresAt, setExpiresAt] = useState('');
  const [validationError, setValidationError] = useState<string | null>(null);

  const connect = useConnectBroker();

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setValidationError(null);

    const trimmedToken = token.trim();
    const trimmedQueryId = queryId.trim();

    const tokenErr = validateToken(trimmedToken);
    if (tokenErr) {
      setValidationError(tokenErr);
      return;
    }

    const queryErr = validateQueryId(trimmedQueryId);
    if (queryErr) {
      setValidationError(queryErr);
      return;
    }

    connect.mutate(
      {
        token: trimmedToken,
        query_id: trimmedQueryId,
        token_expires_at: expiresAt || null,
      },
      // Once saved it is not kept here. Until then, the user may have to send it again.
      { onSuccess: () => setToken('') },
    );
  }

  const errorMessage =
    validationError ??
    (connect.isError
      ? connect.error instanceof Error
        ? connect.error.message
        : 'No se pudo conectar con Interactive Brokers.'
      : null);

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-[#303333] sm:text-3xl">
            Conecta Interactive Brokers
          </h1>
          <p className="mt-1 text-sm text-[#5d605f]">
            Importa tu cartera en solo lectura mediante el Flex Web Service.
          </p>
        </div>
        <span className="text-xs font-semibold uppercase tracking-wider text-[#5d605f]">
          Paso {step} de 3
        </span>
      </div>

      {/* Stepper */}
      <div className="rounded-3xl bg-white p-5 shadow-card sm:p-8">
        <ol className="mb-8 grid grid-cols-1 gap-3 sm:grid-cols-3">
          {STEPS.map((item) => {
            const done = step > item.number;
            const current = step === item.number;
            return (
              <li key={item.number}>
                <button
                  type="button"
                  onClick={() => setStep(item.number)}
                  className={`flex w-full items-center gap-3 rounded-2xl px-4 py-3 text-left transition-colors ${
                    current
                      ? 'bg-[#e8f0f8] text-[#0060ad]'
                      : done
                        ? 'bg-[#f3f4f3] text-[#303333] hover:bg-[#edeeed]'
                        : 'bg-[#faf9f8] text-[#5d605f] hover:bg-[#f3f4f3]'
                  }`}
                >
                  <span
                    className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      done
                        ? 'bg-[#216c36] text-white'
                        : current
                          ? 'bg-[#0060ad] text-white'
                          : 'bg-white text-[#5d605f]'
                    }`}
                  >
                    {done ? <Check size={14} /> : item.number}
                  </span>
                  <span className="text-sm font-semibold leading-tight">{item.title}</span>
                </button>
              </li>
            );
          })}
        </ol>

        {/* Step 1 */}
        {step === 1 && (
          <div className="space-y-6">
            <div>
              <h2 className="text-lg font-bold text-[#303333]">
                1. Activa Flex Web Service y genera un token
              </h2>
              <p className="mt-1 text-sm text-[#5d605f]">
                Hazlo desde la web de Client Portal de Interactive Brokers (no desde la app móvil).
              </p>
            </div>

            <ol className="space-y-3 rounded-2xl bg-[#f3f4f3] p-5 text-sm text-[#303333]">
              <li className="flex gap-3">
                <span className="font-bold text-[#0060ad]">1.</span>
                <span>
                  Entra en <strong>Rendimiento e informes ▸ Consultas Flex</strong>{' '}
                  <span className="text-[#5d605f]">(Performance &amp; Reports ▸ Flex Queries)</span>.
                </span>
              </li>
              <li className="flex gap-3">
                <span className="font-bold text-[#0060ad]">2.</span>
                <span>
                  Abre el engranaje de{' '}
                  <strong>Configuración del servicio web Flex</strong>{' '}
                  <span className="text-[#5d605f]">(Flex Web Service Configuration)</span> y activa el servicio.
                </span>
              </li>
              <li className="flex gap-3">
                <span className="font-bold text-[#0060ad]">3.</span>
                <span>
                  Pulsa <strong>Generar un nuevo token</strong>{' '}
                  <span className="text-[#5d605f]">(Generate A New Token)</span>, elige caducidad de{' '}
                  <strong>1 año</strong> y <strong>deja vacía la dirección IP</strong>.
                </span>
              </li>
              <li className="flex gap-3">
                <span className="font-bold text-[#0060ad]">4.</span>
                <span>
                  Copia el token y apunta su fecha de caducidad.
                </span>
              </li>
            </ol>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
              <button
                type="button"
                onClick={() => setStep(3)}
                className="text-sm font-medium text-[#5d605f] hover:text-[#0060ad] transition-colors"
              >
                Ya tengo mi token e ID de consulta
              </button>
              <button
                type="button"
                onClick={() => setStep(2)}
                className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-6 py-2.5 text-sm font-semibold text-white hover:opacity-95 transition-opacity"
              >
                Siguiente: crear consulta
                <ChevronRight size={16} />
              </button>
            </div>
          </div>
        )}

        {/* Step 2 */}
        {step === 2 && (
          <div className="space-y-6">
            <div>
              <h2 className="text-lg font-bold text-[#303333]">
                2. Crea la consulta de actividad «Wallo»
              </h2>
              <p className="mt-1 text-sm text-[#5d605f]">
                En <strong>Consultas Flex ▸ Consulta Flex de actividad</strong>{' '}
                (Activity Flex Query), pulsa <strong>+</strong>, llámala{' '}
                <code className="rounded bg-[#f3f4f3] px-1.5 py-0.5 font-mono text-xs text-[#303333]">
                  Wallo
                </code>{' '}
                y marca estas 9 secciones. Usa «Seleccionar todo» donde se indica para ir más rápido.
              </p>
            </div>

            <div className="space-y-2.5">
              {MANUAL_SECTIONS.map((section, idx) => (
                <div
                  key={section.english}
                  className="rounded-2xl bg-[#f3f4f3] px-4 py-3 text-sm"
                >
                  <div className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-bold text-[#0060ad]">{idx + 1}.</span>
                    <span className="font-semibold text-[#303333]">{section.spanish}</span>
                    <span className="text-xs text-[#5d605f]">({section.english})</span>
                  </div>
                  <p className="mt-1 pl-5 text-xs leading-relaxed text-[#5d605f]">
                    {section.detail}
                  </p>
                </div>
              ))}
            </div>

            <div className="rounded-2xl bg-[#faf9f8] p-4 ring-1 ring-[#b0b2b1]/15">
              <h3 className="text-xs font-bold uppercase tracking-wider text-[#5d605f]">
                Ajustes generales (al final del formulario)
              </h3>
              <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 text-xs sm:grid-cols-2">
                {GENERAL_SETTINGS.map((setting) => (
                  <div key={setting.label} className="flex flex-col">
                    <dt className="text-[#5d605f]">{setting.label}</dt>
                    <dd className="font-semibold text-[#303333]">{setting.value}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-3 text-xs text-[#5d605f]">
                Pulsa <strong>Guardar</strong> dentro de cada sección y luego{' '}
                <strong>Continuar ▸ Guardar</strong> al final. Después pulsa el icono de información{' '}
                <strong>(i)</strong> junto a «Wallo» para copiar el <strong>ID de consulta</strong>{' '}
                (Query ID).
              </p>
            </div>

            <div className="flex items-center justify-between gap-3 pt-2">
              <button
                type="button"
                onClick={() => setStep(1)}
                className="inline-flex items-center gap-1.5 rounded-full bg-[#f3f4f3] px-5 py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors"
              >
                <ChevronLeft size={16} />
                Anterior
              </button>
              <button
                type="button"
                onClick={() => setStep(3)}
                className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-6 py-2.5 text-sm font-semibold text-white hover:opacity-95 transition-opacity"
              >
                Siguiente: pegar datos
                <ChevronRight size={16} />
              </button>
            </div>
          </div>
        )}

        {/* Step 3 */}
        {step === 3 && (
          <form onSubmit={handleSubmit} className="space-y-5" autoComplete="off">
            <div>
              <h2 className="text-lg font-bold text-[#303333]">3. Pega tus datos de acceso</h2>
              <p className="mt-1 text-sm text-[#5d605f]">
                Comprobaremos las credenciales contra Interactive Brokers y empezaremos a importar tu historial.
              </p>
            </div>

            {errorMessage && (
              <div
                role="alert"
                className="flex items-start gap-2.5 rounded-2xl bg-red-50 px-4 py-3 text-sm text-red-700"
              >
                <AlertCircle size={18} className="mt-0.5 shrink-0" />
                <span>{problem(errorMessage)}</span>
              </div>
            )}

            <fieldset
              disabled={connect.isPending}
              className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2"
            >
              <div className="sm:col-span-2">
                <label
                  htmlFor="ibkr-token"
                  className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
                >
                  Token Flex
                </label>
                <input
                  id="ibkr-token"
                  name="ibkr-flex-token"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  inputMode="numeric"
                  required
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  placeholder="Solo números (entre 10 y 64 dígitos)"
                  className="mt-1.5 w-full rounded-2xl bg-white px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/25 focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
                />
              </div>

              <div>
                <label
                  htmlFor="ibkr-query-id"
                  className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
                >
                  ID de consulta (Query ID)
                </label>
                <input
                  id="ibkr-query-id"
                  name="ibkr-query-id"
                  type="text"
                  autoComplete="off"
                  inputMode="numeric"
                  required
                  value={queryId}
                  onChange={(e) => setQueryId(e.target.value)}
                  placeholder="Ej. 1760185"
                  className="mt-1.5 w-full rounded-2xl bg-white px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/25 focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
                />
              </div>

              <div>
                <label
                  htmlFor="ibkr-expires-at"
                  className="block text-xs font-semibold uppercase tracking-wider text-[#5d605f]"
                >
                  Caducidad del token (opcional)
                </label>
                <input
                  id="ibkr-expires-at"
                  name="ibkr-expires-at"
                  type="date"
                  value={expiresAt}
                  onChange={(e) => setExpiresAt(e.target.value)}
                  className="mt-1.5 w-full rounded-2xl bg-white px-4 py-3 text-sm text-[#303333] ring-1 ring-[#b0b2b1]/25 focus:outline-none focus:ring-4 focus:ring-[#0060ad]/20"
                />
                <p className="mt-1 text-xs text-[#5d605f]">
                  Si la indicas, Wallo te avisará 30 días antes de que caduque.
                </p>
              </div>
            </fieldset>

            <div className="flex items-center gap-2.5 rounded-2xl bg-[#f3f4f3] px-4 py-3 text-xs text-[#5d605f]">
              <Lock size={15} className="shrink-0 text-[#0060ad]" />
              <span>
                Es un acceso de solo lectura. Wallo no puede operar ni mover dinero.
              </span>
            </div>

            <div className="flex items-center justify-between gap-3 pt-2">
              <button
                type="button"
                onClick={() => setStep(2)}
                className="inline-flex items-center gap-1.5 rounded-full bg-[#f3f4f3] px-5 py-2.5 text-sm font-medium text-[#303333] hover:bg-[#edeeed] transition-colors"
              >
                <ChevronLeft size={16} />
                Anterior
              </button>
              <button
                type="submit"
                disabled={connect.isPending}
                className="inline-flex items-center gap-2 rounded-full bg-gradient-to-br from-[#0060ad] to-[#68abff] px-7 py-2.5 text-sm font-semibold text-white hover:opacity-95 disabled:opacity-60 transition-opacity"
              >
                <ShieldCheck size={16} />
                {connect.isPending ? 'Comprobando…' : 'Conectar'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
