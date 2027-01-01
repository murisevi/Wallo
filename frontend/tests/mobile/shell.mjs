/**
 * The frame of the app on a phone: nothing under the notch or the home indicator, and the
 * menu at the bottom. After npm run build, with Playwright and its browsers installed:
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
  // An iPhone 16 Pro, from its icon: the clock is outside the page.
  installed: { size: [402, 812], safe: [0, 0, 34, 0] },
  landscape: { size: [844, 390], safe: [0, 59, 21, 59] },
  tablet: { size: [820, 1180], safe: [24, 0, 20, 0] },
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
  await app.page.addInitScript(drawDatesAsIOS);
  return app;
}

/**
 * On an iPhone, unless "appearance" is none, WebKit adds the padding of a date to its width and
 * gives it a minimum one (adjustInputElementButtonStyle in RenderThemeIOS.mm). No browser here
 * does it.
 */
function drawDatesAsIOS() {
  new MutationObserver(() => {
    for (const input of document.querySelectorAll('input[type="date"]')) {
      if (getComputedStyle(input).appearance === 'none') continue;
      input.style.setProperty('box-sizing', 'content-box', 'important');
      input.style.setProperty('min-width', '6em', 'important');
    }
  }).observe(document, { childList: true, subtree: true });
}

/** The controls and texts that are, in part, where the screen covers them. */
function covered(page, safe) {
  return page.evaluate(([top, right, bottom, left]) => {
    const found = [];
    for (const element of document.querySelectorAll('a, button, input, select, h1, h2, p')) {
      if (!element.checkVisibility()) continue;
      const box = element.getBoundingClientRect();
      if (box.width <= 1 || box.height <= 1) continue;
      let isStuck;
      let isInRow = false;
      for (let node = element; node; node = node.parentElement) {
        const { position, overflowX, overflowY } = getComputedStyle(node);
        // The nearest one says: what a list moves is not stuck, even in a dialog.
        if (position === 'sticky') isStuck ??= true;
        if (/auto|scroll/.test(overflowY) && node.scrollHeight > node.clientHeight) isStuck ??= false;
        if (position === 'fixed') isStuck ??= true;
        isInRow ||= /auto|scroll/.test(overflowX) && node.scrollWidth > node.clientWidth;
      }
      // The rest of the page moves up and down, and a row with its own scroll, sideways.
      const isOut =
        (isStuck && (box.top < top || box.bottom > innerHeight - bottom)) ||
        (!isInRow && (box.left < left || box.right > document.documentElement.clientWidth - right));
      if (isOut) found.push(`${element.tagName} ${element.textContent.slice(0, 40)}`);
    }
    return found;
  }, safe);
}

/** The controls that end up behind the header or the menu when the browser brings them into view. */
function behindTheBars(page) {
  return page.evaluate(() => {
    const menu = document.querySelector('nav[aria-label="Secciones"]').getBoundingClientRect().top;
    const headers = [...document.querySelectorAll('header.sticky')];
    const found = [];
    for (const from of [0, document.documentElement.scrollHeight]) {
      for (const control of document.querySelectorAll('main :is(a, button, input, select)')) {
        if (!control.checkVisibility()) continue;
        window.scrollTo(0, from);
        // As focus does, but at once: WebKit waits a moment to move the page to the focus.
        control.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        const box = control.getBoundingClientRect();
        const header = headers.find((bar) => bar.checkVisibility()).getBoundingClientRect().bottom;
        if (box.height > menu - header) continue;
        if (box.top < header || box.bottom > menu) found.push(control.outerHTML.slice(0, 80));
      }
    }
    return found;
  });
}

async function nothingIsCovered(browser, url) {
  await Promise.all(Object.entries(SCREENS).map(async ([name, screen]) => {
    const { page } = await openPhone(browser, url, screen);
    for (const section of SECTIONS) {
      await page.goto(`${url}/${section}`, { waitUntil: 'networkidle' });
      await page.locator('main :is(h1, h2, p)').first().waitFor({ state: 'attached' });
      const where = `${section}, ${name}`;
      // Not innerWidth: Chromium makes it as wide as what sticks out.
      const width = await page.evaluate(() => document.documentElement.scrollWidth);
      assert.ok(width <= screen.size[0], `${width} px in ${where}`);
      assert.deepEqual(await covered(page, screen.safe), [], where);
      // The page may grow while it goes down: some charts wait until they are near.
      await page.waitForFunction(() => {
        window.scrollTo(0, document.documentElement.scrollHeight);
        const end = document.querySelector('main').lastElementChild.getBoundingClientRect().bottom;
        return end <= document.querySelector('nav[aria-label="Secciones"]').getBoundingClientRect().top;
      }, null, { timeout: 5000 }).catch(() => assert.fail(`the end of ${where}`));
      assert.deepEqual(await behindTheBars(page), [], `behind the bars in ${where}`);
    }
    await page.context().close();
  }));
}

/** Whether the browser follows the colour of the page here. */
const colorsTheBar = (page) => page.locator('meta[name="theme-color"]').evaluate((it) => matchMedia(it.media).matches);

/** Every section is one or two touches away, and the header says where the user is. */
async function menuAndHeader(browser, url) {
  const { page } = await openPhone(browser, url, SCREENS.portrait);
  await page.goto(`${url}/dashboard`);
  const menu = page.getByRole('navigation', { name: 'Secciones' });
  const more = menu.getByRole('button', { name: 'Más' });
  const title = (text) => page.locator('header').getByText(text, { exact: true }).filter({ visible: true });
  const barColor = () => page.locator('meta[name="theme-color"]').getAttribute('content');
  await title('Hola, Ana').waitFor();
  assert.equal(await barColor(), '#e8f5ee');
  assert.deepEqual(await menu.locator('a, button').allInnerTexts(), ['Inicio', 'Movimientos', 'Informes', 'Inversiones', 'Más']);

  for (const name of ['Movimientos', 'Informes', 'Inversiones']) {
    await menu.getByRole('link', { name }).tap();
    await title(name).waitFor();
    assert.equal(await menu.locator('[aria-current]').innerText(), name);
  }
  assert.equal(await barColor(), '#faf9f8');
  assert.equal(await page.locator('meta[name="theme-color"]').count(), 1);
  assert.ok(await colorsTheBar(page));

  const sheet = page.getByRole('dialog', { name: 'Más' });
  for (const name of ['Presupuestos', 'Objetivos', 'Recurrentes', 'Ajustes']) {
    await more.tap();
    await sheet.getByRole('link', { name }).tap();
    await title(name).waitFor();
    assert.equal(await sheet.count(), 0);
    assert.equal(await menu.locator('[aria-current]').innerText(), 'Más');
  }
  await page.getByRole('button', { name: 'Cerrar Sesión' }).waitFor();
  await page.getByRole('button', { name: 'Volver a Más' }).tap();
  await sheet.waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await sheet.count(), 0);

  // Turning a tablet: the sheet belongs to a menu that is not there any more.
  await more.tap();
  await sheet.waitFor();
  await page.setViewportSize({ width: 1100, height: 800 });
  await sheet.waitFor({ state: 'detached' });
  assert.equal(await page.evaluate(() => document.activeElement.innerText), 'Ajustes');
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await sheet.count(), 0);

  // The action of the page is in the header, and only there.
  await more.tap();
  await sheet.getByRole('link', { name: 'Presupuestos' }).tap();
  await page.locator('header').getByRole('button', { name: 'Nuevo presupuesto' }).tap();
  await page.getByRole('dialog', { name: 'Nuevo Presupuesto' }).waitFor();

  // In every size, a finger fits on what the frame has.
  for (const size of Object.values(SCREENS)) {
    await page.setViewportSize({ width: size.size[0], height: size.size[1] });
    await page.goto(`${url}/budgets`);
    await page.locator('header').getByRole('button', { name: 'Nuevo presupuesto' }).waitFor();
    const small = await page.locator(':is(header, nav) :is(a, button)').filter({ visible: true }).evaluateAll((all) =>
      all.map((one) => one.getBoundingClientRect()).filter(({ width, height }) => width < 44 || height < 44).length);
    assert.equal(small, 0);
  }
  await page.context().close();
}

/** What the user can open with these answers: how, its name, and its main button. */
const SHEETS = [
  ['transactions', 'Filtros', 'Filtros', 'Ver movimientos'],
  ['budgets', 'Nuevo presupuesto', 'Nuevo Presupuesto', 'Crear Presupuesto'],
  ['budgets', 'Editar presupuestos', 'Editar Presupuestos', 'Guardar Cambios'],
  ['goals', 'Nuevo objetivo', 'Nuevo objetivo', null],
  ['recurring', 'Añadir recurrente', 'Nuevo pago o cobro recurrente', 'Guardar'],
  ['settings', 'Añadir banco', 'Añadir banco', null],
  ['settings', 'Desvincular', 'Desvincular Demo', 'Desvincular'],
  ['settings', 'Más', 'Más', null],
];
const KEYBOARD = 300;

async function sheets(browser, url) {
  await Promise.all(Object.entries(SCREENS).map(async ([where, screen]) => {
    const { page } = await openPhone(browser, url, screen);
    // No browser here has a keyboard on the screen: this one opens when the test says so.
    await page.addInitScript(() => {
      const fake = Object.assign(new EventTarget(), { height: innerHeight, offsetTop: 0, scale: 1 });
      Object.defineProperty(window, 'visualViewport', { value: fake });
      window.showKeyboard = (height) => {
        fake.height = innerHeight - height;
        fake.dispatchEvent(new Event('resize'));
      };
    });
    const [width, height] = screen.size;
    const [top, , bottom] = screen.safe;
    for (const [section, button, name, main] of SHEETS) {
      const what = `${name}, ${where}`;
      await page.goto(`${url}/${section}`);
      const opener = page.getByRole('button', { name: button, exact: true });
      const sheet = page.getByRole('dialog', { name, exact: true });
      const open = async () => {
        await opener.tap();
        await sheet.waitFor();
        assert.ok(await sheet.evaluate((it) => it.contains(document.activeElement)), `focus in ${what}`);
      };
      await open();
      const box = await sheet.boundingBox();
      assert.ok(Math.abs(box.y + box.height - height) < 1 && box.y >= top, `at the bottom: ${what}`);
      assert.equal(box.width, Math.min(width, 512), what);
      assert.ok(await sheet.evaluate((it) => it.scrollWidth <= it.clientWidth), `it moves sideways: ${what}`);
      if (name === 'Más' && where === 'portrait') assert.ok(box.height < height / 2, 'only as tall as it needs');
      assert.deepEqual(await covered(page, screen.safe), [], what);
      const inSight = async (locator, limit) => {
        const { y, height: tall } = await locator.boundingBox();
        assert.ok(y >= top && y + tall <= limit, `in sight: ${what}`);
      };
      if (main) await inSight(sheet.getByRole('button', { name: main, exact: true }), height - bottom);
      await sheet.evaluate((it) => it.scrollTo(0, it.scrollHeight));
      await inSight(sheet.getByRole('button', { name: 'Cerrar' }).or(sheet.getByRole('heading')).first(), height);

      const field = sheet.getByRole('spinbutton').last();
      if (main && (await field.count())) {
        await field.focus();
        const room = Math.min(KEYBOARD, height - 200);
        await page.evaluate((tall) => window.showKeyboard(tall), room);
        await inSight(field, height - room);
        await inSight(sheet.getByRole('button', { name: main, exact: true }), height - room);
        await page.evaluate(() => window.showKeyboard(0));
        assert.equal((await sheet.boundingBox()).y, box.y, `without keyboard: ${what}`);
      }

      await page.keyboard.press('Escape');
      await sheet.waitFor({ state: 'detached' });
      assert.ok(await opener.evaluate((it) => it === document.activeElement), `focus back: ${what}`);
      await open();
      await page.touchscreen.tap(width / 2, Math.max(2, box.y - 8));
      // With nothing written; closing.mjs has the rest.
      await sheet.waitFor({ state: 'detached' });
    }
    await page.context().close();
  }));
}

/**
 * After using the keyboard, for example to log in, iOS may leave the visible part 68 px down
 * the page, and raise what is fixed as much (bugs.webkit.org 322900). Here the styles raise it
 * and visualViewport says what an iPhone says.
 */
const RAISED = 68;

async function openRaised(browser, url, isInstalled) {
  const { page } = await openPhone(browser, url, SCREENS.installed);
  await page.addInitScript(([raised, installed]) => {
    Object.defineProperty(navigator, 'standalone', { value: installed });
    const fake = Object.assign(new EventTarget(), { height: innerHeight - raised, offsetTop: raised, scale: 1 });
    Object.defineProperty(window, 'visualViewport', { value: fake });
    const style = document.createElement('style');
    style.textContent = `
      header.sticky { top: -${raised}px !important; }
      nav[aria-label="Secciones"] { bottom: ${raised}px !important; }
      dialog { top: -${raised}px !important; bottom: ${raised}px !important; }`;
    new MutationObserver((_, observer) => {
      if (!document.documentElement) return;
      observer.disconnect();
      document.documentElement.append(style);
    }).observe(document, { childList: true });
    window.viewportIs = (height, offsetTop) => {
      if (!offsetTop) style.remove();
      Object.assign(fake, { height, offsetTop });
      fake.dispatchEvent(new Event('resize'));
    };
  }, [RAISED, isInstalled]);
  return page;
}

/** The page is not seen there: all of it has the colour of the menu. */
async function isWhite(page, clip) {
  const image = (await page.screenshot({ clip })).toString('base64');
  return page.evaluate(async (data) => {
    const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${data}`)).blob());
    const canvas = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d');
    canvas.drawImage(bitmap, 0, 0);
    return canvas.getImageData(0, 0, bitmap.width, bitmap.height).data.every((value) => value === 255);
  }, image);
}

async function raisedByIOS(browser, url) {
  const [width, height] = SCREENS.installed.size;
  await Promise.all([true, false].map(async (isInstalled) => {
    const where = isInstalled ? 'installed' : 'in a browser';
    const page = await openRaised(browser, url, isInstalled);
    const menu = page.getByRole('navigation', { name: 'Secciones' });
    const end = async (locator) => {
      const box = await locator.boundingBox();
      return Math.round(box.y + box.height);
    };
    // A browser has its own bar below: there the menu stays above it.
    const bottom = isInstalled ? height : height - RAISED;
    for (const section of SECTIONS) {
      await page.goto(`${url}/${section}`, { waitUntil: 'networkidle' });
      await page.evaluate(() => window.scrollTo(0, 200));
      const eye = page.locator('header').getByRole('button', { name: 'Ocultar importes' }).filter({ visible: true });
      const { y } = await eye.boundingBox();
      assert.ok(y >= 0, `the header is out of the screen: ${y} px in ${section}, ${where}`);
      assert.equal(await end(menu), bottom, `the menu in ${section}, ${where}`);
      const below = { x: 0, y: height - RAISED, width, height: RAISED };
      if (!isInstalled) assert.ok(await isWhite(page, below), `the page is seen below the menu in ${section}`);
    }

    await page.goto(`${url}/budgets`);
    // Without a finger: it is the last thing of the page, and in a browser the raised menu covers it.
    await page.getByRole('button', { name: 'Editar presupuestos' }).evaluate((it) => it.click());
    const sheet = page.getByRole('dialog');
    assert.equal(await end(sheet), bottom, `the sheet, ${where}`);
    assert.ok((await sheet.boundingBox()).y >= 0, `the top of the sheet, ${where}`);
    // iOS also says that there is a keyboard when there is not one (323322).
    await page.getByRole('button', { name: 'Cancelar' }).focus();
    await page.evaluate((tall) => window.viewportIs(tall, 0), height - KEYBOARD);
    assert.equal(await end(sheet), height, `a keyboard that is not there, ${where}`);
    await page.evaluate((tall) => window.viewportIs(tall, 0), height);
    await page.keyboard.press('Escape');
    assert.equal(await end(menu), height, `when iOS puts it right, ${where}`);
    assert.equal((await page.locator('header').filter({ visible: true }).boundingBox()).y, 0);
    await page.context().close();
  }));
}

/** On a computer, the menu of always at the top and nothing of this. */
async function computer(browser, url) {
  const { page } = await newPage(browser, url, { viewport: { width: 1024, height: 700 } });
  await page.goto(`${url}/dashboard`);
  await page.getByRole('heading', { name: 'Hola, Ana' }).waitFor();
  assert.deepEqual(await page.locator('header a').filter({ visible: true }).allInnerTexts(), [
    'Inicio', 'Movimientos', 'Presupuestos', 'Objetivos', 'Inversiones', 'Informes', 'Ajustes',
  ]);
  assert.equal(await page.getByRole('button', { name: 'Más' }).count(), 0);
  assert.equal(await page.getByRole('button', { name: 'Ocultar importes' }).count(), 1);
  assert.equal(await colorsTheBar(page), false);
  await page.context().close();
}

const app = await startApp();
try {
  const results = await Promise.allSettled(names.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      await Promise.all([nothingIsCovered, menuAndHeader, sheets, raisedByIOS, computer].map((test) => test(browser, app.url)));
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
