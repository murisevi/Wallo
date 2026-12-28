/**
 * T3.4 — What the browser remembers about the trips to the bank.
 *
 * - Pending: the states this tab has asked for and are still to come back, in any order.
 *   They are kept in sessionStorage, because the page is unloaded in between.
 * - Arrival: what the bank has sent back, only in memory and only until it is used.
 */
import { getSessionMark } from '@/lib/auth';
import type { ConnectBankResponse } from '@/types';

const STORAGE_KEY = 'wallo:banking_oauth_states';
/** As long as on the server, which refuses a later return anyway. */
const STATE_TTL_MS = 15 * 60_000;
const MAX_PENDING = 10;

/** The pages that a trip to the bank can start from. */
const RETURN_PATHS = ['/dashboard', '/settings'] as const;
export type BankReturnPath = (typeof RETURN_PATHS)[number];

/** The pages the bank can send the user back to. */
const CALLBACK_PATHS = ['/connect/callback', '/banking/callback', '/settings/callback'];

export function isBankCallback(pathname: string): boolean {
  return CALLBACK_PATHS.includes(pathname);
}

// ─── Pending states ──────────────────────────────────────────────────────────

interface PendingState {
  returnTo: BankReturnPath;
  createdAt: number;
  /** The Wallo session that asked for it. */
  session: string;
}

/** The user can solve it and try again: nothing has been sent to the bank yet. */
export class PendingStateError extends Error {
  constructor() {
    super(
      'Tu navegador no permite guardar los datos temporales de la conexión. ' +
        'Permite el almacenamiento para este sitio e inténtalo de nuevo.',
    );
    this.name = 'PendingStateError';
  }
}

function isPendingState(value: unknown, now: number): value is PendingState {
  if (typeof value !== 'object' || value === null) return false;
  const { returnTo, createdAt, session } = value as Record<keyof PendingState, unknown>;
  return (
    RETURN_PATHS.some((path) => path === returnTo) &&
    typeof session === 'string' &&
    typeof createdAt === 'number' &&
    createdAt <= now &&
    now - createdAt <= STATE_TTL_MS
  );
}

/** A Map, and not the parsed object: that one would also "have" a state like "constructor". */
function readPending(): Map<string, PendingState> {
  const stored: unknown = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? '{}');
  const now = Date.now();
  const pending = new Map<string, PendingState>();
  for (const [state, entry] of Object.entries(stored ?? {})) {
    if (isPendingState(entry, now)) pending.set(state, entry);
  }
  return pending;
}

function writePending(pending: Map<string, PendingState>): string {
  const value = JSON.stringify(Object.fromEntries([...pending].slice(-MAX_PENDING)));
  sessionStorage.setItem(STORAGE_KEY, value);
  return value;
}

/** Throws if the browser cannot remember it: the return would not be recognised. */
export function savePendingBankState(state: string, returnTo: BankReturnPath): void {
  try {
    const session = getSessionMark();
    if (state && session) {
      let pending: Map<string, PendingState>;
      try {
        pending = readPending();
      } catch {
        pending = new Map(); // What was stored cannot be read, so it is of no use.
      }
      pending.set(state, { returnTo, createdAt: Date.now(), session });
      const value = writePending(pending);
      if (sessionStorage.getItem(STORAGE_KEY) === value) return;
    }
  } catch {
    // Blocked or full storage.
  }
  throw new PendingStateError();
}

/** Whether this tab and session asked for `state`, and where to go afterwards. Works once. */
export function consumePendingBankState(state: string | null): {
  valid: boolean;
  returnTo: BankReturnPath | null;
} {
  const unknown = { valid: false, returnTo: null };
  if (!state) return unknown;
  try {
    const pending = readPending();
    const entry = pending.get(state);
    if (!entry) return unknown;
    pending.delete(state);
    writePending(pending);
    return entry.session === getSessionMark()
      ? { valid: true, returnTo: entry.returnTo }
      : unknown;
  } catch {
    return unknown;
  }
}

/** Take the user to the bank, with a note of what for. */
export function leaveForBank({ url, state }: ConnectBankResponse, returnTo: BankReturnPath): void {
  savePendingBankState(state, returnTo);
  window.location.assign(url);
}

// ─── Arrival ─────────────────────────────────────────────────────────────────

export interface BankArrival {
  code: string | null;
  state: string | null;
}

let arrival: BankArrival | null = null;

/**
 * Take the code and the state out of the address and the history. It runs before React and
 * the router start (src/instrumentation-client.ts), so neither they nor the login page,
 * for whoever is not signed in, ever see them.
 */
export function captureBankArrival(): void {
  if (typeof window === 'undefined') return;
  const { pathname, search, hash } = window.location;
  if (!isBankCallback(pathname) || (!search && !hash)) return;
  const params = new URLSearchParams(search);
  arrival = { code: params.get('code'), state: params.get('state') };
  window.history.replaceState(window.history.state, '', pathname);
}

/** What the bank sent back, or null if there is nothing or it has been used already. */
export function takeBankArrival(): BankArrival | null {
  captureBankArrival();
  const taken = arrival;
  arrival = null;
  return taken;
}

/** When the session changes: neither trip can be completed by another one. */
export function clearPendingBankStates(): void {
  arrival = null;
  try {
    sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing could be stored either.
  }
}
