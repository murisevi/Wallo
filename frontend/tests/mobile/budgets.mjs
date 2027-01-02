/**
 * The windows of Presupuestos on a phone, and the list of categories that they share with
 * Movimientos, with a finger and the keyboard open. After npm run build, with Playwright and
 * its browsers installed:
 *   node tests/mobile/budgets.mjs [webkit|chromium ...]
 * With SHOTS=folder it also saves how they look, and ONLY=case,case runs only those. The bank is
 * invented, and so is the keyboard: as on an iPhone, it comes and goes a while after the focus.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { CATEGORIES, createBank } from './bank.mjs';

const names = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const PHONE = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' };
const KEYBOARD = 336;
const SETTLED = 400;

const MORE = ['Belleza', 'Educación', 'Hogar', 'Impuestos', 'Mascotas', 'Regalos', 'Seguros', 'Tecnología', 'Viajes']
  .map((name) => ({ ...CATEGORIES[0], id: name, name, display_name: name, icon: 'home', quick_order: null }));
const ALL = [...CATEGORIES, ...MORE];
const budget = (id, limit) => {
  const { display_name, icon, color } = ALL.find((one) => one.id === id);
  return {
    id: `b-${id}`, category_id: id, category_name: id, category_display_name: display_name, category_icon: icon, category_color: color,
    amount_limit: limit, amount_spent: '10.00', percentage: 10, month: 1, year: 2027,
  };
};

async function openBudgets(browser, url, options = {}) {
  const app = await newPage(browser, url, { ...PHONE, ...options });
  const { page } = app;
  page.setDefaultTimeout(15_000);
  const bank = createBank(20);
  const sent = [];
  let budgets = [budget('food', '350.00'), budget('bars', '160.00'), budget('transport', '40.00')];
  app.answer = (path, request) => {
    const method = request.method();
    if (path === '/budgets/categories' || (path === '/categories/' && method === 'GET')) return { json: ALL };
    if (path.startsWith('/budgets/') && method !== 'GET') {
      sent.push([method, path.split('/').at(-1), request.postDataJSON()]);
      if (method !== 'DELETE') return { json: budgets[0] };
      budgets = budgets.filter(({ id }) => !path.endsWith(id));
      return { status: 204 };
    }
    if (path !== '/budgets/') return bank.answer(path, request);
    return { json: {
      month: 1, year: 2027, total_limit: '550.00', total_spent: '30.00', total_available: '520.00', percentage: 5, status: 'DENTRO DEL LÍMITE',
      comparison_message: '', budgets, unconverted_currencies: [], pending_count: 0,
    } };
  };
  await page.addInitScript((tall) => {
    const fake = Object.assign(new EventTarget(), { height: innerHeight, offsetTop: 0, scale: 1 });
    Object.defineProperty(window, 'visualViewport', { value: fake });
    let timer;
    const follow = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const height = innerHeight - (document.activeElement?.matches('input:not([type=radio])') ? tall : 0);
        if (height === fake.height) return;
        fake.height = height;
        fake.dispatchEvent(new Event('resize'));
      }, 200);
    };
    document.addEventListener('focusin', follow);
    document.addEventListener('focusout', follow);
  }, KEYBOARD);
  // There is a page before, to go back to it.
  await page.goto(`${url}/goals`);
  await page.goto(`${url}/budgets`);
  await page.getByRole('main').getByText('Disponible').waitFor();
  const dialog = (name) => page.getByRole('dialog', { name, exact: true });
  const [edit, create] = [dialog('Editar Presupuestos'), dialog('Nuevo Presupuesto')];
  return {
    page, sent, edit, create,
    question: page.getByRole('alertdialog'),
    settled: () => page.waitForTimeout(SETTLED),
    openEdit: async () => {
      await page.getByRole('button', { name: 'Editar presupuestos' }).first().tap();
      await edit.waitFor();
    },
    openCreate: async () => {
      await page.getByRole('button', { name: 'Nuevo presupuesto' }).filter({ visible: true }).first().tap();
      await create.getByRole('searchbox').waitFor();
    },
    shoot: async (name) => {
      if (!process.env.SHOTS) return;
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: `${process.env.SHOTS}/${browser.browserType().name()}-${name}.png` });
    },
    close: () => page.context().close(),
  };
}

/** A finger where it is now: unlike tap(), it does not wait nor look for it again. */
async function touch(page, locator) {
  const { x, y, width, height } = await locator.boundingBox();
  await page.touchscreen.tap(x + width / 2, y + height / 2);
}

const hasFocus = (locator) => locator.evaluate((it) => it === document.activeElement);
const topOf = async (locator) => Math.round((await locator.boundingBox()).y);

/** Touching a category, and not only its small field, is writing its limit. */
async function nameIsField(browser, url) {
  const { page, edit, openEdit, settled, shoot, close } = await openBudgets(browser, url);
  await openEdit();
  await shoot('1-editar');
  const field = edit.getByLabel('Límite de Transporte');
  await touch(page, edit.getByText('Transporte', { exact: true }));
  assert.ok(await hasFocus(field));
  await settled();
  await shoot('2-editar-teclado');
  const { y, height } = await field.boundingBox();
  assert.ok(y + height < 844 - KEYBOARD, 'over the keyboard');
  await close();
}

/** What is written takes the place of the limit that there was: "55" was "40.0055". */
async function typingReplaces(browser, url) {
  const { page, edit, sent, openEdit, settled, close } = await openBudgets(browser, url);
  await openEdit();
  for (const [where, value] of [[edit.getByLabel('Límite de Transporte'), '55'], [edit.getByText('Bares y restaurantes'), '99.5']]) {
    await touch(page, where);
    await settled();
    await page.keyboard.type(value);
  }
  // With the keyboard open, one touch is enough to save.
  await touch(page, edit.getByRole('button', { name: 'Guardar Cambios' }));
  await edit.waitFor({ state: 'detached' });
  const limits = Object.fromEntries(sent.map(([, id, body]) => [id, body.amount_limit]));
  assert.deepEqual(limits, { 'b-transport': 55, 'b-bars': 99.5 });
  await close();
}

/** An empty limit is not saved: before, the window closed as if it were. */
async function emptyLimit(browser, url) {
  const { edit, sent, openEdit, settled, close } = await openBudgets(browser, url);
  await openEdit();
  const field = edit.getByLabel('Límite de Transporte');
  await field.fill('');
  await edit.getByRole('button', { name: 'Guardar Cambios' }).tap();
  await settled();
  assert.ok(await edit.isVisible());
  assert.ok(await hasFocus(field), 'where it is missing');
  assert.equal(sent.length, 0);
  await close();
}

/** The bin is next to the field: a finger that misses does not remove anything. */
async function removing(browser, url) {
  const { edit, sent, openEdit, shoot, close } = await openBudgets(browser, url);
  await openEdit();
  const bin = edit.getByRole('button', { name: 'Eliminar presupuesto de Bares y restaurantes' });
  const ask = edit.getByRole('group', { name: 'Quitar Bares y restaurantes' });
  await bin.tap();
  await ask.waitFor();
  await shoot('3-quitar');
  assert.equal(sent.length, 0);
  await ask.getByRole('button', { name: 'No' }).tap();
  await bin.tap();
  await ask.getByRole('button', { name: 'Quitar' }).tap();
  await ask.waitFor({ state: 'detached' });
  assert.deepEqual(sent, [['DELETE', 'b-bars', null]]);
  assert.equal(await edit.getByRole('spinbutton').count(), 2);
  await close();
}

/** With the keyboard open, the first touch counts: the sheet went down before the click. */
async function searchAndChoose(browser, url) {
  const { page, create, sent, openCreate, settled, shoot, close } = await openBudgets(browser, url);
  await openCreate();
  await shoot('4-nuevo');
  await create.getByRole('searchbox').tap();
  await settled();
  await page.keyboard.type('via');
  await settled();
  await shoot('5-nuevo-buscar');
  await touch(page, create.getByText('Viajes', { exact: true }));
  const change = create.getByRole('button', { name: /^Viajes.*Cambiar$/ });
  await change.waitFor();
  await settled();
  await shoot('6-nuevo-elegida');
  assert.equal(await create.getByRole('searchbox').count(), 0);

  // Another one: the list opens with the one that it has in sight.
  await change.tap();
  assert.equal(await create.getByRole('button', { name: 'Viajes', pressed: true }).count(), 1);
  await create.getByText('Ropa y calzado', { exact: true }).tap();
  const field = create.getByLabel(/Límite mensual/);
  await field.tap();
  await settled();
  await shoot('7-nuevo-importe');
  for (const one of [create.getByText('Ropa y calzado'), field, create.getByRole('button', { name: 'Crear Presupuesto' })]) {
    const { y, height } = await one.boundingBox();
    assert.ok(y >= 0 && y + height <= 844 - KEYBOARD, 'all of it in sight over the keyboard');
  }
  await page.keyboard.type('75');
  await touch(page, create.getByRole('button', { name: 'Crear Presupuesto' }));
  await create.waitFor({ state: 'detached' });
  assert.deepEqual(sent.map(([method, , body]) => [method, body.category_id, body.amount_limit]), [['POST', 'clothes', 75]]);
  await close();
}

/** One thing scrolls, and not a list in another one. Searching does not move the field. */
async function listStaysStill(browser, url) {
  const { page, create, openCreate, settled, close } = await openBudgets(browser, url);
  await openCreate();
  await create.getByText(/^Más categorías/).tap();
  const scrollers = await create.evaluate((it) =>
    [it, ...it.querySelectorAll('*')].filter((one) => one.scrollHeight > one.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(one).overflowY)).length);
  assert.equal(scrollers, 1);
  const last = create.getByText('Viajes', { exact: true });
  await last.scrollIntoViewIfNeeded();
  await touch(page, last);
  await create.getByRole('button', { name: /Cambiar$/ }).tap();

  const search = create.getByRole('searchbox');
  const at = await topOf(search);
  await search.tap();
  await settled();
  for (const text of ['', 'v', 'via', 'viajx']) {
    await search.fill(text);
    await settled();
    assert.equal(await topOf(search), at, `searching "${text}"`);
  }
  await close();
}

/** One that has a limit is not in the list, and it says why. */
async function alreadyUsed(browser, url) {
  const { page, create, openCreate, shoot, close } = await openBudgets(browser, url);
  await openCreate();
  await create.getByRole('searchbox').tap();
  await page.keyboard.type('transp');
  await create.getByText('Ya tiene límite este mes: Transporte').waitFor();
  await shoot('8-nuevo-ya-tiene');
  assert.equal(await create.getByText('Ninguna coincide').count(), 0);
  await close();
}

/** Going back closes only the window, and asks if something would be lost. */
async function goingBack(browser, url) {
  const { page, edit, create, question, openEdit, openCreate, settled, close } = await openBudgets(browser, url);
  const isHere = () => assert.equal(new URL(page.url()).pathname, '/budgets');
  const change = {
    edit: () => edit.getByLabel('Límite de Transporte').fill('77'),
    create: () => create.getByText('Ocio y deporte').tap(),
  };
  for (const [name, sheet, open] of [['edit', edit, openEdit], ['create', create, openCreate]]) {
    for (const leave of [() => page.goBack(), () => sheet.getByRole('button', { name: 'Cancelar' }).tap()]) {
      await open();
      await leave();
      await sheet.waitFor({ state: 'detached' });
      await page.waitForFunction(() => !history.state?.walloSheet);
      isHere();
    }
    await open();
    await change[name]();
    await page.goBack();
    await question.getByRole('button', { name: 'Seguir editando' }).tap();
    assert.ok(await sheet.isVisible());
    await page.goBack();
    await question.getByRole('button', { name: 'Salir sin guardar' }).tap();
    await sheet.waitFor({ state: 'detached' });
    await page.waitForFunction(() => !history.state?.walloSheet && !history.state?.walloGuard);
    isHere();
  }
  // A reload forgets the window, and its step.
  await openEdit();
  await page.reload();
  await page.getByRole('main').getByText('Disponible').waitFor();
  await settled();
  assert.equal(await edit.count(), 0);
  await page.goBack();
  await page.waitForURL('**/goals');
  await close();
}

/** The same list in a movement, where what depends on the category comes after it. */
async function inMovements(browser, url) {
  const { page, settled, shoot, close } = await openBudgets(browser, url);
  await page.goto(`${url}/transactions`);
  await page.locator('[data-movement="bread"]').tap();
  await page.getByRole('button', { name: 'Cambiar categoría' }).tap();
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  const save = picker.getByRole('button', { name: 'Guardar' });
  await picker.getByRole('searchbox').tap();
  await settled();
  await shoot('9-movimiento-buscar');
  assert.ok(await save.isDisabled());
  await page.keyboard.type('via');
  await settled();
  await touch(page, picker.getByText('Viajes', { exact: true }));
  await picker.getByRole('button', { name: /^Viajes.*Cambiar$/ }).waitFor();
  await picker.getByText('Aplicar a').waitFor();
  await settled();
  await shoot('10-movimiento-elegida');
  await save.tap();
  await picker.waitFor({ state: 'detached' });
  await close();
}

/** Every button and field of them is at least 44 px, and nothing moves sideways. */
async function fingers(browser, url) {
  for (const viewport of [{ width: 320, height: 568 }, { width: 390, height: 844 }, { width: 844, height: 390 }]) {
    const { edit, create, page, openEdit, openCreate, shoot, close } = await openBudgets(browser, url, { viewport });
    const fits = async (sheet, what) => {
      const wrong = await sheet.evaluate((it) => [
        ...(it.scrollWidth > it.clientWidth ? ['it moves sideways'] : []),
        ...[...it.querySelectorAll('button, input')].filter((one) => one.checkVisibility())
          .map((one) => [one.getBoundingClientRect(), one.ariaLabel || one.textContent])
          .filter(([{ width, height }]) => width < 44 || height < 43.5).map(([box, name]) => `${name}: ${box.width}×${box.height}`),
      ]);
      assert.deepEqual(wrong, [], `${what}, ${viewport.width} px`);
    };
    await openEdit();
    await shoot(`${viewport.width}-editar`);
    await fits(edit, 'edit');
    await edit.getByRole('button', { name: /^Eliminar/ }).first().tap();
    await shoot(`${viewport.width}-quitar`);
    await fits(edit, 'removing');
    await page.goBack();
    await edit.waitFor({ state: 'detached' });
    await openCreate();
    await fits(create, 'the list');
    await create.getByText('Ocio y deporte').tap();
    await shoot(`${viewport.width}-elegida`);
    await fits(create, 'the limit');
    await close();
  }
}

/** On a computer, as always: the list and the limit together, and the bin at once. */
async function computer(browser, url) {
  const { edit, create, sent, page, openEdit, openCreate, close } = await openBudgets(browser, url, {
    viewport: { width: 1280, height: 800 }, isMobile: false,
  });
  await openCreate();
  await create.getByText('Ocio y deporte').tap();
  assert.ok(await create.getByRole('radio', { name: /Ocio/ }).isChecked());
  assert.ok(await create.getByLabel(/Límite mensual/).isVisible());
  await create.getByRole('button', { name: 'Cancelar' }).tap();
  await page.getByRole('button', { name: 'Salir sin guardar' }).tap();
  await create.waitFor({ state: 'detached' });
  await openEdit();
  await edit.getByRole('button', { name: /^Eliminar presupuesto de Trans/ }).tap();
  await edit.getByLabel('Límite de Transporte').waitFor({ state: 'detached' });
  assert.equal(sent.length, 1);
  await close();
}

const TESTS = {
  nameIsField, typingReplaces, emptyLimit, removing, searchAndChoose, listStaysStill, alreadyUsed, goingBack, inMovements, fingers, computer,
};
const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  await Promise.all(names.map(async (name) => {
    const browser = await playwright[name].launch();
    await Promise.all(Object.entries(TESTS).map(async ([title, test]) => {
      if (only && !only.includes(title)) return;
      try {
        await test(browser, app.url);
        console.log(name, title, 'ok');
      } catch (error) {
        console.log(name, title, error.stack ?? error);
        process.exitCode = 1;
      }
    }));
    await browser.close();
  }));
} finally {
  app.stop();
}
