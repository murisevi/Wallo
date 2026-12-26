/** The few browser globals that lib/ uses, and a server whose answers the test controls. */

const values = new Map<string, string>();

export const storage = {
  getItem: (key: string) => values.get(key) ?? null,
  setItem: (key: string, value: string) => void values.set(key, value),
  removeItem: (key: string) => void values.delete(key),
};

export interface PendingRequest {
  path: string;
  method: string;
  token: string | null;
  body: unknown;
  signal: AbortSignal | undefined;
  answer: (status: number, body: unknown) => void;
  fail: () => void;
}

export const requests: PendingRequest[] = [];

const events = new EventTarget();

export function installBrowser(): void {
  values.clear();
  requests.length = 0;
  Object.assign(globalThis, {
    window: events,
    localStorage: storage,
    fetch: (url: string, init: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        const headers = init.headers as Record<string, string>;
        const signal = init.signal ?? undefined;
        signal?.addEventListener('abort', () => reject(signal.reason));
        requests.push({
          path: url.replace(/^.*\/api\/v1/, ''),
          method: init.method ?? 'GET',
          token: headers.Authorization?.replace('Bearer ', '') ?? null,
          body: init.body ? JSON.parse(String(init.body)) : undefined,
          signal,
          answer: (status, body) =>
            resolve(status === 204 ? new Response(null, { status }) : Response.json(body, { status })),
          fail: () => reject(new TypeError('Failed to fetch')),
        });
      }),
  });
}

/** Let the pending promise callbacks run. */
export const settle = () => new Promise<void>((resolve) => setImmediate(resolve));
