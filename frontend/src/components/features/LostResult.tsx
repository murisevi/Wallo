'use client';

import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { SessionChangedError } from '@/lib/api';
import { watchLostResults, type LostResult as Result } from '@/lib/lost-results';
import { Toast } from './Toast';

const VISIBLE_MS = 6000;

/** The notice of a change whose page the user left before knowing how it ended. */
export function LostResult() {
  const queryClient = useQueryClient();
  const [result, setResult] = useState<Result | null>(null);

  useEffect(
    () =>
      watchLostResults(queryClient, (next) => {
        if (!(next.error instanceof SessionChangedError)) setResult(next);
      }),
    [queryClient],
  );

  useEffect(() => {
    if (!result) return;
    const timer = setTimeout(() => setResult(null), VISIBLE_MS);
    return () => clearTimeout(timer);
  }, [result]);

  if (!result) return null;
  return (
    <Toast
      message={result.error ? 'No se pudo guardar el último cambio.' : 'Cambio guardado'}
      reason={result.error?.message}
      type={result.error ? 'error' : 'success'}
      onClose={() => setResult(null)}
    />
  );
}
