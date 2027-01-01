/** What the browser tests share: the built app, with synthetic answers instead of a backend. */
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';

export const playwright = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');

/** The build served by "next start" on a free port. */
export async function startApp() {
  const port = await new Promise((resolve) => {
    const probe = createServer().listen(0, '127.0.0.1', () => {
      const { port: free } = probe.address();
      probe.close(() => resolve(free));
    });
  });
  const server = spawn('node_modules/.bin/next', ['start', '-H', '127.0.0.1', '-p', String(port)], {
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  await new Promise((resolve, reject) => {
    server.stdout.on('data', (text) => String(text).includes('Ready') && resolve());
    server.on('exit', () => reject(new Error('next start has ended')));
  });
  return { url: `http://127.0.0.1:${port}`, stop: () => server.kill() };
}

const MONEY = { currency: 'EUR', unconverted_currencies: [] };
const CATEGORY = { id: 'c1', name: 'Ocio', display_name: 'Ocio', icon: '🎭', color: '#888888', type: 'expense', is_system: true };
const budget = (index) => ({
  id: `b${index}`, category_id: `x${index}`, category_name: `Categoría ${index}`, category_icon: '🏠',
  amount_limit: '100.00', amount_spent: '40.00', percentage: 40, month: 1, year: 2026,
});
const account = (index) => ({
  id: `a${index}`, iban: `ES000000000000000000000${index}`, name: null, account_type: null, currency: 'EUR',
  balance_amount: '1.00', balance_type: null, last_synced_at: null, bank_name: 'Demo', converted_balance: '1.00',
});
const ANSWERS = {
  '/banking/accounts': Array.from({ length: 9 }, (_, index) => account(index)),
  '/auth/me': { id: 'u', name: 'Ana', email: 'ana@example.com', currency: 'EUR' },
  '/auth/profile': { id: 'u', full_name: 'Ana', email: 'ana@example.com', currency: 'EUR', timezone: '' },
  '/auth/sessions': [],
  '/dashboard/': {
    ...MONEY, total_balance: '1', available_balance: '1', net_worth: '1', reserved_for_goals: '0',
    savings: [], recent_transactions: [], upcoming_charges: [],
    accounts: [{
      id: 'a', bank_name: 'Caja Rural de Ahorros y Monte de Piedad de las Islas', currency: 'EUR',
      balance: '-1234567.89', iban: null,
    }],
  },
  '/budgets/': {
    ...MONEY, month: 1, year: 2026, total_limit: '1200.00', total_spent: '480.00', percentage: 40,
    total_available: '720.00', status: 'DENTRO DEL LÍMITE', comparison_message: '', pending_count: 0,
    budgets: Array.from({ length: 12 }, (_, index) => budget(index)),
  },
  '/budgets/categories': [CATEGORY],
  '/categories/': [CATEGORY],
  '/banking/connections/closures': [],
  '/goals/': {
    goals: [], total_saved: '0', total_target: '0', total_balance: '1', reserved_for_goals: '0',
    available_to_reserve: '1', active_count: 0, completed_count: 0,
  },
  '/recurring-charges/': {
    items: [],
    summary: {
      ...MONEY, monthly_expenses: '0', monthly_income: '0', monthly_net: '0', annual_expenses: '0',
      annual_income: '0', remaining_this_month_expenses: '0', remaining_this_month_income: '0',
      active_count: 0, suggested_count: 0, overdue_count: 0,
    },
  },
  '/investments/connection': null,
  '/investments/sync/automatic': null,
};

/** A page with the session open. `asked` are the requests, and `answer` can give another one, or `isCut`. */
export async function newPage(browser, url, options) {
  const context = await browser.newContext({ viewport: { width: 390, height: 780 }, ...options });
  await context.addInitScript(() => {
    if (!localStorage.getItem('access_token')) localStorage.setItem('access_token', 'test');
  });
  const page = await context.newPage();
  const app = { page, url, asked: [], isSyncing: false, sync: () => ({ json: { updated: false } }) };
  await page.route('http://localhost:8000/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, '');
    const headers = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*, authorization, content-type', 'Access-Control-Allow-Methods': '*' };
    if (request.method() === 'OPTIONS') return route.fulfill({ headers });
    app.asked.push(path);
    if (path === '/banking/connections') {
      const now = new Date().toISOString();
      return route.fulfill({ headers, json: [{
        id: 'a', bank_name: 'Demo', bank_country: 'ES', status: 'active', accounts_count: 1,
        last_synced_at: now, last_success_at: now, is_syncing: app.isSyncing,
        session_valid_until: null, sync_error: null, created_at: now,
      }] });
    }
    if (path.startsWith('/banking/sync')) {
      const answer = await app.sync();
      return answer ? route.fulfill({ headers, ...answer }) : route.abort();
    }
    const own = await app.answer?.(path, request);
    if (own?.isCut) return route.abort();
    if (own) return route.fulfill({ headers, ...own });
    const json = ANSWERS[path];
    return json === undefined ? route.fulfill({ headers, status: 404, json: {} }) : route.fulfill({ headers, json });
  });
  return app;
}
