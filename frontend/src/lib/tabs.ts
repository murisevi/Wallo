/**
 * What a tab tells the others about. Only that it happened, never any data: each tab asks
 * the server again. It uses the storage events, like the session does, so both arrive in
 * order and a tab never hears itself.
 */
const TAB_NEWS = [
  'bank-disconnected',
  'broker-disconnected',
  'bank-synced',
  'investments-synced',
] as const;
export type TabNews = (typeof TAB_NEWS)[number];

const NEWS_KEY = 'wallo:news';

export function tellOtherTabs(news: TabNews): void {
  try {
    localStorage.setItem(NEWS_KEY, news);
    // Leaves nothing behind, and makes the next one a change too.
    localStorage.removeItem(NEWS_KEY);
  } catch {
    // The other tabs will find out the next time they ask the server.
  }
}

export function newsFromTab(event: StorageEvent): TabNews | null {
  if (event.key !== NEWS_KEY) return null;
  return TAB_NEWS.find((news) => news === event.newValue) ?? null;
}
