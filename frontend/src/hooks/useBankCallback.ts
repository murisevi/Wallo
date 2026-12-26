'use client';

import { useEffect, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { invalidateAfter } from '@/lib/invalidation';

type CallbackStatus = 'loading' | 'success' | 'error';

/**
 * Finish the connection with the code that the bank sent back, and open the page that
 * `destination` returns. That page confirms the connection (see BankConnectedToast).
 */
export function useBankCallback(code: string | null, destination: () => string) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<CallbackStatus>(code ? 'loading' : 'error');
  const [errorMsg, setErrorMsg] = useState<string | null>(
    code ? null : 'No se recibió el código de autorización del banco.',
  );
  // The code works only once, even if React mounts the effect twice.
  const called = useRef(false);

  useEffect(() => {
    if (!code || called.current) return;
    called.current = true;

    api
      .post('/banking/callback', { code })
      .then(() => {
        setStatus('success');
        void invalidateAfter(queryClient, 'bankData');
        router.replace(destination());
      })
      .catch((err: unknown) => {
        setStatus('error');
        setErrorMsg(
          err instanceof Error ? err.message : 'Error al completar la conexión bancaria.',
        );
      });
  }, [code, destination, queryClient, router]);

  return { status, errorMsg };
}
