/**
 * Writing in a window with the keyboard of a phone: every field can be touched, above it and
 * out from under the title and the buttons. After npm run build, with Playwright and its
 * browsers installed:
 *   node tests/mobile/keyboard.mjs [webkit|chromium ...]
 * The answers are synthetic, and no browser here has a keyboard on the screen: this one only
 * says how much it leaves in sight, as visualViewport does on an iPhone.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { slowServer, WINDOWS } from './windows.mjs';

const engines = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const SCREENS = {
  portrait: { size: [390, 844], keyboard: 300 },
  small: { size: [320, 568], keyboard: 260 },
  'on its side': { size: [844, 390], keyboard: 230 },
  'on its side, with suggestions': { size: [844, 390], keyboard: 275 },
};
const MORE = [
  { name: 'Filtros', path: 'transactions', open: (page) => page.getByRole('button', { name: 'Filtros' }).tap() },
  { name: 'Añadir banco', path: 'settings', open: (page) => page.getByRole('button', { name: 'Añadir banco' }).tap() },
];

/** What is in the middle of the field being written, or null if it is the field itself. */
function covering() {
  const field = document.activeElement;
  const { left, top, width, height } = field.getBoundingClientRect();
  const hit = document.elementFromPoint(left + width / 2, top + height / 2);
  const isInSight = top >= 0 && top + height <= window.visualViewport.height;
  if (isInSight && hit === field) return null;
  return `${field.name || field.id || field.type} at ${Math.round(top)}-${Math.round(top + height)}, under ${hit?.className || hit?.tagName}`;
}

async function oneWindow(browser, url, where, one) {
  const { size: [width, height], keyboard } = SCREENS[where];
  const app = await newPage(browser, url, {
    viewport: { width, height }, hasTouch: true, isMobile: true, reducedMotion: 'reduce',
  });
  const { page } = app;
  page.setDefaultTimeout(8000);
  app.answer = slowServer().answer;
  await page.addInitScript(() => {
    const fake = Object.assign(new EventTarget(), { height: innerHeight, offsetTop: 0, scale: 1 });
    Object.defineProperty(window, 'visualViewport', { value: fake });
    window.showKeyboard = (tall) => {
      fake.height = innerHeight - tall;
      fake.dispatchEvent(new Event('resize'));
    };
  });
  await page.goto(`${url}/${one.path}`);
  await one.open(page);
  const sheet = page.getByRole('dialog', { name: one.name, exact: true });
  await sheet.waitFor();
  const fields = sheet.locator('input:is([type=text], [type=number], [type=password], [type=search], [type=date], :not([type])), textarea')
    .filter({ visible: true });
  await fields.first().waitFor();
  const all = await fields.all();
  const what = (index) => `${one.name}, ${where}, field ${index + 1} of ${all.length}`;
  const check = async (index) => {
    await page.waitForTimeout(50);
    const over = await page.evaluate(covering);
    assert.ok(!over, `${what(index)}: ${over}`);
    const box = await sheet.boundingBox();
    assert.ok(box.y >= 0 && Math.abs(box.y + box.height - (height - keyboard)) < 1, `over the keyboard: ${what(index)}`);
  };

  await all[0].focus();
  await page.evaluate((tall) => window.showKeyboard(tall), keyboard);
  await check(0);
  // To the next one and back, as the arrows of the keyboard do: it stays up, and says nothing.
  const order = [...all.keys(), ...[...all.keys()].reverse()];
  for (const index of order) {
    await all[index].focus();
    await check(index);
  }
  // A finger there stays in the field: it does not press anything that is over it.
  const { x, y, width: wide, height: tall } = await all[0].boundingBox();
  await page.touchscreen.tap(x + wide / 2, y + tall / 2);
  assert.ok(await all[0].evaluate((it) => it === document.activeElement), `${what(0)}, with a finger`);
  // Without the focus there is no keyboard.
  await page.evaluate(() => document.activeElement.blur());
  await page.waitForTimeout(50);
  const box = await sheet.boundingBox();
  assert.ok(Math.abs(box.y + box.height - height) < 1, `down again: ${one.name}, ${where}`);
  await page.context().close();
}

const app = await startApp();
try {
  await Promise.all(engines.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      for (const where of Object.keys(SCREENS)) {
        const windows = [...WINDOWS, ...MORE];
        const results = await Promise.allSettled(windows.map((one) => oneWindow(browser, app.url, where, one)));
        const failed = results.flatMap(({ reason }) => (reason ? [reason.message] : []));
        console.log(name, where, failed.length ? failed.join('\n') : 'ok');
        if (failed.length) process.exitCode = 1;
      }
    } finally {
      await browser.close();
    }
  }));
} finally {
  app.stop();
}
