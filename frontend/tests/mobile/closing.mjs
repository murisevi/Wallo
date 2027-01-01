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
    await field.waitFor();
  };
  await page.goto(`${url}/${one.path}`);
  await show();
  const ways = waysOut(page, sheet);
  if ((await sheet.getByRole('button', { name: 'Cancelar', exact: true }).count()) === 0) delete ways.Cancelar;
  if ((await sheet.getByRole('button', { name: /^Cerrar/ }).count()) === 0) delete ways['the cross'];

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
  for (const [way, leave] of Object.entries(ways)) {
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
  for (const leave of ['staying', 'leaving the page']) {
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
    if (leave === 'leaving the page') {
      await page.goBack();
      await sheet.waitFor({ state: 'detached' });
    }
    await server.end({ json: { ...CONNECTION, query_id: one.value } });
    if (leave === 'staying') await sheet.waitFor({ state: 'detached' });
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
      return () => page.getByRole('button', { name: /^Eliminar presupuesto/ }).first().click();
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
  /** Also after closing it and opening it again. */
  const isBlocked = async (what) => {
    for (const again of [false, true]) {
      if (again) {
        await page.goBack();
        await sheet.waitFor({ state: 'detached' });
        await row.click();
      }
      await sheet.waitFor();
      await page.waitForTimeout(A_MOMENT);
      for (const button of [sheet.getByRole('button', { name: /^(Confirmar|Guardando)/ }), choose, ...others]) {
        assert.ok(await button.isDisabled(), `${what}${again ? ', opened again' : ''}: ${await button.innerText()}`);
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
    await dialog.getByText('Transporte', { exact: true }).click();
    await save.click();
    await page.waitForTimeout(A_MOMENT);
    await isBlocked('choosing');
    await server.end(answer);
    await confirm.click({ trial: true, timeout: 3000 });
  }
  await close();
}

const TESTS = { eachWindow, connection, addBank, leaveBeforeBank, disconnectBank, movement, forms, oneAtATime, offline };
const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  await Promise.all(engines.map(async (name) => {
    const browser = await playwright[name].launch();
    try {
      for (const [what, test] of Object.entries(TESTS)) {
        if (only && !only.includes(what)) continue;
        for (const size of what === 'movement' ? ['phone'] : Object.keys(SIZES)) {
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
