/**
 * Leaving a window, with what is not saved and while it does something slow. After npm run
 * build, with Playwright and its browsers installed:
 *   node tests/mobile/closing.mjs [webkit|chromium ...]
 * The answers are synthetic, and the test decides when each one arrives.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { CONNECTION, slowServer, WINDOWS } from './windows.mjs';

const engines = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];
const SIZES = {
  phone: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, reducedMotion: 'reduce' },
  computer: { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' },
};
const FAILS = { status: 400, json: { detail: 'No ha ido bien' } };
/** So long after a touch, a window that closes has closed. */
const A_MOMENT = 250;

/** `change` can give another answer to what is read: it gets the usual one. */
async function open(browser, url, size, change = (_path, usual) => usual) {
  const app = await newPage(browser, url, SIZES[size]);
  app.page.setDefaultTimeout(8000);
  const server = slowServer();
  app.answer = async (path, request) => change(path, await server.answer(path, request));
  const question = app.page.getByRole('alertdialog');
  return { ...app, server, question, close: () => app.page.context().close() };
}

/** What can be written or chosen in a window, and is not blocked. */
const unlocked = (sheet) => sheet.locator('input, select, textarea').evaluateAll((all) =>
  all.filter((one) => !one.matches(':disabled')).map((one) => one.id || one.getAttribute('aria-label') || one.name || one.type));

/** As the button of the browser: the page may put back the step at once. */
const goBack = (page) => page.evaluate(() => window.history.back());
/** As fast as someone can press it. */
async function goBackTimes(page, times) {
  for (let time = 0; time < times; time += 1) {
    await goBack(page);
    await page.waitForTimeout(80);
  }
}

/** What the user can do to leave a window. */
function waysOut(page, sheet) {
  return {
    Escape: () => page.keyboard.press('Escape'),
    'a touch outside': () => page.mouse.click(4, 4),
    'the cross': () => sheet.getByRole('button', { name: /^Cerrar/ }).click(),
    Cancelar: () => sheet.getByRole('button', { name: 'Cancelar', exact: true }).click(),
  };
}

async function eachWindow(browser, url, size) {
  const results = await Promise.allSettled(WINDOWS.map((one) => oneWindow(browser, url, size, one)));
  const failed = results.flatMap(({ reason }, index) => (reason ? `${WINDOWS[index].name}: ${reason.message}` : []));
  assert.equal(failed.length, 0, failed.join('\n'));
}

async function oneWindow(browser, url, size, one) {
  const { page, server, question, close } = await open(browser, url, size);
  const sheet = page.getByRole('dialog', { name: one.name, exact: true });
  const field = one.field(sheet);
  const show = async () => {
    await one.open(page);
    // On a phone, the limit of a budget is seen once its category is chosen.
    await field.waitFor({ state: 'attached' });
  };
  await page.goto(`${url}/${one.path}`);
  await show();
  const ways = waysOut(page, sheet);
  if ((await sheet.getByRole('button', { name: 'Cancelar', exact: true }).count()) === 0) delete ways.Cancelar;
  if ((await sheet.getByRole('button', { name: /^Cerrar/ }).count()) === 0) delete ways['the cross'];
  // Without anything to lose, it leaves the page: see goingBack.
  const allWays = { ...ways, 'going back': () => goBack(page) };

  for (const [way, leave] of Object.entries(ways)) {
    const what = `${one.name}, ${size}, with ${way}`;
    // Without changes, at once.
    await leave();
    const isOnlyForm = one.isForm && ['Escape', 'Cancelar'].includes(way);
    if (isOnlyForm) await field.waitFor({ state: 'detached' });
    else await sheet.waitFor({ state: 'detached' }).catch(() => assert.fail(`it does not close: ${what}`));
    if (isOnlyForm) await sheet.getByRole('button', { name: 'Editar' }).click();
    else await show();

    // With them, it asks, and staying loses nothing.
    const before = await field.inputValue();
    await one.before?.(sheet);
    await field.fill(one.value);
    await leave();
    await question.waitFor().catch(() => assert.fail(`it does not ask: ${what}`));
    await question.getByRole('button', { name: 'Seguir editando' }).click();
    await question.waitFor({ state: 'detached' });
    assert.equal(await field.inputValue(), one.value, what);
    await leave();
    await question.getByRole('button', { name: 'Salir sin guardar' }).click();
    await field.waitFor({ state: 'detached' });
    if (one.isForm && way === 'Cancelar') {
      assert.ok(await sheet.isVisible(), what);
      await sheet.getByRole('button', { name: 'Editar' }).click();
    } else {
      await sheet.waitFor({ state: 'detached' });
      const focused = await page.evaluate(() => document.activeElement.tagName);
      assert.equal(focused, 'BUTTON', `the focus goes back: ${what}`);
      await show();
    }
    assert.equal(await field.inputValue(), before, `it is not kept after leaving: ${what}`);
  }

  // Pressing it again and again does not force it either.
  await one.before?.(sheet);
  await field.fill(one.value);
  for (let times = 0; times < 5; times += 1) await page.keyboard.press('Escape');
  await page.waitForTimeout(A_MOMENT);
  assert.ok(await sheet.isVisible(), `Escape five times, ${one.name}`);
  if (await question.count()) await question.getByRole('button', { name: 'Seguir editando' }).click();

  // While it saves it stays, and says why. If it fails, it can be left.
  await one.before?.(sheet);
  await sheet.getByRole('button', { name: one.save, exact: true }).click();
  await page.waitForTimeout(A_MOMENT);
  assert.deepEqual(await unlocked(sheet), [], `nothing else can be written in it: ${one.name}`);
  for (const [way, leave] of Object.entries(allWays)) {
    await leave();
    await question.getByText(one.says).waitFor().catch(() => assert.fail(`it does not say it: ${one.name}, with ${way}`));
    await question.getByRole('button', { name: 'Entendido' }).click();
    await question.waitFor({ state: 'detached' });
  }
  await ways.Escape();
  await question.waitFor();
  assert.ok(await sheet.isVisible());
  await server.end(FAILS);
  await question.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible(), `it is still there after failing: ${one.name}`);
  assert.equal(server.held.length, 0, `sent only once: ${one.name}`);
  assert.ok((await unlocked(sheet)).length > 0, `it can be corrected: ${one.name}`);
  assert.equal(await field.inputValue(), one.value, `what was written is still there: ${one.name}`);
  // Who has only saved goes on where they were.
  await field.focus();
  await sheet.getByRole('button', { name: one.save, exact: true }).evaluate((button) => button.click());
  await server.end(FAILS);
  await page.waitForFunction((value) => document.activeElement?.value === value, one.value)
    .catch(() => assert.fail(`and the focus: ${one.name}`));
  await ways['a touch outside']();
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await sheet.waitFor({ state: 'detached' });
  await close();
}

/** B1: changing the query downloads its data, whatever the user does meanwhile. */
async function connection(browser, url, size) {
  const sync = ({ path, method }) => method === 'POST' && path === '/investments/sync';
  for (const leave of ['staying', 'going back']) {
    const { page, server, question, close } = await open(browser, url, size);
    await page.goto(`${url}/settings`);
    await page.locator('a[href="/investments"]').filter({ visible: true }).click();
    const one = WINDOWS.find(({ path }) => path === 'investments');
    const sheet = page.getByRole('dialog', { name: one.name });
    await one.open(page);
    await one.field(sheet).fill(one.value);
    await sheet.getByRole('button', { name: one.save }).click();
    await page.keyboard.press('Escape');
    await question.getByText(one.says).waitFor();
    if (leave === 'going back') {
      await goBackTimes(page, 2);
      await page.waitForTimeout(A_MOMENT);
      assert.ok(await sheet.isVisible());
    }
    await server.end({ json: { ...CONNECTION, query_id: one.value } });
    await sheet.waitFor({ state: 'detached' });
    await page.waitForTimeout(A_MOMENT);
    assert.ok(server.held.some(sync), `its data is downloaded, ${leave}, ${size}`);
    await close();
  }

  // Disconnecting is not left half way.
  const { page, server, question, close } = await open(browser, url, size);
  await page.goto(`${url}/investments`);
  await WINDOWS.find(({ path }) => path === 'investments').open(page);
  const sheet = page.getByRole('dialog', { name: 'Gestionar conexión' });
  await sheet.getByRole('button', { name: 'Desconectar Interactive Brokers' }).click();
  await sheet.getByRole('button', { name: 'Desconectar', exact: true }).click();
  await page.waitForTimeout(A_MOMENT);
  await page.keyboard.press('Escape');
  await question.getByText('Desconectando Interactive Brokers…').waitFor();
  await server.end(FAILS);
  await question.waitFor({ state: 'detached' });
  await page.keyboard.press('Escape');
  await sheet.waitFor({ state: 'detached' });
  await close();
}

/** B2: the page of the bank opens only from the window that asked for it. */
async function addBank(browser, url, size) {
  const { page, server, question, close } = await open(browser, url, size);
  const bankPage = 'https://bank.test/';
  await page.route(`${bankPage}**`, (route) => route.fulfill({ contentType: 'text/html', body: 'The bank' }));
  await page.goto(`${url}/settings`);
  const opener = page.getByRole('button', { name: 'Añadir banco' });
  const sheet = page.getByRole('dialog', { name: 'Añadir banco' });
  const choose = async () => {
    await sheet.getByRole('button', { name: /Banco Norte/ }).click();
    await sheet.locator('.animate-spin').waitFor();
  };
  await opener.click();
  await choose();
  for (const [way, leave] of Object.entries(waysOut(page, sheet)).slice(0, 3)) {
    await leave();
    await question.getByText('Abriendo la página del banco…').waitFor().catch(() => assert.fail(`Añadir banco, with ${way}`));
    await question.getByRole('button', { name: 'Entendido' }).click();
  }
  await server.end(FAILS);
  await sheet.getByText('No ha ido bien').waitFor();
  await page.keyboard.press('Escape');
  await sheet.waitFor({ state: 'detached' });

  await opener.click();
  assert.equal(await sheet.getByText('No ha ido bien').count(), 0, 'a new window, without what failed before');
  await choose();
  await page.keyboard.press('Escape');
  await question.waitFor();
  await server.end({ json: { url: `${bankPage}login`, state: 's', authorization_id: 'x' } });
  await page.waitForURL(`${bankPage}**`);
  await close();
}

/** Leaving the page cancels the trip to the bank, whatever asked for it, also if they come back. */
async function leaveBeforeBank(browser, url, size) {
  const bankPage = 'https://bank.test/';
  const answer = { json: { url: `${bankPage}login`, state: 's', authorization_id: 'x' } };
  const asks = {
    'Añadir banco': async (page) => {
      await page.getByRole('button', { name: 'Añadir banco' }).click();
      await page.getByRole('dialog').getByRole('button', { name: /Banco Norte/ }).click();
    },
    Renovar: (page) => page.getByRole('button', { name: 'Renovar', exact: true }).click(),
  };
  await Promise.all(Object.entries(asks).map(async ([what, ask]) => {
    for (const comesBack of [false, true]) {
      const { page, server, close } = await open(browser, url, size);
      await page.route(`${bankPage}**`, (route) => route.fulfill({ contentType: 'text/html', body: 'The bank' }));
      await page.goto(`${url}/dashboard`);
      if (size === 'phone') await page.getByRole('button', { name: 'Más' }).click();
      await page.locator('a[href="/settings"]').filter({ visible: true }).first().click();
      await page.waitForURL('**/settings');
      await ask(page);
      await page.waitForTimeout(A_MOMENT);
      await page.goBack();
      await page.waitForURL('**/dashboard');
      if (comesBack) {
        await page.goForward();
        await page.getByRole('button', { name: 'Añadir banco' }).waitFor();
      }
      await server.end(answer);
      await page.waitForTimeout(A_MOMENT);
      assert.equal(new URL(page.url()).pathname, comesBack ? '/settings' : '/dashboard', `${what}, ${comesBack ? 'back again' : 'left'}`);
      // And it can be asked for again.
      if (comesBack) {
        await ask(page);
        await server.end(answer);
        await page.waitForURL(`${bankPage}**`);
      }
      await close();
    }
  }));
}

/** B5: disconnecting a bank ends in its own window. */
async function disconnectBank(browser, url, size) {
  const { page, server, question, close } = await open(browser, url, size);
  await page.goto(`${url}/settings`);
  await page.getByRole('button', { name: 'Desvincular', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: 'Desvincular Demo' });
  const confirm = () => sheet.getByRole('button', { name: 'Desvincular', exact: true }).click();
  await confirm();
  await page.waitForTimeout(A_MOMENT);
  const ways = waysOut(page, sheet);
  delete ways['the cross'];
  for (const [way, leave] of Object.entries(ways)) {
    await leave();
    await question.getByText('Desvinculando Demo…').waitFor().catch(() => assert.fail(`Desvincular, with ${way}`));
    await question.getByRole('button', { name: 'Entendido' }).click();
  }
  await server.end(FAILS);
  await sheet.getByRole('alert').getByText('No ha ido bien').waitFor();
  await page.keyboard.press('Escape');
  await sheet.waitFor({ state: 'detached' });

  await page.getByRole('button', { name: 'Desvincular', exact: true }).click();
  assert.equal(await sheet.getByRole('alert').count(), 0);
  await confirm();
  await server.end({ json: { history_preserved: true, external_closure_status: 'closed', bank_consent_notice: 'Aviso' } });
  await sheet.waitFor({ state: 'detached' });
  await page.getByText('Banco desvinculado localmente').waitFor();
  assert.equal(server.held.length, 0);
  await close();
}

/** The categories and the transfers are windows over another one: each asks for itself. */
async function movement(browser, url) {
  const { page, server, question, close } = await open(browser, url, 'phone');
  await page.goto(`${url}/transactions`);
  await page.locator('[data-movement="olivo"]').click();
  const sheet = page.getByRole('dialog', { name: 'Movimiento' });
  await sheet.getByRole('button', { name: 'Cambiar categoría' }).click();
  const picker = page.getByRole('dialog', { name: 'Editar categoría' });
  await picker.getByText('Transporte').click();
  await picker.getByRole('button', { name: 'Guardar' }).click();
  await page.waitForTimeout(A_MOMENT);
  assert.deepEqual(await unlocked(picker), [], 'the category');
  await server.end(FAILS);
  await picker.getByRole('alert').waitFor();
  await page.keyboard.press('Escape');
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await picker.waitFor({ state: 'detached' });

  await sheet.getByRole('button', { name: 'Es un traspaso' }).click();
  const link = page.getByRole('dialog', { name: /Adónde fueron/ });
  await link.getByText('La otra cuenta no está en Wallo').click();
  await link.getByRole('button', { name: 'Es un traspaso' }).click();
  await page.waitForTimeout(A_MOMENT);
  assert.deepEqual(await unlocked(link), [], 'the transfer');
  await server.end(FAILS);
  await link.getByRole('alert').waitFor();
  await link.getByRole('button', { name: 'Cancelar' }).click();
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await link.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible(), 'only the one on top is closed');

  await sheet.getByRole('button', { name: 'Marcar como recurrente' }).click();
  const recurring = page.getByRole('dialog', { name: 'Nuevo pago o cobro recurrente' });
  await recurring.getByLabel('Nombre').fill('Otro');
  for (let times = 0; times < 3; times += 1) await page.keyboard.press('Escape');
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await recurring.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible());

  // A series chosen and not linked yet is also something to lose.
  await sheet.getByRole('button', { name: 'Vincular a serie existente' }).click();
  await sheet.getByRole('combobox').selectOption('gym');
  await page.keyboard.press('Escape');
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await sheet.waitFor({ state: 'detached' });
  await page.getByRole('button', { name: /^Filtros/ }).click();
  const filters = page.getByRole('dialog', { name: 'Filtros' });
  await filters.getByLabel('Categoría').selectOption('bars');
  await page.keyboard.press('Escape');
  await question.getByRole('button', { name: 'Seguir editando' }).click();
  await filters.getByRole('button', { name: 'Ver movimientos' }).click();
  await filters.waitFor({ state: 'detached' });
  await page.goBack();

  // What its contents do also keeps the sheet.
  await page.locator('[data-movement="lumen"]').click();
  await sheet.getByRole('button', { name: 'Confirmar Ocio y deporte' }).click();
  await sheet.getByRole('button', { name: 'Cerrar' }).click();
  await question.getByText('Guardando la categoría…').waitFor();
  await server.end(FAILS);
  await question.waitFor({ state: 'detached' });
  await sheet.getByRole('button', { name: 'Cerrar' }).click();
  await sheet.waitFor({ state: 'detached' });
  await close();
}

/** Without connection a change fails and says it: nothing waits to be sent when it is back. */
const OFFLINE = /No hay conexión, así que no se ha enviado nada/;

async function offline(browser, url, size) {
  const results = await Promise.allSettled(WINDOWS.map(async (one) => {
    const { page, server, question, close } = await open(browser, url, size);
    const sheet = page.getByRole('dialog', { name: one.name, exact: true });
    const field = one.field(sheet);
    await page.goto(`${url}/${one.path}`);
    await one.open(page);
    await one.before?.(sheet);
    await field.fill(one.value);
    await page.context().setOffline(true);
    await sheet.getByRole('button', { name: one.save, exact: true }).click();
    await sheet.getByRole('alert').getByText(OFFLINE).waitFor();
    assert.equal(await field.inputValue(), one.value, 'what was written is still there');
    await page.keyboard.press('Escape');
    await question.getByRole('button', { name: 'Salir sin guardar' }).click();
    await sheet.waitFor({ state: 'detached' });
    await page.context().setOffline(false);
    await page.waitForTimeout(A_MOMENT);
    assert.equal(server.held.length, 0, 'what was discarded is sent');
    // It is not remembered either in the next one.
    await one.open(page);
    assert.equal(await sheet.getByText(OFFLINE).count(), 0);
    await close();
  }));
  // What has nothing written: a button, and where it says it.
  const buttons = [
    ['budgets', async (page) => {
      await WINDOWS[0].open(page);
      const remove = page.getByRole('button', { name: /^Eliminar presupuesto/ }).first();
      if (size === 'computer') return () => remove.click();
      await remove.click();
      return () => page.getByRole('button', { name: 'Quitar', exact: true }).click();
    }],
    ['goals', async (page) => {
      await page.getByRole('button', { name: 'Eliminar objetivo Viaje' }).click();
      return () => page.getByRole('dialog').getByRole('button', { name: 'Eliminar', exact: true }).click();
    }],
    ['goals', async (page) => {
      await page.getByRole('button', { name: /^Reservar/ }).first().click();
      const amount = page.getByPlaceholder('Cantidad personalizada');
      await amount.fill('35');
      return async () => {
        await page.getByRole('button', { name: 'Reservar', exact: true }).click();
        await page.getByText(OFFLINE).waitFor();
        assert.equal(await amount.inputValue(), '35');
      };
    }],
    ['recurring', async (page) => {
      await page.getByRole('button', { name: 'Ver detalles de Gimnasio' }).click();
      return () => page.getByRole('button', { name: 'Pausar' }).click();
    }],
    ['investments', async (page) => {
      await WINDOWS.find(({ path }) => path === 'investments').open(page);
      await page.getByRole('button', { name: 'Desconectar Interactive Brokers' }).click();
      return () => page.getByRole('button', { name: 'Desconectar', exact: true }).click();
    }],
    ['settings', async (page) => {
      await page.getByRole('button', { name: 'Desvincular', exact: true }).click();
      const sheet = page.getByRole('dialog');
      return () => sheet.getByRole('button', { name: 'Desvincular', exact: true }).click();
    }],
    ['settings', async (page) => {
      await page.getByRole('button', { name: 'Añadir banco' }).click();
      return () => page.getByRole('button', { name: /Banco Norte/ }).click();
    }],
    ['settings', async (page) => () => page.getByRole('button', { name: 'Renovar', exact: true }).click()],
    ['settings', async (page) => () => page.getByRole('button', { name: 'Guardar cambios' }).click()],
  ];
  if (size === 'phone') buttons.push(['transactions', async (page) => {
    await page.locator('[data-movement="lumen"]').click();
    return () => page.getByRole('button', { name: 'Confirmar Ocio y deporte' }).click();
  }]);
  const pressed = await Promise.allSettled(buttons.map(async ([path, prepare]) => {
    const { page, server, close } = await open(browser, url, size);
    await page.goto(`${url}/${path}`);
    const press = await prepare(page);
    const { length } = server.held;
    await page.context().setOffline(true);
    await press();
    await page.getByText(OFFLINE).first().waitFor();
    for (let times = 0; times < 2; times += 1) await page.keyboard.press('Escape');
    await page.context().setOffline(false);
    await page.waitForTimeout(A_MOMENT);
    assert.equal(server.held.length, length, 'it is sent later');
    // A disconnection that never left has not deleted anything from the screen.
    if (path === 'settings') await page.getByRole('button', { name: 'Desvincular', exact: true }).waitFor();
    await close();
  }));
  const names = [...WINDOWS.map(({ name }) => name), ...buttons.map(([path], index) => `${path} ${index}`)];
  const failed = [...results, ...pressed].flatMap(({ reason }, index) => (reason ? `${names[index]}: ${reason.message}` : []));
  assert.equal(failed.length, 0, failed.join('\n'));
}

/** The forms that the panel of a recurring charge shows and hides, and lose what they had. */
async function forms(browser, url, size) {
  const { page, server, question, close } = await open(browser, url, size, (path, usual) =>
    path === '/recurring-charges/' && usual
      ? { json: { ...usual.json, items: [...usual.json.items, { ...usual.json.items[0], id: 'pool', display_name: 'Piscina' }] } }
      : usual);
  await page.goto(`${url}/recurring`);
  await page.getByRole('button', { name: 'Ver detalles de Gimnasio' }).click();
  const sheet = page.getByRole('dialog', { name: 'Gimnasio' });
  for (const { opener, field, write, value } of [
    { opener: 'Es un plazo', field: sheet.getByLabel('Total de cuotas'), write: (it) => it.fill('13'), value: '13' },
    { opener: 'Fusionar', field: sheet.getByLabel('Serie destino'), write: (it) => it.selectOption('pool'), value: 'pool' },
  ]) {
    const toggle = sheet.getByRole('button', { name: opener, exact: true });
    const ways = { Cancelar: sheet.getByRole('button', { name: 'Cancelar', exact: true }), 'its own button': toggle };
    for (const [way, button] of Object.entries(ways)) {
      const what = `${opener}, with ${way}`;
      await toggle.click();
      const before = await field.inputValue();
      await button.click();
      await field.waitFor({ state: 'detached' });
      await toggle.click();
      await write(field);
      await button.click();
      await question.waitFor().catch(() => assert.fail(`it does not ask: ${what}`));
      await question.getByRole('button', { name: 'Seguir editando' }).click();
      assert.equal(await field.inputValue(), value, what);
      await button.click();
      await question.getByRole('button', { name: 'Salir sin guardar' }).click();
      await field.waitFor({ state: 'detached' });
      assert.ok(await sheet.isVisible(), what);
      await toggle.click();
      assert.equal(await field.inputValue(), before, `it is not kept after leaving: ${what}`);
      await toggle.click();
      await field.waitFor({ state: 'detached' });
    }
  }
  // Each one asks for itself: what is written in another does not matter.
  await sheet.getByRole('button', { name: 'Es un plazo' }).click();
  await sheet.getByLabel('Total de cuotas').fill('13');
  await sheet.getByRole('button', { name: 'Editar' }).click();
  await sheet.getByRole('button', { name: 'Cancelar', exact: true }).first().click();
  await sheet.getByLabel('Nombre').waitFor({ state: 'detached' });
  assert.equal(await question.count(), 0);
  await sheet.getByRole('button', { name: 'Guardar plazo' }).click();
  await page.waitForTimeout(A_MOMENT);
  assert.deepEqual(await unlocked(sheet), []);
  await server.end(FAILS);
  await sheet.getByRole('alert').waitFor();
  assert.equal(await sheet.getByLabel('Total de cuotas').inputValue(), '13');
  await close();
}

/** Two corrections at once may arrive in any order, and the last one is what is learned. */
async function oneAtATime(browser, url, size) {
  const { page, server, close } = await open(browser, url, size);
  const saved = { json: { id: 'lumen', transaction_id: 'lumen', also_updated: 0 } };
  const confirm = page.getByRole('button', { name: /^Confirmar Ocio y deporte/ });
  const dialog = page.getByRole('dialog', { name: 'Editar categoría' });
  const save = dialog.getByRole('button', { name: /^Guard/ });
  await page.goto(`${url}/transactions`);

  if (size === 'computer') {
    // From the list of shops and from the table.
    const choose = page.getByRole('row', { name: /Tienda Lumen/ }).getByRole('button', { name: /Sugerida/ });
    for (const answer of [FAILS, saved]) {
      await confirm.click();
      await choose.click();
      await dialog.getByText('Transporte', { exact: true }).click();
      assert.ok(await save.isDisabled(), 'it waits for the other one');
      await server.end(answer);
      await page.waitForFunction(() => !document.querySelector('dialog[open] .sheet-actions button:disabled'));
      await save.click();
      await server.end(FAILS);
      await dialog.getByRole('alert').waitFor();
      await page.keyboard.press('Escape');
      await page.getByRole('button', { name: 'Salir sin guardar' }).click();
      await dialog.waitFor({ state: 'detached' });
    }
    await close();
    return;
  }

  const row = page.locator('[data-movement="lumen"]');
  const sheet = page.getByRole('dialog', { name: 'Movimiento', exact: true });
  const choose = sheet.getByRole('button', { name: 'Elegir categoría' });
  const others = ['Marcar como recurrente', 'Es un traspaso'].map((name) => sheet.getByRole('button', { name }));
  /** Also after trying to leave it. */
  const isBlocked = async (what) => {
    for (const again of [false, true]) {
      if (again) {
        // It cannot be left while it saves, not even going back.
        await goBack(page);
        await page.getByRole('alertdialog').getByRole('button', { name: 'Entendido' }).click();
        assert.ok(await sheet.isVisible(), what);
      }
      await sheet.waitFor();
      await page.waitForTimeout(A_MOMENT);
      for (const button of [sheet.getByRole('button', { name: /^(Confirmar|Guardando)/ }), choose, ...others]) {
        assert.ok(await button.isDisabled(), `${what}${again ? ', after going back' : ''}: ${await button.innerText()}`);
      }
      assert.equal(server.held.length, 1, what);
    }
  };
  await row.click();
  for (const answer of [FAILS, saved]) {
    await confirm.click();
    await isBlocked('confirming');
    await server.end(answer);
    await choose.click({ timeout: 3000 });
    // It opens with the suggestion.
    await dialog.getByRole('button', { name: /Cambiar$/ }).click();
    await dialog.getByText('Transporte', { exact: true }).click();
    await save.click();
    await page.waitForTimeout(A_MOMENT);
    await isBlocked('choosing');
    await server.end(answer);
    if (answer === FAILS) {
      await dialog.getByRole('alert').waitFor();
      await goBack(page);
      await page.getByRole('button', { name: 'Salir sin guardar' }).click();
    }
    await dialog.waitFor({ state: 'detached' });
    await confirm.click({ trial: true, timeout: 3000 });
  }
  await close();
}

/** The step that going back uses up is no longer there. */
const settled = (page) => page.waitForFunction(() => !window.history.state?.walloGuard);
/** The window has seen that there is something to lose. */
const guarded = (page) => page.waitForFunction(() => window.history.state?.walloGuard);

/** What the step of the history has, which must be nothing of what is written. */
const step = (page) => page.evaluate(() => JSON.stringify([window.location.href, window.history.state]));

/** Going back is another way to close a window, and only that. */
async function goingBack(browser, url, size) {
  const results = await Promise.allSettled(WINDOWS.map((one) => backFrom(browser, url, size, one)));
  const failed = results.flatMap(({ reason }, index) => (reason ? `${WINDOWS[index].name}: ${reason.message}` : []));
  assert.equal(failed.length, 0, failed.join('\n'));
}

async function backFrom(browser, url, size, one) {
  const { page, server, question, close } = await open(browser, url, size);
  const sheet = page.getByRole('dialog', { name: one.name, exact: true });
  const field = one.field(sheet);
  const before = one.path === 'dashboard' ? 'goals' : 'dashboard';
  await page.goto(`${url}/${before}`);
  await page.getByRole('main').first().waitFor();
  const isInMore = size === 'phone' && ['budgets', 'goals', 'recurring', 'settings'].includes(one.path);
  if (isInMore) await page.getByRole('button', { name: 'Más', exact: true }).click();
  const menu = isInMore ? page.getByRole('dialog') : page;
  await menu.locator(`a[href="/${one.path}"]`).filter({ visible: true }).first().click();
  await page.waitForURL(`**/${one.path}`);
  const show = async () => {
    await one.open(page);
    await one.before?.(sheet);
    await field.fill(one.value);
  };

  await show();
  const draft = await step(page);
  assert.ok(!draft.includes(one.value), `what is written is in the history: ${draft}`);
  const { length } = await page.evaluate(() => ({ length: window.history.length }));
  // Also several times at once.
  for (const times of [1, 3]) {
    await goBackTimes(page, times);
    await question.waitFor().catch(() => assert.fail(`going back ${times} times does not ask`));
    await page.waitForTimeout(A_MOMENT);
    assert.equal(await question.count(), 1);
    await question.getByRole('button', { name: 'Seguir editando' }).click();
    assert.equal(await field.inputValue(), one.value);
  }
  assert.equal(await page.evaluate(() => window.history.length), length, 'it does not grow');
  await goBack(page);
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await sheet.waitFor({ state: 'detached' });
  await page.waitForTimeout(A_MOMENT);
  assert.equal(new URL(page.url()).pathname, `/${one.path}`, 'only the window is closed');

  // While it saves: it is told how it ends, and then the window goes on as always.
  await show();
  await sheet.getByRole('button', { name: one.save, exact: true }).click();
  await goBack(page);
  await question.getByText(one.says).waitFor();
  await server.end(FAILS);
  await sheet.getByText('No ha ido bien').first().waitFor().catch(() => assert.fail('the error is lost'));
  await goBack(page);
  await question.getByRole('button', { name: 'Salir sin guardar' }).click();
  await sheet.waitFor({ state: 'detached' });

  // And the step before is still the page before, whatever there has been.
  await settled(page);
  await goBack(page);
  await page.waitForURL(`**/${before}`, { timeout: 4000 }).catch(() => assert.fail('going back once does not leave the page'));
  await page.goForward();
  await page.waitForURL(`**/${one.path}`);

  // A reload with something written leaves nothing behind either.
  await show();
  await page.reload();
  await one.open(page);
  await field.waitFor({ state: 'attached' });
  await page.keyboard.press('Escape');
  await settled(page);
  await goBack(page);
  await page.waitForURL(`**/${before}`, { timeout: 4000 }).catch(() => assert.fail('after a reload, going back once does not leave the page'));
  await close();
}

/** In a movement, which has its own step: each window over another is left by itself. */
async function backFromMovement(browser, url) {
  const { page, server, question, close } = await open(browser, url, 'phone');
  await page.goto(`${url}/goals`);
  await page.locator('a[href="/transactions"]').filter({ visible: true }).first().click();
  await page.waitForURL('**/transactions');
  const sheet = page.getByRole('dialog', { name: 'Movimiento', exact: true });
  const recurring = page.getByRole('dialog', { name: 'Nuevo pago o cobro recurrente' });
  await page.locator('[data-movement="olivo"]').click();
  for (const answer of ['Seguir editando', 'Salir sin guardar']) {
    if (answer === 'Seguir editando') {
      await sheet.getByRole('button', { name: 'Marcar como recurrente' }).click();
      await recurring.getByLabel('Nombre').fill('Borrador');
    }
    await goBack(page);
    await question.getByRole('button', { name: answer }).click();
    if (answer === 'Seguir editando') assert.equal(await recurring.getByLabel('Nombre').inputValue(), 'Borrador');
  }
  await recurring.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible(), 'the movement is still open');
  await settled(page);
  await goBack(page);
  await sheet.waitFor({ state: 'detached' });
  assert.equal(new URL(page.url()).pathname, '/transactions');

  // What fails while the user goes back is told.
  await page.locator('[data-movement="lumen"]').click();
  await sheet.getByRole('button', { name: 'Confirmar Ocio y deporte' }).click();
  await goBackTimes(page, 3);
  await question.getByText('Guardando la categoría…').waitFor();
  await server.end(FAILS);
  await page.getByText('No ha ido bien').first().waitFor();
  await question.waitFor({ state: 'detached' });
  assert.ok(await sheet.isVisible());

  // And what ends well closes nothing: the movement is still there, and a step is a step.
  await settled(page);
  await sheet.getByRole('button', { name: 'Confirmar Ocio y deporte' }).click();
  await guarded(page);
  await goBack(page);
  await question.waitFor();
  await server.end({ json: { id: 'lumen', transaction_id: 'lumen', also_updated: 0 } });
  await question.waitFor({ state: 'detached' });
  await settled(page);
  await goBack(page);
  await sheet.waitFor({ state: 'detached' });

  // The network may be cut meanwhile, and a link of the sheet waits too: then it leaves as always.
  await page.locator('[data-movement="music"]').click();
  const unlink = sheet.getByRole('button', { name: 'Desvincular de esta serie' });
  const link = sheet.locator('a[href="/recurring?id=r1"]');
  for (const leave of [() => goBack(page), () => link.click()]) {
    await settled(page);
    await unlink.click();
    await guarded(page);
    await leave();
    await question.getByText('Desvinculando el movimiento…').waitFor();
    await server.end({ isCut: true });
    await question.waitFor({ state: 'detached' });
    await sheet.getByRole('alert').first().waitFor();
    assert.equal(new URL(page.url()).pathname, '/transactions');
  }
  await settled(page);
  await link.click();
  await page.waitForURL('**/recurring?id=r1');
  await settled(page);
  await goBack(page);
  await page.waitForURL('**/transactions');
  if (await sheet.count()) {
    await goBack(page);
    await sheet.waitFor({ state: 'detached' });
  }

  // The filters that are applied take the place of their sheet.
  await page.getByRole('button', { name: /^Filtros/ }).click();
  const filters = page.getByRole('dialog', { name: 'Filtros' });
  await filters.getByLabel('Categoría').selectOption('bars');
  await goBack(page);
  await question.getByRole('button', { name: 'Seguir editando' }).click();
  await filters.getByRole('button', { name: 'Ver movimientos' }).click();
  await filters.waitFor({ state: 'detached' });
  await page.waitForURL(/category_id=bars/);
  // Nothing is left behind going forward: neither the sheet nor the address of before.
  await page.waitForTimeout(A_MOMENT);
  await page.evaluate(() => window.history.forward());
  await page.waitForTimeout(A_MOMENT);
  assert.match(page.url(), /category_id=bars/);
  assert.equal(await filters.count(), 0);
  await goBack(page);
  await page.waitForURL((at) => at.pathname === '/transactions' && !at.search);
  await page.waitForTimeout(A_MOMENT);
  assert.equal(await filters.count(), 0);
  await goBack(page);
  await page.waitForURL('**/goals');
  await close();
}

/** Going back just as something ends or begins: the screen and the history always say the same. */
async function backInTheInstant(browser, url) {
  const { page, server, close } = await open(browser, url, 'phone');
  await page.goto(`${url}/goals`);
  await page.locator('a[href="/transactions"]').filter({ visible: true }).first().click();
  await page.waitForURL('**/transactions');
  const sheet = page.getByRole('dialog', { name: 'Movimiento', exact: true });
  const confirm = sheet.getByRole('button', { name: 'Confirmar Ocio y deporte' });
  for (const delay of [0, 1, 3, 6, 10, 20, 40]) {
    for (const from of ['the end', 'the beginning']) {
      const what = `${delay} ms after ${from}`;
      if (!(await sheet.count())) await page.locator('[data-movement="lumen"]').click();
      await confirm.click({ trial: true });
      await settled(page);
      if (from === 'the end') {
        await confirm.click();
        await guarded(page);
        // As soon as it can be pressed again, it has ended.
        const wentBack = sheet.evaluate((dialog, ms) => new Promise((resolve) => {
          const observer = new MutationObserver(() => {
            if (!dialog.innerText.includes('Confirmar Ocio y deporte')) return;
            observer.disconnect();
            setTimeout(() => resolve(window.history.back()), ms);
          });
          observer.observe(dialog, { subtree: true, attributes: true, childList: true, characterData: true });
        }), delay);
        await page.waitForTimeout(A_MOMENT);
        await server.end(FAILS);
        await wentBack;
      } else {
        await confirm.evaluate((button, ms) => {
          button.click();
          setTimeout(() => window.history.back(), ms);
        }, delay);
        await page.waitForTimeout(A_MOMENT);
        await server.end(FAILS);
      }
      await settled(page);
      await page.waitForTimeout(A_MOMENT);
      const isOpen = (await sheet.count()) > 0;
      assert.equal(new URL(page.url()).pathname, '/transactions', what);
      assert.equal(await page.evaluate(() => Boolean(window.history.state.walloSheet)), isOpen, what);
    }
  }
  await close();
}

/** What is saved without a window does not keep the user, but its end is told wherever they are. */
async function lostResult(browser, url, size) {
  for (const answer of [FAILS, { json: {} }, 'offline']) {
    const { page, server, close } = await open(browser, url, size);
    await page.goto(`${url}/goals`);
    await page.getByRole('button', { name: /^Reservar/ }).first().click();
    await page.getByPlaceholder('Cantidad personalizada').fill('35');
    await page.getByRole('button', { name: 'Reservar', exact: true }).click();
    await page.waitForTimeout(A_MOMENT);
    await page.locator('a[href="/transactions"]').filter({ visible: true }).first().click();
    await page.waitForURL('**/transactions');
    if (answer === 'offline') {
      await page.context().setOffline(true);
      server.held.shift().resolve({ isCut: true });
    } else await server.end(answer);
    const said = answer === FAILS ? 'No ha ido bien' : answer === 'offline' ? 'No se pudo guardar el último cambio.' : 'Cambio guardado';
    await page.getByText(said).first().waitFor().catch(() => assert.fail(`it does not say: ${said}`));
    await page.context().setOffline(false);
    await close();
  }
}

const TESTS = {
  goingBack, backFromMovement, backInTheInstant, lostResult,
  eachWindow, connection, addBank, leaveBeforeBank, disconnectBank, movement, forms, oneAtATime, offline,
};
const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  await Promise.all(engines.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      for (const [what, test] of Object.entries(TESTS)) {
        if (only && !only.includes(what)) continue;
        for (const size of ['movement', 'backFromMovement', 'backInTheInstant'].includes(what) ? ['phone'] : Object.keys(SIZES)) {
          const reason = await test(browser, app.url, size).then(() => null, (error) => error);
          console.log(name, what, size, reason ?? 'ok');
          if (reason) process.exitCode = 1;
        }
      }
    } finally {
      await browser.close();
    }
  }));
} finally {
  app.stop();
}
