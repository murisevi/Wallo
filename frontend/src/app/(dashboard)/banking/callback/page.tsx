'use client';

import { Suspense } from 'react';
import { useSearchParams } from 'next/navigation';
import { CheckCircle, ExternalLink, Loader2, XCircle } from 'lucide-react';
import Link from 'next/link';
import { useBankCallback } from '@/hooks/useBankCallback';
import { ENABLE_BANKING_CP_URL } from '@/lib/countries';

/** Back to the page that started the connection (e.g. /settings), or to the dashboard. */
function returnDestination(): string {
  const returnTo = sessionStorage.getItem('wallo:banking_return_to') ?? '/dashboard';
  sessionStorage.removeItem('wallo:banking_return_to');
  return `${returnTo}?connected=1`;
}

// useSearchParams must be inside a Suspense boundary in Next.js 14.
function CallbackContent() {
  const code = useSearchParams().get('code');
  const { status, errorMsg, noAccounts } = useBankCallback(code, returnDestination);

  if (status === 'loading') {
    return (
      <div className="flex flex-col items-center gap-4 py-16 text-center">
        <Loader2 size={44} className="animate-spin text-amber-500" />
        <p className="text-base font-bold text-[#303333]">Conectando con tu banco…</p>
        <p className="text-sm text-[#5d605f]">Esto puede tardar unos segundos.</p>
      </div>
    );
  }

  if (status === 'success') {
    return (
      <div className="flex flex-col items-center gap-4 py-16 text-center">
        <CheckCircle size={44} className="text-[#166534]" />
        <p className="text-base font-bold text-[#303333]">¡Banco conectado correctamente!</p>
        <p className="text-sm text-[#5d605f]">Redirigiendo al panel…</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-4 px-6 py-16 text-center">
      <XCircle size={44} className="text-red-400" />
      <div>
        <p className="text-base font-bold text-[#303333]">No se pudo completar la conexión</p>
        {errorMsg && <p className="mt-1 text-sm text-red-500">{errorMsg}</p>}
        {noAccounts && (
          <a
            href={ENABLE_BANKING_CP_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-[#0060ad] hover:underline"
          >
            Abrir Control Panel de Enable Banking
            <ExternalLink size={12} />
          </a>
        )}
      </div>
      <div className="mt-2 flex gap-3">
        <Link
          href="/banking/connect"
          className="rounded-full bg-gradient-to-r from-amber-500 to-amber-600 px-6 py-2.5 text-sm font-bold text-white hover:from-amber-400 hover:to-amber-500 transition-all"
        >
          Reintentar
        </Link>
        <Link
          href="/dashboard"
          className="rounded-full bg-[#f3f4f3] px-6 py-2.5 text-sm font-semibold text-[#303333] hover:bg-[#edeeed] transition-colors"
        >
          Ir al panel
        </Link>
      </div>
    </div>
  );
}

export default function CallbackPage() {
  return (
    <div className="mx-auto max-w-md">
      <div className="overflow-hidden rounded-3xl bg-white shadow-card-lg">
        <Suspense
          fallback={
            <div className="flex flex-col items-center gap-4 py-16">
              <Loader2 size={44} className="animate-spin text-amber-500" />
            </div>
          }
        >
          <CallbackContent />
        </Suspense>
      </div>
    </div>
  );
}
