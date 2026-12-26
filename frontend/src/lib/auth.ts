const TOKEN_KEY = 'access_token';

export function getToken(): string | null {
  if (typeof window === 'undefined') return null;
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token);
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY);
}

/** True when a `storage` event says that another tab logged in, out or as another user. */
export function changesToken(event: StorageEvent): boolean {
  // A null key means that the whole storage was cleared.
  return event.key === null || (event.key === TOKEN_KEY && event.newValue !== event.oldValue);
}
