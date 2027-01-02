import assert from 'node:assert/strict';
import { it } from 'node:test';
import { createViewHistory, type HistoryLikeWindow } from '@/lib/transactions-view';

/** A browser with its history, where only what is awaited has happened. */
function openWindow() {
  const stack: Array<{ state: unknown; url: string }> = [{ state: null, url: '/transactions' }];
  let index = 0;
  const location = { pathname: '/transactions', search: '' };
  function show() {
    const { pathname, search } = new URL(stack[index].url, 'https://wallo.test');
    Object.assign(location, { pathname, search });
  }
  const win: HistoryLikeWindow = {
    location,
    history: {
      get state() {
        return stack[index].state;
      },
      pushState(state, _unused, url) {
        stack.splice(index + 1, stack.length, { state, url: String(url) });
        index += 1;
        show();
      },
      replaceState(state, _unused, url) {
        stack[index] = { state, url: String(url) };
        show();
      },
      back() {
        index = Math.max(0, index - 1);
        show();
      },
    },
  };
  return {
    win,
    urls: () => stack.map(({ url }) => url),
    stored: () => JSON.stringify(stack),
    at: () => index,
    forward() {
      index += 1;
      show();
    },
  };
}

it('opens a sheet as one step, and going back leaves the list as it was', () => {
  const { win, urls, stored, at, forward } = openWindow();
  const view = createViewHistory();
  const now = () => view.resolve(win.history.state, undefined);
  view.navigate(win, { accountId: 'a' }, { search: 'médico' });

  view.openSheet(win, { movement: 'm1' });
  assert.deepEqual([now().sheet, now().search], [{ movement: 'm1' }, 'médico']);
  assert.equal(now().expandedTxnId, 'm1', 'the row that a computer would open');
  assert.deepEqual(urls().slice(1), ['/transactions?account_id=a', '/transactions?account_id=a']);
  assert.ok(!stored().includes('m1') && !stored().includes('médico'), 'neither is stored');

  // Another touch before the browser has gone back does not open a second one.
  view.openSheet(win, { movement: 'm2' });
  assert.equal(urls().length, 3);

  view.closeSheet(win);
  assert.deepEqual([at(), now().sheet, now().search, now().expandedTxnId], [1, undefined, 'médico', null]);
  // Without a sheet there is nothing to close, and the list is not left.
  view.closeSheet(win);
  assert.equal(at(), 1);
  forward();
  assert.deepEqual(now().sheet, { movement: 'm1' });
});

it('puts more of the list, or the filters of a sheet, in the place of the current step', () => {
  const { win, urls, at } = openWindow();
  const view = createViewHistory();
  const now = () => view.resolve(win.history.state, undefined);
  view.navigate(win, { accountId: 'a' }, { search: 'médico' });
  view.replace(win, { accountId: 'a', page: 2 });
  assert.deepEqual([urls().length, now().search], [2, 'médico']);

  view.openSheet(win, 'filters');
  view.replace(win, { accountId: 'a', categoryId: 'c' });
  assert.deepEqual([now().sheet, now().search], [undefined, 'médico']);
  assert.deepEqual(urls().slice(1), [
    '/transactions?account_id=a&page=2',
    '/transactions?account_id=a&category_id=c',
  ]);
  win.history.back?.();
  assert.deepEqual([at(), now().sheet], [1, undefined]);
});

it('knows which shop was opened from the sheet, and only that step', () => {
  const { win } = openWindow();
  const view = createViewHistory();
  const now = () => view.resolve(win.history.state, 'm1');
  view.openSheet(win, 'unconfirmed');
  view.navigate(win, { merchantOf: 'm1' }, { cameFromSheet: true });
  assert.ok(now().cameFromSheet);
  view.openSheet(win, 'filters');
  view.replace(win, { merchantOf: 'm1', dateFrom: '2026-01-01' });
  assert.ok(!now().cameFromSheet, 'the step before is the shop, and not the sheet');
});

it('leaves the empty step of a sheet after a reload, once', () => {
  const { win, at, forward } = openWindow();
  createViewHistory().openSheet(win, { movement: 'm1' });

  const reloaded = createViewHistory();
  reloaded.leaveForgottenSheet(win);
  assert.equal(at(), 0);
  reloaded.leaveForgottenSheet(win);
  forward();
  reloaded.leaveForgottenSheet(win);
  assert.equal(at(), 1, 'it is an ordinary step now');
});
