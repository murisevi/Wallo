const TOKEN_KEY = 'access_token';
/** Tells one session from another without being a credential. */
const MARK_KEY = 'wallo:session_mark';

export function getToken(): string | null {
  if (typeof window === 'undefined') return null;
  return localStorage.getItem(TOKEN_KEY);
}

function newSessionMark(): string {
  // Not randomUUID: it does not exist when the app is opened over plain HTTP.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const mark = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  localStorage.setItem(MARK_KEY, mark);
  return mark;
}

/** What this tab stores for later is tied to it, so that no other session can use it. */
export function getSessionMark(): string | null {
  if (!getToken()) return null;
  // A session that was open before marks existed gets its own the first time.
  return localStorage.getItem(MARK_KEY) ?? newSessionMark();
}

export function setToken(token: string): void {
  // First the mark: the other tabs react to the token.
  newSessionMark();
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(MARK_KEY);
}

/** True when a `storage` event says that another tab logged in, out or as another user. */
export function changesToken(event: StorageEvent): boolean {
  // A null key means that the whole storage was cleared.
  return event.key === null || (event.key === TOKEN_KEY && event.newValue !== event.oldValue);
}
