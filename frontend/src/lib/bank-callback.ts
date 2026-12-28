import type { QueryClient } from '@tanstack/react-query';
import { api, mayHaveHappened } from '@/lib/api';
import { getSessionMark } from '@/lib/auth';
import {
  consumePendingBankState,
  takeBankArrival,
  type BankArrival,
  type BankReturnPath,
} from '@/lib/banking-state';
import { invalidateAfter } from '@/lib/invalidation';
import type { BankAccount } from '@/types';

export type BankCallbackResult =
  | { status: 'success'; returnTo: BankReturnPath }
  | { status: 'error'; message: string; noAccounts?: boolean };

async function exchangeCode(
  queryClient: QueryClient,
  arrival: BankArrival | null,
): Promise<BankCallbackResult> {
  if (!arrival?.state) {
    return {
      status: 'error',
      message: 'No hay ninguna autorización bancaria por completar. Inicia la conexión de nuevo.',
    };
  }
  const { valid, returnTo } = consumePendingBankState(arrival.state);
  if (!valid || !returnTo) {
    return {
      status: 'error',
      message:
        'Esta vuelta bancaria no corresponde a una autorización iniciada en esta pestaña o ya ha caducado. Inicia la conexión de nuevo.',
    };
  }
  if (!arrival.code) {
    return {
      status: 'error',
      message: 'El banco no ha concedido el permiso. Puedes iniciar la conexión de nuevo.',
    };
  }
  try {
    const accounts = await api.post<BankAccount[]>('/banking/callback', {
      code: arrival.code,
      state: arrival.state,
    });
    void invalidateAfter(queryClient, 'bankData');
    if (Array.isArray(accounts) && accounts.length > 0) return { status: 'success', returnTo };
    return {
      status: 'error',
      noAccounts: true,
      message:
        'El banco no devolvió ninguna cuenta. Si usas Enable Banking en modo personal (restringido), vincula primero tu cuenta en el Control Panel de Enable Banking y vuelve a intentarlo.',
    };
  } catch (error) {
    if (mayHaveHappened(error)) {
      void invalidateAfter(queryClient, 'bankData');
      return {
        status: 'error',
        message:
          'No hemos podido confirmar la conexión. Comprueba en Configuración si el banco ya aparece antes de repetirla.',
      };
    }
    return {
      status: 'error',
      message: error instanceof Error ? error.message : 'Error al completar la conexión bancaria.',
    };
  }
}

let exchange: { session: string | null; result: Promise<BankCallbackResult> } | null = null;

/**
 * Finish the connection with what the bank sent back. The code works only once, so every
 * component that asks during the same visit gets the same exchange, also when React
 * mounts it twice or the page is mounted again.
 */
export function finishBankCallback(queryClient: QueryClient): Promise<BankCallbackResult> {
  const session = getSessionMark();
  const arrival = takeBankArrival();
  if (arrival || exchange?.session !== session) {
    exchange = { session, result: exchangeCode(queryClient, arrival) };
  }
  return exchange!.result;
}
