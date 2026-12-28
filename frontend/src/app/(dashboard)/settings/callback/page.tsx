'use client';

import { Suspense } from 'react';
import { useSearchParams } from 'next/navigation';
import { CheckCircle, ExternalLink, Loader2, XCircle } from 'lucide-react';
import Link from 'next/link';
import { useBankCallback } from '@/hooks/useBankCallback';
import { ENABLE_BANKING_CP_URL } from '@/lib/countries';

const settingsDestination = () => '/settings?connected=1';

function CallbackContent() {
  const code = useSearchParams().get('code');
  const { status, errorMsg, noAccounts } = useBankCallback(code, settingsDestination);

  if (status === 'loading') {
    return (
      <div className="flex flex-col items-center gap-4 py-16 text-center">
        <Loader2 size={44} className="animate-spin text-[#8B1A1A]" />
        <p className="text-base font-bold text-[#1a1a1a]">Conectando con tu banco…</p>
        <p className="text-sm text-gray-500">Esto puede tardar unos segundos.</p>
      </div>
    );
  }

  if (status === 'success') {
    return (
      <div className="flex flex-col items-center gap-4 py-16 text-center">
        <CheckCircle size={44} className="text-green-600" />
        <p className="text-base font-bold text-[#1a1a1a]">¡Banco conectado correctamente!</p>
        <p className="text-sm text-gray-500">Redirigiendo a Configuración…</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col items-center gap-4 px-6 py-16 text-center">
      <XCircle size={44} className="text-red-400" />
      <div>
        <p className="text-base font-bold text-[#1a1a1a]">No se pudo completar la conexión</p>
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
          href="/settings"
          className="rounded-full bg-[#8B1A1A] px-6 py-2.5 text-sm font-bold text-white hover:bg-[#7a1616] transition-colors"
        >
          Volver a Configuración
        </Link>
        <Link
          href="/dashboard"
          className="rounded-full bg-[#F5F5F5] px-6 py-2.5 text-sm font-semibold text-[#1a1a1a] hover:bg-gray-200 transition-colors"
        >
          Ir al panel
        </Link>
      </div>
    </div>
  );
}

export default function SettingsCallbackPage() {
  return (
    <div className="mx-auto max-w-md">
      <div className="overflow-hidden rounded-3xl bg-white shadow-card-lg">
        <Suspense
          fallback={
            <div className="flex flex-col items-center gap-4 py-16">
              <Loader2 size={44} className="animate-spin text-[#8B1A1A]" />
            </div>
          }
        >
          <CallbackContent />
        </Suspense>
      </div>
    </div>
  );
}
