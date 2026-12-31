/**
 * The frame of the app on a phone: nothing under the notch or the home indicator. After
 * npm run build, with Playwright and its browsers installed:
 *   node tests/mobile/shell.mjs [webkit|chromium ...]
 * The answers are synthetic: no backend or bank is required.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';

const names = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const SECTIONS = ['dashboard', 'transactions', 'reports', 'investments', 'budgets', 'goals', 'recurring', 'settings'];

/** What the screen covers: top, right, bottom and left. No browser here has a notch. */
const SCREENS = {
  portrait: { size: [390, 844], safe: [59, 0, 34, 0] },
  small: { size: [320, 568], safe: [20, 0, 0, 0] },
  landscape: { size: [844, 390], safe: [0, 59, 21, 59] },
};

async function openPhone(browser, url, { size: [width, height], safe }) {
  const app = await newPage(browser, url, {
    viewport: { width, height }, hasTouch: true, isMobile: true, reducedMotion: 'reduce',
  });
  await app.page.addInitScript((insets) => {
    const style = document.createElement('style');
    style.textContent = `:root { ${['top', 'right', 'bottom', 'left']
      .map((side, index) => `--safe-${side}: ${insets[index]}px !important;`).join(' ')} }`;
    new MutationObserver((_, observer) => {
      if (!document.documentElement) return;
      observer.disconnect();
      document.documentElement.append(style);
    }).observe(document, { childList: true });
  }, safe);
  return app;
}

/** The controls and texts that are, in part, where the screen covers them. */
function covered(page, safe) {
  return page.evaluate(([top, right, bottom, left]) => {
    const found = [];
    for (const element of document.querySelectorAll('a, button, input, select, h1, h2, p')) {
      if (!element.checkVisibility()) continue;
      const box = element.getBoundingClientRect();
      if (box.width <= 1 || box.height <= 1) continue;
      let isStuck = false;
      let isInRow = false;
      for (let node = element; node; node = node.parentElement) {
        const { position, overflowX } = getComputedStyle(node);
        isStuck ||= position === 'fixed' || position === 'sticky';
        isInRow ||= node !== document.documentElement && /auto|scroll/.test(overflowX);
      }
      // The rest of the page moves up and down, and a row with its own scroll, sideways.
      const isOut =
        (isStuck && (box.top < top || box.bottom > innerHeight - bottom)) ||
        (!isInRow && (box.left < left || box.right > innerWidth - right));
      if (isOut) found.push(`${element.tagName} ${element.textContent.slice(0, 40)}`);
    }
    return found;
  }, safe);
}

async function nothingIsCovered(browser, url) {
  await Promise.all(Object.entries(SCREENS).map(async ([name, screen]) => {
    const { page } = await openPhone(browser, url, screen);
    for (const section of SECTIONS) {
      await page.goto(`${url}/${section}`);
      await page.locator('main :is(h1, h2, p)').first().waitFor({ state: 'attached' });
      const where = `${section}, ${name}`;
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), where);
      assert.deepEqual(await covered(page, screen.safe), [], where);
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const last = await page.evaluate(() => {
        const box = document.querySelector('main').lastElementChild.getBoundingClientRect();
        return innerHeight - box.bottom;
      });
      assert.ok(last >= screen.safe[2], `the end of ${where}`);
    }
    await page.context().close();
  }));
}

const app = await startApp();
try {
  const results = await Promise.allSettled(names.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      await Promise.all([nothingIsCovered].map((test) => test(browser, app.url)));
    } finally {
      await browser.close();
    }
  }));
  for (const [index, { status, reason }] of results.entries()) {
    console.log(names[index], status === 'fulfilled' ? 'ok' : reason);
    if (status !== 'fulfilled') process.exitCode = 1;
  }
} finally {
  app.stop();
}
