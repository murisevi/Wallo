'use client';

import {
  createContext,
  Fragment,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useRouter } from 'next/navigation';
import { useQueryClient } from '@tanstack/react-query';
import { authApi, SessionChangedError, ApiError, UNAUTHORIZED_EVENT } from '@/lib/api';
import { changesToken, getToken } from '@/lib/auth';
import { queries } from '@/lib/queries';
import { endSession, startSession } from '@/lib/session';
import type { User } from '@/types';

/**
 * - checking: the browser storage has not been read yet (also on the server).
 * - verifying: there is a token and the server has not confirmed it yet.
 * - unreachable: there is a token, but the server could not be asked about it.
 */
type AuthStatus = 'checking' | 'verifying' | 'authenticated' | 'anonymous' | 'unreachable';

interface AuthState {
  status: AuthStatus;
  user: User | null;
}

interface RegisterData {
  email: string;
  name: string;
  password: string;
}

interface AuthContextValue extends AuthState {
  login: (email: string, password: string) => Promise<void>;
  register: (data: RegisterData) => Promise<void>;
  logout: () => void;
  /** Ask the server about the session again. */
  retry: () => void;
  updateUser: (changes: Partial<User>) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const ANONYMOUS: AuthState = { status: 'anonymous', user: null };

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: 'checking', user: null });
  // Changes when another tab changes the session, to mount every page again from scratch.
  const [sessionKey, setSessionKey] = useState(0);
  const router = useRouter();
  const queryClient = useQueryClient();

  const verify = useCallback(async () => {
    if (!getToken()) {
      setState(ANONYMOUS);
      return;
    }
    setState({ status: 'verifying', user: null });
    try {
      const user = await authApi.me();
      setState({ status: 'authenticated', user });
    } catch (err) {
      // These two have already been dealt with where the session changed.
      const sessionEnded = err instanceof ApiError && err.status === 401;
      if (sessionEnded || err instanceof SessionChangedError) return;
      setState({ status: 'unreachable', user: null });
    }
  }, []);

  useEffect(() => {
    // The token is in the browser storage, which can only be read after hydrating.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void verify();
  }, [verify]);

  useEffect(() => {
    function handleUnauthorized() {
      setState(ANONYMOUS);
      endSession(queryClient);
      router.replace('/login');
    }
    function handleStorage(event: StorageEvent) {
      if (!changesToken(event)) return;
      queryClient.clear();
      setSessionKey((key) => key + 1);
      void verify();
    }
    window.addEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
    window.addEventListener('storage', handleStorage);
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, handleUnauthorized);
      window.removeEventListener('storage', handleStorage);
    };
  }, [queryClient, router, verify]);

  const enter = useCallback(
    (token: string, user: User) => {
      startSession(queryClient, token);
      setState({ status: 'authenticated', user });
      void queryClient.prefetchQuery(queries.dashboard());
      router.push('/dashboard');
    },
    [queryClient, router],
  );

  const login = useCallback(
    async (email: string, password: string) => {
      const { access_token, user } = await authApi.login(email, password);
      enter(access_token, user);
    },
    [enter],
  );

  const register = useCallback(
    async (data: RegisterData) => {
      const { access_token, ...account } = await authApi.register(data);
      const { id, email, name, currency, created_at } = account;
      enter(access_token, { id, email, name, currency, created_at });
    },
    [enter],
  );

  const logout = useCallback(() => {
    setState(ANONYMOUS);
    endSession(queryClient);
    router.push('/login');
  }, [queryClient, router]);

  const updateUser = useCallback((changes: Partial<User>) => {
    setState((current) =>
      current.user ? { ...current, user: { ...current.user, ...changes } } : current,
    );
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({ ...state, login, register, logout, retry: verify, updateUser }),
    [state, login, register, logout, verify, updateUser],
  );

  return (
    <AuthContext.Provider value={value}>
      <Fragment key={sessionKey}>{children}</Fragment>
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return ctx;
}
