'use client';

import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQueryClient } from '@tanstack/react-query';
import { finishBankCallback, type BankCallbackResult } from '@/lib/bank-callback';
import { useAuth } from '@/providers/auth-provider';

/**
 * Finish the connection with what the bank sent back, and return to the page it was
 * started from. The code and the state are no longer in the address: see
 * lib/banking-state.ts.
 */
export function useBankCallback() {
  const { status: session } = useAuth();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [result, setResult] = useState<BankCallbackResult | null>(null);

  useEffect(() => {
    // The code works only once. If the server cannot be reached now, it waits for the
    // user to try again instead of being wasted.
    if (session !== 'authenticated') return;
    let mounted = true;
    void finishBankCallback(queryClient).then((answer) => {
      if (!mounted) return;
      setResult(answer);
      if (answer.status === 'success') router.replace(`${answer.returnTo}?connected=1`);
    });
    return () => {
      mounted = false;
    };
  }, [session, queryClient, router]);

  return {
    status: result?.status ?? 'loading',
    errorMsg: result?.status === 'error' ? result.message : null,
    noAccounts: result?.status === 'error' && Boolean(result.noAccounts),
  };
}
