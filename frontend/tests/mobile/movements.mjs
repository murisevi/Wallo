/**
 * The movements on a phone: the list by days, the sheets, and going back from them. After
 * npm run build, with Playwright and its browsers installed:
 *   node tests/mobile/movements.mjs [webkit|chromium ...]
 * The bank is invented (bank.mjs): no backend is required.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { createBank } from './bank.mjs';

const names = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const PHONE = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' };

async function openPhone(browser, url, { count = 200, path = '/transactions', standalone = false, ...options } = {}) {
  const app = await newPage(browser, url, { ...PHONE, ...options });
  const bank = createBank(count);
  app.answer = bank.answer;
  if (standalone) {
    await app.page.addInitScript(() => Object.defineProperty(navigator, 'standalone', { value: true }));
  }
  await app.page.goto(`${url}${path}`);
  await app.page.locator('[data-movement]').first().waitFor();
  const row = (id) => app.page.locator(`[data-movement="${id}"]`);
  const sheet = app.page.getByRole('dialog', { name: 'Movimiento' });
  return { ...app, bank, row, sheet, close: () => app.page.context().close() };
}

const scrollOf = (page) => page.evaluate(() => Math.round(window.scrollY));
const near = (a, b, what) => assert.ok(Math.abs(a - b) <= 2, `${what}: ${a} and ${b}`);

/** Everything of each row is in sight, whatever its length, and nothing moves sideways. */
async function list(browser, url) {
  for (const [width, height] of [[320, 568], [390, 844], [402, 874], [844, 390]]) {
    const { page, row, close } = await openPhone(browser, url, { viewport: { width, height } });
    const where = `${width} px`;
    assert.equal(await page.getByRole('table').count(), 0, where);
    assert.ok((await page.evaluate(() => document.documentElement.scrollWidth)) <= width, where);
    const cut = await page.locator('[data-movement]').evaluateAll((rows) => rows.flatMap((one) => {
      const amount = one.lastElementChild.lastElementChild;
      const title = one.lastElementChild.firstElementChild;
      const [a, t, r] = [amount, title, one].map((node) => node.getBoundingClientRect());
      const isWhole = amount.scrollWidth <= Math.ceil(a.width) && a.right <= r.right && t.right <= a.left && t.width >= 40;
      return isWhole && r.height >= 44 ? [] : [one.textContent];
    }));
    assert.deepEqual(cut, [], where);
    if (width === 390) {
      const text = async (id) => (await row(id).innerText()).replace(/[\s\u00a0]+/g, ' ');
      assert.match(await text('metro'), /Metro Billete Transporte · Pendiente - 12,20 €/);
      assert.match(await text('havn'), /- 86,00 DKK ≈ 11,53 €/);
      assert.match(await text('lumen'), /¿Ocio y deporte\?/);
      assert.match(await text('moved'), /Traspaso: Banco Norte → Nordbank/);
      assert.match(await text('refund'), /Devolución: Ropa y calzado \+ 39,90 €/);
      assert.match(await text('cancelled'), /Cancelado/);
      assert.match(await text('unknown'), /Sin categoría/);
      assert.deepEqual((await page.locator('main h2[id^="day-"]').allInnerTexts()).slice(0, 2), ['Hoy', 'Ayer']);
      const color = (id) => row(id).locator('.tabular-nums').evaluate((it) => getComputedStyle(it).color);
      assert.equal(await color('olivo'), 'rgb(48, 51, 51)', 'expenses in black');
      assert.equal(await color('payroll'), 'rgb(26, 107, 60)', 'incomes in green');
    }
    await close();
  }
}

/** Opening a movement is one step: going back, the cross and Escape close it, all the same. */
async function sheetAndBack(browser, url) {
  const { page, row, sheet, asked, close } = await openPhone(browser, url);
  const steps = () => page.evaluate(() => history.length);
  await row('refund').evaluate((it) => it.scrollIntoView({ block: 'center' }));
  const at = await scrollOf(page);
  const before = await steps();
  const address = page.url();
  const requests = asked.length;
  const ways = {
    'going back': () => page.goBack(),
    'the cross': () => sheet.getByRole('button', { name: 'Cerrar' }).tap(),
    Escape: () => page.keyboard.press('Escape'),
    'a touch outside': () => page.touchscreen.tap(195, 20),
  };
  for (const [way, leave] of Object.entries(ways)) {
    await row('refund').tap();
    await sheet.locator('p', { hasText: 'Zapatería Paso' }).waitFor();
    assert.equal(page.url(), address, 'the address does not say what is open');
    await leave();
    await sheet.waitFor({ state: 'detached' });
    await page.waitForFunction(() => !history.state.walloSheet);
    assert.equal(await steps(), before + 1, `only one step, with ${way}`);
    near(await scrollOf(page), at, `the same place after ${way}`);
  }
  assert.equal(asked.length, requests, 'nothing is asked again');

  // Forward opens it again, and a second touch while it closes does not open two.
  await page.goForward();
  await sheet.waitFor();
  await page.evaluate(() => {
    document.querySelector('dialog').close();
    document.querySelector('[data-movement="olivo"]').click();
  });
  await sheet.waitFor({ state: 'detached' });
  assert.equal(await steps(), before + 1);
  await close();
}

/** To another section and back: the same sheet over the same place of the list. */
async function elsewhereAndBack(browser, url) {
  const { page, row, sheet, close } = await openPhone(browser, url);
  await page.getByRole('button', { name: 'Ver más' }).tap();
  await row('m20').waitFor();
  assert.equal(new URL(page.url()).search, '?page=2');
  await row('music').scrollIntoViewIfNeeded();
  const at = await scrollOf(page);
  await row('music').tap();
  await sheet.getByRole('link', { name: 'Recurrente: Música Onda' }).tap();
  await page.waitForURL('**/recurring?id=r1');
  await page.goBack();
  await sheet.getByText('Música Onda').first().waitFor();
  near(await scrollOf(page), at, 'the list behind the sheet');
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  near(await scrollOf(page), at, 'the list');
  assert.equal(await row('m20').count(), 1, 'what was loaded is still there');

  // One more step leaves the list, and not only its second page.
  await page.getByRole('navigation', { name: 'Secciones' }).getByRole('link', { name: 'Inicio' }).tap();
  await page.waitForURL('**/dashboard');
  await page.goBack();
  await row('m20').waitFor();
  near(await scrollOf(page), at, 'the list after Inicio');
  await close();
}

/** What the sheet showed is forgotten: neither it nor an empty step is left. */
async function reloadWithSheet(browser, url) {
  const { page, row, sheet, close } = await openPhone(browser, url, { path: '/transactions?account_id=norte' });
  await row('olivo').tap();
  await sheet.waitFor();
  await page.reload();
  await row('olivo').waitFor();
  await page.waitForFunction(() => !history.state?.walloSheet);
  assert.equal(await sheet.count(), 0);
  assert.equal(new URL(page.url()).search, '?account_id=norte');
  await row('olivo').tap();
  await sheet.waitFor();
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  await row('olivo').waitFor();
  await close();
}

/** What a computer can do with a movement, from the sheet. */
async function changes(browser, url) {
  const { page, row, sheet, bank, close } = await openPhone(browser, url);
  const said = (text) => sheet.getByRole('status').getByText(text).waitFor();
  const hasCategory = (name) =>
    sheet.getByRole('button', { name: 'Cambiar categoría' }).filter({ hasText: name }).waitFor();
  await row('lumen').tap();
  await sheet.getByRole('button', { name: 'Confirmar Ocio y deporte' }).tap();
  await said('Categoría actualizada en 4 movimientos');
  await hasCategory('Ocio y deporte');

  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  await picker.getByText('Transporte').tap();
  await picker.getByText('Solo este movimiento').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await picker.waitFor({ state: 'detached' });
  await hasCategory('Transporte');
  assert.ok(await sheet.isVisible());

  // Going back with the categories over the sheet closes both.
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  await picker.waitFor();
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  assert.equal(await picker.count(), 0);

  await row('refund').tap();
  await sheet.getByRole('button', { name: 'No es una devolución' }).tap();
  await said('Hecho: ahora cuenta como ingreso');
  await sheet.getByRole('button', { name: 'Deshacer' }).waitFor();
  await sheet.getByRole('button', { name: 'Es un traspaso' }).tap();
  const link = page.getByRole('dialog', { name: /De dónde vinieron/ });
  await link.getByRole('button', { name: 'Cancelar' }).tap();
  await link.waitFor({ state: 'detached' });
  await sheet.getByRole('button', { name: 'Marcar como recurrente' }).tap();
  const recurring = page.getByRole('dialog', { name: 'Nuevo pago o cobro recurrente' });
  await recurring.waitFor();
  await page.keyboard.press('Escape');
  await recurring.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible(), 'only the one on top is closed');
  await page.goBack();

  // In a list of what has no category, a movement leaves it when it gets one.
  bank.setCategory('unknown', null);
  await page.goto(`${url}/transactions?category_id=uncategorized`);
  await row('unknown').tap();
  await sheet.getByRole('button', { name: 'Elegir categoría' }).tap();
  await picker.getByText('Transporte').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await row('unknown').waitFor({ state: 'detached' });
  await sheet.waitFor({ state: 'detached' });
  await page.getByRole('status').getByText('Categoría actualizada').waitFor();
  await page.waitForFunction(() => !history.state.walloSheet);
  await close();
}

/** A movement arrives between two pages: none is shown twice, and none is lost. */
async function pages(browser, url) {
  const { page, row, bank, asked, sheet, close } = await openPhone(browser, url);
  bank.add('new', 0, { description: 'Recién llegado', category: 'food' });
  await page.getByRole('button', { name: 'Ver más' }).tap();
  await row('new').waitFor();
  const ids = await page.locator('[data-movement]').evaluateAll((all) => all.map((one) => one.dataset.movement));
  assert.deepEqual(ids, bank.movements.slice(0, 40).map(({ id }) => id));
  await page.getByText('40 de 201 movimientos').waitFor();
  assert.equal(asked.filter((path) => path === '/transactions/').length, 3, 'the first page, twice');

  // On the second page, and what was loaded is still there.
  await row('m20').tap();
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).tap();
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  await picker.getByText('Ocio y deporte').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).filter({ hasText: 'Ocio y deporte' }).waitFor();
  await page.goBack();
  assert.match(await row('m20').innerText(), /Ocio y deporte/);
  assert.equal(await page.locator('[data-movement]').count(), 40);

  // Without a page in the middle, the list ends there and says so.
  const answer = bank.answer;
  const { page: broken, ...rest } = await newPage(browser, url, PHONE).then((app) => {
    app.answer = (path, request) =>
      new URL(request.url()).searchParams.get('page') === '2' ? { status: 400, json: { detail: 'No' } } : answer(path, request);
    return app;
  });
  await broken.goto(`${url}/transactions?page=3`);
  await broken.getByText('No se pudieron cargar las transacciones.').waitFor();
  assert.equal(await broken.locator('[data-movement]').count(), 20);
  assert.ok(rest.asked.length);
  await broken.context().close();
  await close();
}

/** One leaves and another arrives between two pages: the total is the same, and one is missing. */
async function uneven(browser, url) {
  const shown = (page) => page.locator('[data-movement]').evaluateAll((all) => all.map((one) => one.dataset.movement));
  const swap = (bank, id) => {
    bank.movements.pop();
    bank.add(id, 0, { description: 'Recién llegado' });
  };
  const { page, row, bank, asked, close } = await openPhone(browser, url, { count: 40 });
  const lists = () => asked.filter((path) => path === '/transactions/').length;
  swap(bank, 'new');
  await page.getByRole('button', { name: 'Ver más' }).tap();
  await row('new').waitFor();
  assert.deepEqual(await shown(page), bank.movements.map(({ id }) => id));
  await page.getByText('40 movimientos', { exact: true }).waitFor();
  assert.equal(lists(), 4, 'the two pages, twice');
  await close();

  // It changes each time that it is read: it stops, and does not say that all of it is there.
  const other = await openPhone(browser, url, { count: 40 });
  let changes = 0;
  const server = { isMoving: true };
  await other.page.route('**/transactions/?*page=2*', async (route) => {
    if (server.isMoving) swap(other.bank, `new${(changes += 1)}`);
    await route.fallback();
  });
  // The first page is always from before the change.
  const first = { json: other.bank.list({ page: 1 }) };
  await other.page.route('**/transactions/?*', async (route) => {
    const isFirst = !route.request().url().includes('page=2');
    if (!server.isMoving || !isFirst || route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ ...first, headers: { 'Access-Control-Allow-Origin': '*' } });
  });
  await other.page.getByRole('button', { name: 'Ver más' }).tap();
  const warning = other.page.getByText('puede faltar algún movimiento');
  await warning.waitFor();
  await other.page.waitForTimeout(600);
  assert.equal(changes, 2, 'only once more');
  assert.equal(await other.page.getByText('40 movimientos', { exact: true }).count(), 0);
  server.isMoving = false;
  await other.page.getByRole('button', { name: 'Actualizar', exact: true }).tap();
  await warning.waitFor({ state: 'detached' });
  await other.page.getByText('40 movimientos', { exact: true }).waitFor();
  assert.deepEqual(await shown(other.page), other.bank.movements.map(({ id }) => id));
  await other.close();
}

/** The filters take the place of their sheet: one step back leaves the list as it was. */
async function filters(browser, url) {
  const { page, row, asked, bank, close } = await openPhone(browser, url);
  const sheet = page.getByRole('dialog', { name: 'Filtros' });
  const opener = page.locator('header').getByRole('button', { name: 'Filtros' });
  const steps = () => page.evaluate(() => history.length);
  const shown = () => page.locator('[data-movement]').evaluateAll((all) => all.map((one) => one.dataset.movement));
  const before = await steps();
  const requests = asked.length;
  const first = await row('bread').boundingBox();
  assert.ok(first.y < 320, `the first movement, at ${first.y} px`);

  for (const leave of [() => page.goBack(), () => sheet.getByRole('button', { name: 'Ver movimientos' }).tap(),
    () => sheet.getByRole('button', { name: 'Limpiar' }).tap()]) {
    await opener.tap();
    await sheet.getByLabel('Categoría').waitFor();
    await leave();
    await sheet.waitFor({ state: 'detached' });
    await page.waitForFunction(() => !history.state.walloSheet);
  }
  assert.equal(asked.length, requests, 'nothing has changed, so nothing is asked');
  assert.equal(await steps(), before + 1);

  await opener.tap();
  await sheet.getByLabel('Categoría').selectOption('bars');
  await sheet.getByRole('button', { name: 'Últimos 3 meses' }).tap();
  assert.equal(await sheet.getByRole('button', { name: 'Últimos 3 meses' }).getAttribute('aria-pressed'), 'true');
  await sheet.getByRole('button', { name: 'Ver movimientos' }).tap();
  await sheet.waitFor({ state: 'detached' });
  await row('bread').waitFor({ state: 'detached' });
  await page.getByText(/^Bares y restaurantes · .+ – .+/).waitFor();
  const isBar = new Set(bank.movements.filter((one) => one.category_id === 'bars').map(({ id }) => id));
  assert.ok((await shown()).length > 5 && (await shown()).every((id) => isBar.has(id)));
  const filtered = new URL(page.url()).search;
  // They are in the step of the sheet: the one before is the list without them.
  await page.goBack();
  await row('bread').waitFor();
  assert.equal(await sheet.count(), 0);
  assert.equal(await page.getByRole('button', { name: 'Quitar los filtros' }).count(), 0);

  // What another section links to: it says what is filtered, survives reload and back, and can be left.
  await page.goto(`${url}/transactions${filtered}&counts_as=expense`);
  await page.getByText(/^Bares y restaurantes · Solo gastos y devoluciones · /).waitFor();
  await page.reload();
  await page.getByText(/^Bares y restaurantes · Solo gastos y devoluciones · /).waitFor();
  await page.locator('header').getByRole('button', { name: 'Filtros, hay alguno puesto' }).tap();
  assert.equal(await sheet.getByLabel('Categoría').inputValue(), 'bars');
  assert.equal(await sheet.getByLabel('Cuenta como').inputValue(), 'expense');
  assert.equal(await sheet.getByLabel('Desde').inputValue(), new URLSearchParams(filtered).get('date_from'));
  await page.goBack();
  await page.getByText(/^Bares y restaurantes · Solo gastos y devoluciones · /).waitFor();
  await page.getByRole('button', { name: 'Quitar los filtros' }).tap();
  await row('bread').waitFor();
  assert.equal(new URL(page.url()).search, '');
  await page.goBack();
  await page.getByText(/^Bares y restaurantes · Solo gastos y devoluciones · /).waitFor();
  await page.getByRole('button', { name: 'Quitar los filtros' }).tap();
  await row('bread').waitFor();
  assert.equal(new URL(page.url()).search, '');

  // The search is applied when the keyboard goes away, and it is never in the address.
  const box = page.getByRole('searchbox', { name: 'Buscar movimientos' });
  await box.fill('olivo');
  assert.equal(await row('bread').count(), 1, 'not with each letter');
  await box.press('Enter');
  await row('bread').waitFor({ state: 'detached' });
  await row('olivo').waitFor();
  assert.ok(!page.url().includes('olivo') && !(await page.evaluate(() => JSON.stringify(history.state))).includes('olivo'));
  assert.ok(await box.evaluate((it) => it !== document.activeElement), 'the keyboard goes away');
  // The filters of the sheet are added to it.
  await opener.tap();
  await sheet.getByRole('button', { name: 'Este mes' }).tap();
  await sheet.getByRole('button', { name: 'Ver movimientos' }).tap();
  await page.getByRole('button', { name: 'Quitar los filtros' }).waitFor();
  assert.equal(await box.inputValue(), 'olivo');
  await page.getByRole('button', { name: 'Quitar los filtros' }).tap();
  await page.getByRole('button', { name: 'Quitar los filtros' }).waitFor({ state: 'detached' });
  assert.equal(await box.inputValue(), 'olivo');
  await page.getByRole('button', { name: 'Borrar la búsqueda' }).tap();
  await row('bread').waitFor();

  // Deleting what was not searched yet does not search it.
  const [length, count] = [await steps(), asked.length];
  await box.fill('nada');
  await page.getByRole('button', { name: 'Borrar la búsqueda' }).tap();
  assert.deepEqual([await steps(), asked.length, await box.inputValue()], [length, count, '']);

  // An account, with its balance.
  await page.getByRole('button', { name: /Nordbank/ }).first().tap();
  await page.getByText('Saldo', { exact: true }).waitFor();
  await row('bread').waitFor({ state: 'detached' });
  assert.deepEqual(await shown(), ['havn', 'longdkk']);
  assert.equal(await page.getByRole('button', { name: /por confirmar/ }).count(), 0);
  await close();
}

/** The shops to confirm: a line, its sheet, and back to it from each shop. */
async function toConfirm(browser, url) {
  const { page, row, close } = await openPhone(browser, url);
  const sheet = page.getByRole('dialog', { name: 'Por confirmar' });
  const line = page.getByRole('button', { name: /por confirmar$/ });
  const shopOf = (id) => sheet.locator(`[data-unconfirmed-shop="${id}"]`);
  await page.getByRole('button', { name: '2 comercios por confirmar' }).tap();
  for (const leave of [() => page.goBack(), () => page.getByRole('button', { name: 'Volver a todos' }).tap()]) {
    await shopOf('unknown').tap();
    await page.waitForURL('**merchant_of=unknown**');
    await page.getByRole('heading', { name: /Movimientos sin categoría de/ }).waitFor();
    assert.equal(await sheet.count(), 0);
    // The list of before stays until the one of the shop arrives.
    await row('bread').waitFor({ state: 'detached' });
    assert.equal(await page.locator('[data-movement]').count(), 1);
    await leave();
    await shopOf('unknown').waitFor();
    await page.waitForFunction(() => document.activeElement?.dataset.unconfirmedShop === 'unknown');
    assert.equal(new URL(page.url()).search, '');
  }

  await sheet.getByRole('button', { name: 'Confirmar Ocio y deporte para Tienda Lumen' }).tap();
  await sheet.getByRole('status').waitFor();
  await shopOf('lumen').waitFor({ state: 'detached' });
  await sheet.getByRole('button', { name: /Elegir la categoría de/ }).tap();
  const picker = page.getByRole('dialog', { name: /categoría/ });
  await picker.getByText('Transporte').tap();
  await picker.getByRole('button', { name: 'Guardar' }).tap();
  await sheet.getByText('No queda ningún comercio por confirmar.').waitFor();
  await page.goBack();
  await sheet.waitFor({ state: 'detached' });
  assert.equal(await line.count(), 0);
  assert.match(await row('lumen').innerText(), /Ocio y deporte/);
  await close();

  // A shop opened from nowhere still has a way to all of them.
  const alone = await openPhone(browser, url, { path: '/transactions?category_id=uncategorized&merchant_of=unknown' });
  await alone.page.getByRole('button', { name: 'Volver a todos' }).tap();
  await alone.row('bread').waitFor();
  await alone.close();
}

/** Pulling down updates the list, and does nothing with a sheet open. */
async function pulling(browser, url) {
  const app = await openPhone(browser, url, { standalone: true });
  const { page, asked, row, sheet, close } = app;
  const pull = (on) => page.evaluate((selector) => {
    const target = document.querySelector(selector);
    const touch = (type, name, y) => target.dispatchEvent(
      Object.assign(new Event(type, { bubbles: true }), { [name]: [{ clientX: 150, clientY: y }] }));
    touch('touchstart', 'touches', 200);
    touch('touchend', 'changedTouches', 340);
  }, on);
  const syncs = () => asked.filter((path) => /sync/.test(path)).length;
  await page.waitForLoadState('networkidle');
  const start = syncs();
  await pull('[data-movement="olivo"]');
  await page.waitForTimeout(400);
  const after = syncs();
  assert.ok(after > start, `the list is updated: ${asked.join(' ')}`);
  await page.evaluate(() => window.scrollTo(0, 0));
  await row('bread').tap();
  await sheet.waitFor();
  await pull('dialog h2');
  await pull('dialog');
  await page.goBack();
  await page.getByRole('button', { name: 'Filtros' }).tap();
  await pull('dialog select');
  await page.waitForTimeout(400);
  assert.equal(syncs(), after, 'not with a sheet open');
  await close();
}

/** With the eye closed there is no amount nor whole IBAN, neither in the list nor in a sheet. */
async function eyeClosed(browser, url) {
  const { page, row, sheet, close } = await openPhone(browser, url);
  await page.getByRole('button', { name: 'Ocultar importes' }).filter({ visible: true }).tap();
  await page.locator('[data-movement] [data-amount]').first().waitFor();
  const nothingSeen = async (where) => {
    const found = await page.evaluate(() => {
      const texts = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) if (!walker.currentNode.parentElement.closest('script, style')) texts.push(walker.currentNode.nodeValue);
      for (const one of document.querySelectorAll('[title], [aria-label]')) texts.push(one.title, one.ariaLabel ?? '');
      const digits = [...document.querySelectorAll('[data-amount]')].map((one) => one.textContent).filter((text) => /\d/.test(text));
      return { texts, digits };
    });
    assert.deepEqual(found.digits, [], where);
    assert.deepEqual(found.texts.filter((text) => /\d[.,]\d{2}(?!\d)/.test(text) || /[A-Z]{2}\d{14,}/.test(text)), [], where);
  };
  await nothingSeen('the list');
  for (const id of ['olivo', 'havn', 'moved', 'refund', 'music', 'cancelled', 'long']) {
    await row(id).tap();
    await sheet.locator('summary').tap();
    await sheet.getByText('IBAN', { exact: true }).waitFor();
    await nothingSeen(id);
    await page.goBack();
    await sheet.waitFor({ state: 'detached' });
  }
  await page.getByRole('button', { name: '2 comercios por confirmar' }).tap();
  await nothingSeen('the shops');
  await page.goBack();
  await page.getByRole('button', { name: /Nordbank/ }).first().tap();
  await page.getByText('Saldo', { exact: true }).waitFor();
  await nothingSeen('an account');
  await close();
}

/** With the longest names and amounts, the sheets fit and a finger too. */
async function sizes(browser, url) {
  for (const [width, height] of [[320, 568], [390, 844], [402, 874], [844, 390]]) {
    const { page, row, sheet, close } = await openPhone(browser, url, { viewport: { width, height } });
    const fits = async (dialog, what) => {
      const where = `${what}, ${width} px`;
      await dialog.waitFor();
      const found = await dialog.evaluate((it) => ({
        isWide: it.scrollWidth > it.clientWidth,
        small: [...it.querySelectorAll('a, button, input, select, summary')].filter((one) => one.checkVisibility())
          .filter((one) => one.getBoundingClientRect().height < 44).map((one) => one.outerHTML.slice(0, 90)),
        cut: [...it.querySelectorAll('.tabular-nums')].filter((one) => one.checkVisibility())
          .filter((one) => one.scrollWidth > Math.ceil(one.getBoundingClientRect().width) + 1).map((one) => one.textContent),
      }));
      assert.deepEqual(found, { isWide: false, small: [], cut: [] }, where);
      const box = await dialog.boundingBox();
      assert.ok(box.y >= 0 && Math.abs(box.y + box.height - height) < 1, where);
    };
    for (const id of ['long', 'longdkk', 'moved', 'refund', 'music', 'lumen']) {
      await row(id).tap();
      await sheet.locator('summary').tap();
      await fits(sheet, id);
      await page.goBack();
      await sheet.waitFor({ state: 'detached' });
    }
    const opened = async (button, name) => {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.getByRole('button', { name: button }).tap();
      await fits(page.getByRole('dialog', { name }), name);
      await page.goBack();
      await page.getByRole('dialog', { name }).waitFor({ state: 'detached' });
    };
    await opened('Filtros', 'Filtros');
    await opened(/por confirmar$/, 'Por confirmar');
    for (const [name, amount] of [[/Banco Norte/, '1.234.567,89'], [/Caja Rural/, '75,20']]) {
      await page.getByRole('button', { name }).first().tap();
      const balance = page.locator('main').getByText(amount).first();
      await balance.waitFor();
      const right = await balance.evaluate((it) => it.getBoundingClientRect().right);
      assert.ok(right <= width && (await page.evaluate(() => document.documentElement.scrollWidth)) <= width);
    }
    await close();
  }
}

/** Twelve thousand movements, and a thousand of them loaded. */
async function many(browser, url) {
  const { page, row, sheet, close } = await openPhone(browser, url, { count: 12_000, path: '/transactions?page=50' });
  await page.waitForFunction(() => document.querySelectorAll('[data-movement]').length === 1000);
  assert.equal(await page.getByRole('button', { name: 'Ver más' }).count(), 0);
  await page.getByText('1000 de 12000 movimientos').waitFor();
  const { slowest, frames } = await page.evaluate(async () => {
    const times = [];
    let last = performance.now();
    for (let y = 0; y < document.documentElement.scrollHeight; y += 700) {
      window.scrollTo(0, y);
      await new Promise(requestAnimationFrame);
      const now = performance.now();
      times.push(now - last);
      last = now;
    }
    times.sort((a, b) => a - b);
    return { slowest: Math.round(times[Math.floor(times.length * 0.95)]), frames: times.length };
  });
  const started = Date.now();
  await row('m900').tap();
  await sheet.waitFor();
  const opening = Date.now() - started;
  console.log(`  1000 rows: 95 % of ${frames} frames under ${slowest} ms; a sheet opens in ${opening} ms`);
  assert.ok(slowest < 50, `${slowest} ms for a frame`);
  assert.ok(opening < 1500, `${opening} ms to open a sheet`);
  await close();
}

const TESTS = {
  list, sheetAndBack, elsewhereAndBack, reloadWithSheet, changes, pages, uneven, filters, toConfirm, pulling, eyeClosed, sizes,
};

const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  await Promise.all(names.map(async (name) => {
    const browser = await playwright[name].launch();
    const run = async ([title, test]) => {
      if (only && !only.includes(title)) return;
      try {
        await test(browser, app.url);
        console.log(name, title, 'ok');
      } catch (error) {
        console.log(name, title, error.stack ?? error);
        process.exitCode = 1;
      }
    };
    await Promise.all(Object.entries(TESTS).map(run));
    // Alone: it measures time.
    await run(['many', many]);
    await browser.close();
  }));
} finally {
  app.stop();
}
