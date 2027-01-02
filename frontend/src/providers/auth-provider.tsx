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
import { authApi, SessionChangedError, ApiError } from '@/lib/api';
import { getToken } from '@/lib/auth';
import { clearPendingBankStates } from '@/lib/banking-state';
import { markExternalSessionChange, markLoginSyncPending } from '@/lib/login-sync';
import { queries } from '@/lib/queries';
import {
  createAuthAttempts,
  endSession,
  rotateSession,
  signOut,
  startSession,
  watchSession,
} from '@/lib/session';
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
  /** The user has signed out here, but the server did not confirm that it knows. */
  signOutUnconfirmed?: boolean;
}

interface RegisterData {
  email: string;
  name: string;
  password: string;
}

interface AuthContextValue extends AuthState {
  login: (email: string, password: string) => Promise<void>;
  register: (data: RegisterData) => Promise<void>;
  /** Sign out here at once, and ask the server to revoke the session. */
  logout: () => void;
  /** Leave a session that the server has already revoked. */
  leave: () => void;
  /** Every other session is closed, and this one goes on with a new token. */
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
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
  const [attempts] = useState(createAuthAttempts);
  const router = useRouter();
  const queryClient = useQueryClient();

  const verify = useCallback(async () => {
    if (!getToken()) {
      attempts.invalidate();
      clearPendingBankStates();
      setState(ANONYMOUS);
      return;
    }
    setState({ status: 'verifying', user: null });
    try {
      await attempts.run(authApi.me, (user) => setState({ status: 'authenticated', user }));
    } catch (err) {
      // These two have already been dealt with where the session changed.
      const sessionEnded = err instanceof ApiError && err.status === 401;
      if (sessionEnded || err instanceof SessionChangedError) return;
      setState({ status: 'unreachable', user: null });
    }
  }, [attempts]);

  useEffect(() => {
    // The token is in the browser storage, which can only be read after hydrating.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void verify();
  }, [verify]);

  useEffect(() => {
    const stopWatching = watchSession(queryClient, {
      onExpired() {
        attempts.invalidate();
        setState(ANONYMOUS);
        router.replace('/login');
      },
      onChanged() {
        markExternalSessionChange();
        setSessionKey((key) => key + 1);
        void verify();
      },
    });
    return () => {
      attempts.invalidate();
      stopWatching();
    };
  }, [attempts, queryClient, router, verify]);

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
    (email: string, password: string) => {
      const sentAt = Date.now();
      return attempts.run(() => authApi.login(email, password), ({ access_token, user }) => {
        enter(access_token, user);
        markLoginSyncPending(sentAt);
      });
    },
    [attempts, enter],
  );

  const register = useCallback(
    (data: RegisterData) =>
      attempts.run(() => authApi.register(data), ({ access_token, ...account }) => {
        const { id, email, name, currency, created_at } = account;
        enter(access_token, { id, email, name, currency, created_at });
      }),
    [attempts, enter],
  );

  const logout = useCallback(() => {
    attempts.invalidate();
    setState(ANONYMOUS);
    void signOut(queryClient).then((confirmed) => {
      if (confirmed) return;
      setState((current) =>
        current.status === 'anonymous' ? { ...current, signOutUnconfirmed: true } : current,
      );
    });
    router.push('/login');
  }, [attempts, queryClient, router]);

  const leave = useCallback(() => {
    attempts.invalidate();
    setState(ANONYMOUS);
    endSession(queryClient);
    router.push('/login');
  }, [attempts, queryClient, router]);

  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string) => {
      const { access_token, user } = await authApi.changePassword(currentPassword, newPassword);
      attempts.invalidate();
      rotateSession(queryClient, access_token);
      setState({ status: 'authenticated', user });
    },
    [attempts, queryClient],
  );

  const updateUser = useCallback((changes: Partial<User>) => {
    setState((current) =>
      current.user ? { ...current, user: { ...current.user, ...changes } } : current,
    );
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      register,
      logout,
      leave,
      changePassword,
      retry: verify,
      updateUser,
    }),
    [state, login, register, logout, leave, changePassword, verify, updateUser],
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
