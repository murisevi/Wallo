/**
 * Mobile sheets with an iPhone keyboard (capture 1) and a floating bottom browser bar after
 * scrolling (capture 2), plus background scroll lock across all sheets with fields or buttons.
 * After npm run build, with Playwright and its browsers installed:
 *   node tests/mobile/sheets.mjs [webkit|chromium ...]
 * With SHOTS=folder it saves screenshots at 390x844 and 375x667, and ONLY=case runs one case.
 */
import assert from 'node:assert/strict';
import { newPage, playwright, startApp } from '../app.mjs';
import { CATEGORIES } from './bank.mjs';
import { slowServer } from './windows.mjs';

const engines = process.argv.length > 2 ? process.argv.slice(2) : ['webkit', 'chromium'];

const SIX_BUDGETS = [
  ['food', 'Supermercado y alimentación', '420.00', '180.00'],
  ['leisure', 'Ocio y deporte', '20.00', '17.60'],
  ['bars', 'Bares y restaurantes', '220.00', '21.72'],
  ['clothes', 'Ropa y calzado', '60.00', '0.00'],
  ['bills', 'Suministros', '130.00', '0.00'],
  ['transport', 'Transporte', '40.00', '79.76'],
].map(([id, display_name, amount_limit, amount_spent]) => {
  const cat = CATEGORIES.find((one) => one.id === id) ?? CATEGORIES[0];
  return {
    id: `b-${id}`,
    category_id: id,
    category_name: id,
    category_display_name: display_name,
    category_icon: cat.icon,
    category_color: cat.color,
    amount_limit,
    amount_spent,
    percentage: Math.round((Number(amount_spent) / Number(amount_limit)) * 100),
    month: 1,
    year: 2027,
  };
});

/** Create a mobile page with mock visualViewport, safe-area insets, and synthetic API data. */
async function openMobile(browser, url, { width, height, safe = [0, 0, 34, 0], standalone = false }) {
  const app = await newPage(browser, url, {
    viewport: { width, height },
    hasTouch: true,
    isMobile: true,
    reducedMotion: 'reduce',
  });
  const { page } = app;
  page.setDefaultTimeout(12_000);
  const server = slowServer();
  app.answer = (path, request) => {
    if (path === '/budgets/categories' && request.method() === 'GET') {
      return {
        json: [
          ...CATEGORIES,
          { ...CATEGORIES[0], id: 'health', name: 'health', display_name: 'Salud', icon: 'heart', quick_order: 1 },
        ],
      };
    }
    if (path === '/budgets/' && request.method() === 'GET') {
      return {
        json: {
          month: 1,
          year: 2027,
          total_limit: '890.00',
          total_spent: '299.08',
          total_available: '590.92',
          percentage: 34,
          status: 'DENTRO DEL LÍMITE',
          comparison_message: '',
          budgets: SIX_BUDGETS,
          unconverted_currencies: [],
          pending_count: 0,
        },
      };
    }
    return server.answer(path, request);
  };

  await page.addInitScript(
    ([insets, isStandalone]) => {
      Object.defineProperty(navigator, 'standalone', { value: isStandalone, configurable: true });
      const style = document.createElement('style');
      style.textContent = `:root { ${['top', 'right', 'bottom', 'left']
        .map((side, i) => `--safe-${side}: ${insets[i]}px !important;`)
        .join(' ')} }`;
      new MutationObserver((_, observer) => {
        if (!document.documentElement) return;
        observer.disconnect();
        document.documentElement.append(style);
      }).observe(document, { childList: true });

      const fake = Object.assign(new EventTarget(), {
        width: innerWidth,
        height: innerHeight,
        offsetTop: 0,
        offsetLeft: 0,
        scale: 1,
      });
      Object.defineProperty(window, 'visualViewport', { value: fake, configurable: true });
      window.setViewport = (nextHeight, nextOffsetTop = 0) => {
        fake.height = nextHeight;
        fake.offsetTop = nextOffsetTop;
        fake.dispatchEvent(new Event('resize'));
        fake.dispatchEvent(new Event('scroll'));
      };
    },
    [safe, standalone],
  );

  return {
    page,
    setViewport: async (vvHeight, offsetTop = 0) => {
      await page.evaluate(([h, t]) => window.setViewport(h, t), [vvHeight, offsetTop]);
      await page.waitForTimeout(80);
    },
    shoot: async (name) => {
      if (!process.env.SHOTS) return;
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: `${process.env.SHOTS}/${browser.browserType().name()}-${name}.png` });
    },
    close: () => page.context().close(),
  };
}

/**
 * Inspect layout coordinates of head, close button, actions, focused field, and scroll containers
 * relative to the visible viewport rectangle [vv.offsetTop, vv.offsetTop + vv.height].
 */
function inspectSheet(sheet) {
  return sheet.evaluate((dialog) => {
    const vv = window.visualViewport;
    const visTop = vv.offsetTop;
    const visBottom = vv.offsetTop + vv.height;
    const box = (el) => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return {
        top: Math.round(r.top),
        bottom: Math.round(r.bottom),
        left: Math.round(r.left),
        right: Math.round(r.right),
        width: Math.round(r.width),
        height: Math.round(r.height),
      };
    };
    const isHit = (el) => {
      if (!el) return false;
      const r = el.getBoundingClientRect();
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      if (cy < 0 || cy > window.innerHeight) return false;
      const hit = document.elementFromPoint(cx, cy);
      return Boolean(hit && (hit === el || el.contains(hit)));
    };
    const head = dialog.querySelector('.sheet-head');
    const title = head?.querySelector('h1, h2, h3') ?? head;
    const closeBtn = head?.querySelector('button[aria-label^="Cerrar"]');
    const actions = dialog.querySelector('.sheet-actions');
    const actionButtons = actions ? [...actions.querySelectorAll('button')] : [];
    const active = document.activeElement instanceof HTMLElement && dialog.contains(document.activeElement)
      ? document.activeElement
      : null;
    const scrollers = [dialog, ...dialog.querySelectorAll('*')].filter((el) => {
      const oy = getComputedStyle(el).overflowY;
      return /auto|scroll/.test(oy) && el.scrollHeight > el.clientHeight + 1;
    });
    return {
      visTop: Math.round(visTop),
      visBottom: Math.round(visBottom),
      dialog: box(dialog),
      head: box(head),
      titleVisible: Boolean(title && box(title).top >= visTop - 1 && box(title).bottom <= visBottom + 1),
      closeBtn: box(closeBtn),
      closeHit: closeBtn ? isHit(closeBtn) : true,
      actions: box(actions),
      actionButtons: actionButtons.map((b) => ({
        text: b.textContent?.trim(),
        box: box(b),
        hit: isHit(b),
      })),
      active: active
        ? {
            label: active.getAttribute('aria-label') || active.id || active.tagName,
            box: box(active),
            hit: isHit(active),
          }
        : null,
      scrollerCount: scrollers.length,
      scrollerClasses: scrollers.map((s) => s.className.toString().slice(0, 60)),
      scrollY: Math.round(window.scrollY),
    };
  });
}

function assertHeaderAndActionsInSight(info, label, { expectActions = true, expectClose = true } = {}) {
  assert.ok(info.head, `${label}: missing .sheet-head`);
  assert.ok(
    info.head.top >= info.visTop - 1 && info.head.bottom <= info.visBottom + 1,
    `${label}: header out of visible viewport [${info.visTop}..${info.visBottom}], got [${info.head.top}..${info.head.bottom}]`,
  );
  assert.ok(info.titleVisible, `${label}: title not visible`);
  if (expectClose && info.closeBtn) {
    assert.ok(
      info.closeBtn.top >= info.visTop - 1 && info.closeBtn.bottom <= info.visBottom + 1,
      `${label}: close button out of sight`,
    );
    assert.ok(info.closeHit, `${label}: close button is covered`);
  }
  if (expectActions) {
    assert.ok(info.actions, `${label}: missing .sheet-actions`);
    assert.ok(
      info.actions.top >= info.head.bottom - 1 && info.actions.bottom <= info.visBottom + 1,
      `${label}: actions out of visible viewport [${info.visTop}..${info.visBottom}], got [${info.actions.top}..${info.actions.bottom}]`,
    );
    for (const btn of info.actionButtons) {
      assert.ok(btn.box.height >= 43, `${label}: button "${btn.text}" too short (${btn.box.height}px)`);
      assert.ok(
        btn.box.top >= info.visTop - 1 && btn.box.bottom <= info.visBottom + 1,
        `${label}: button "${btn.text}" [${btn.box.top}..${btn.box.bottom}] outside [${info.visTop}..${info.visBottom}]`,
      );
      assert.ok(btn.hit, `${label}: button "${btn.text}" is covered`);
    }
  }
}

/**
 * Capture 1 (1-con-teclado.jpg): keyboard + iOS accessory bar shrink visualViewport below 352px
 * and shift offsetTop while the page behind has been scrolled. Title, X, buttons, and focused
 * field must all remain fully visible, and only the list may scroll.
 */
async function capture1Keyboard(browser, url) {
  const cases = [
    { name: '390x844', width: 390, height: 844, vvHeight: 330, offsetTop: 140 },
    { name: '375x667', width: 375, height: 667, vvHeight: 290, offsetTop: 60 },
  ];
  for (const cfg of cases) {
    const { page, setViewport, shoot, close } = await openMobile(browser, url, cfg);
    await page.goto(`${url}/budgets`);
    await page.getByRole('main').getByText('Disponible').waitFor();
    // Scroll the page behind first, as in the real capture.
    await page.evaluate(() => window.scrollTo(0, 180));
    await page.getByRole('button', { name: 'Editar presupuestos' }).first().tap();
    const sheet = page.getByRole('dialog', { name: 'Editar Presupuestos', exact: true });
    await sheet.waitFor();
    const pageScrollBefore = await page.evaluate(() => Math.round(window.scrollY));
    assert.ok(pageScrollBefore > 0, `${cfg.name}: background page should be scrolled before opening`);
    await shoot(`editar-sin-teclado-${cfg.name}`);

    // Focus 4th budget row ("Ropa y calzado") and bring up iOS keyboard + accessory bar + pan.
    const ropaField = sheet.getByLabel('Límite de Ropa y calzado');
    await ropaField.focus();
    await setViewport(cfg.vvHeight, cfg.offsetTop);
    await shoot(`editar-con-teclado-${cfg.name}`);

    const info = await inspectSheet(sheet);
    assertHeaderAndActionsInSight(info, `capture1 ${cfg.name}`);
    assert.ok(info.active, `capture1 ${cfg.name}: field lost focus`);
    assert.ok(
      info.active.box.top >= info.head.bottom - 1 && info.active.box.bottom <= info.actions.top + 1,
      `capture1 ${cfg.name}: field [${info.active.box.top}..${info.active.box.bottom}] clipped by head (${info.head.bottom}) or actions (${info.actions.top})`,
    );
    assert.ok(info.active.hit, `capture1 ${cfg.name}: focused field is covered`);
    assert.equal(info.scrollY, pageScrollBefore, `capture1 ${cfg.name}: background page scrolled`);

    // Scroll list to the very bottom: header and actions must not move.
    await sheet.evaluate((dialog) => {
      const body = dialog.querySelector('.sheet-body') ?? dialog;
      body.scrollTo(0, body.scrollHeight);
    });
    const afterScroll = await inspectSheet(sheet);
    assertHeaderAndActionsInSight(afterScroll, `capture1 ${cfg.name} scrolled`);
    assert.equal(afterScroll.head.top, info.head.top, `capture1 ${cfg.name}: header moved on scroll`);
    assert.equal(afterScroll.actions.bottom, info.actions.bottom, `capture1 ${cfg.name}: actions moved on scroll`);
    assert.equal(afterScroll.scrollY, pageScrollBefore, `capture1 ${cfg.name}: background moved on list scroll`);

    await close();
  }
}

/**
 * Capture 2 (2-al-deslizar.jpg): without keyboard, in an in-app browser with a floating bottom
 * toolbar covering ~77px of the layout viewport, Cancelar and Guardar Cambios must stay above
 * the toolbar, and the background page must not scroll while the sheet is open.
 */
async function capture2FloatingBar(browser, url) {
  const cases = [
    { name: '390x844-bar', width: 390, height: 844, vvHeight: 767, offsetTop: 0 },
    { name: '390x844-bar-shifted', width: 390, height: 844, vvHeight: 743, offsetTop: 24 },
    { name: '375x667-bar', width: 375, height: 667, vvHeight: 590, offsetTop: 0 },
  ];
  for (const cfg of cases) {
    const { page, setViewport, shoot, close } = await openMobile(browser, url, cfg);
    await page.goto(`${url}/budgets`);
    await page.getByRole('main').getByText('Disponible').waitFor();
    await page.evaluate(() => window.scrollTo(0, 160));
    await page.getByRole('button', { name: 'Editar presupuestos' }).first().tap();
    const sheet = page.getByRole('dialog', { name: 'Editar Presupuestos', exact: true });
    await sheet.waitFor();
    const pageScrollBefore = await page.evaluate(() => Math.round(window.scrollY));
    assert.ok(pageScrollBefore > 0, `${cfg.name}: background page should be scrolled`);

    // Floating bottom bar appears after swiping.
    await setViewport(cfg.vvHeight, cfg.offsetTop);
    if (cfg.name === '390x844-bar') await shoot('editar-barra-flotante-390x844');

    const info = await inspectSheet(sheet);
    assertHeaderAndActionsInSight(info, `capture2 ${cfg.name}`);
    assert.ok(
      info.dialog.bottom <= info.visBottom + 1,
      `capture2 ${cfg.name}: dialog bottom (${info.dialog.bottom}) extends behind floating bar (${info.visBottom})`,
    );

    // Background page must cancel touch drag on the header/backdrop and resist scroll attempts.
    const touchCancelled = await sheet.evaluate((dialog) => {
      const head = dialog.querySelector('.sheet-head') ?? dialog;
      const fire = (type, y) => {
        const ev = Object.assign(new Event(type, { bubbles: true, cancelable: true }), {
          touches: [{ clientX: 40, clientY: y }],
        });
        head.dispatchEvent(ev);
        return ev.defaultPrevented;
      };
      fire('touchstart', 200);
      return fire('touchmove', 80);
    });
    assert.ok(touchCancelled, `capture2 ${cfg.name}: touchmove on sheet header was not cancelled`);
    await page.evaluate(() => window.scrollTo(0, 420));
    await page.waitForTimeout(40);
    const scrollAfterAttempt = await page.evaluate(() => Math.round(window.scrollY));
    assert.equal(scrollAfterAttempt, pageScrollBefore, `capture2 ${cfg.name}: background page scrolled while open`);

    // Scrolling the sheet body to bottom keeps title, X, Cancelar and Guardar visible.
    await sheet.evaluate((dialog) => {
      const body = dialog.querySelector('.sheet-body') ?? dialog;
      body.scrollTo(0, body.scrollHeight);
    });
    const afterScroll = await inspectSheet(sheet);
    assertHeaderAndActionsInSight(afterScroll, `capture2 ${cfg.name} scrolled`);
    assert.equal(afterScroll.scrollY, pageScrollBefore, `capture2 ${cfg.name}: background scrolled after body scroll`);

    await close();
  }
}

/**
 * Every mobile window with fields or bottom buttons stays intact under both the floating
 * bottom bar (no keyboard) and the iPhone keyboard + offsetTop simulation.
 */
async function allWindows(browser, url) {
  const WINDOWS_TO_CHECK = [
    {
      label: 'Nuevo Presupuesto (lista)',
      path: 'budgets',
      dialog: 'Nuevo Presupuesto',
      open: (p) => p.getByRole('button', { name: 'Nuevo presupuesto' }).filter({ visible: true }).first().tap(),
      field: (d) => d.getByRole('searchbox'),
      expectActions: true,
    },
    {
      label: 'Nuevo Presupuesto (importe)',
      path: 'budgets',
      dialog: 'Nuevo Presupuesto',
      open: async (p) => {
        await p.getByRole('button', { name: 'Nuevo presupuesto' }).filter({ visible: true }).first().tap();
        const d = p.getByRole('dialog', { name: 'Nuevo Presupuesto', exact: true });
        await d.getByRole('button').filter({ hasText: /Otros|Hogar|Salud/i }).first().tap();
      },
      field: (d) => d.getByLabel(/Límite mensual/),
      expectActions: true,
    },
    {
      label: 'Editar categoría',
      path: 'transactions',
      dialog: 'Editar categoría',
      open: async (p) => {
        await p.locator('[data-movement]').first().tap();
        await p.getByRole('button', { name: /Cambiar categoría|Elegir categoría/ }).tap();
      },
      field: (d) => d.getByRole('searchbox'),
      expectActions: true,
    },
    {
      label: 'Ficha de movimiento',
      path: 'transactions',
      dialog: 'Movimiento',
      open: (p) => p.locator('[data-movement]').first().tap(),
      field: null,
      expectActions: false,
    },
    {
      label: 'Configurar objetivo',
      path: 'goals',
      dialog: 'Configurar objetivo',
      open: async (p) => {
        await p.getByRole('button', { name: 'Nuevo objetivo' }).filter({ visible: true }).first().tap();
        await p.getByRole('button', { name: 'Otro...' }).tap();
      },
      field: (d) => d.getByLabel(/Aportación mensual/),
      expectActions: true,
    },
    {
      label: 'Editar objetivo',
      path: 'goals',
      dialog: 'Editar objetivo',
      open: (p) => p.getByRole('button', { name: 'Editar objetivo Viaje' }).tap(),
      field: (d) => d.getByLabel(/Aportación mensual/),
      expectActions: true,
    },
    {
      label: 'Nuevo recurrente',
      path: 'recurring',
      dialog: 'Nuevo pago o cobro recurrente',
      open: (p) => p.getByRole('button', { name: 'Añadir recurrente' }).filter({ visible: true }).first().tap(),
      field: (d) => d.getByLabel(/Notas/),
      expectActions: true,
    },
    {
      label: 'Detalle recurrente',
      path: 'recurring',
      dialog: 'Gimnasio',
      open: async (p) => {
        await p.getByRole('button', { name: 'Ver detalles de Gimnasio' }).tap();
        await p.getByRole('dialog', { name: 'Gimnasio' }).getByRole('button', { name: 'Editar' }).tap();
      },
      field: (d) => d.getByLabel('Notas'),
      expectActions: false,
    },
    {
      label: 'Añadir banco',
      path: 'settings',
      dialog: 'Añadir banco',
      open: (p) => p.getByRole('button', { name: 'Añadir banco' }).tap(),
      field: (d) => d.getByPlaceholder('Buscar banco…'),
      expectActions: false,
    },
    {
      label: 'Filtros',
      path: 'transactions',
      dialog: 'Filtros',
      open: (p) => p.getByRole('button', { name: 'Filtros' }).tap(),
      field: null,
      expectActions: true,
    },
  ];

  for (const one of WINDOWS_TO_CHECK) {
    const { page, setViewport, close } = await openMobile(browser, url, { width: 390, height: 844 });
    await page.goto(`${url}/${one.path}`);
    await one.open(page);
    const sheet = page.getByRole('dialog', { name: one.dialog, exact: true });
    await sheet.waitFor();

    // 1) Floating bottom bar (no keyboard)
    await setViewport(767, 0);
    const barInfo = await inspectSheet(sheet);
    assertHeaderAndActionsInSight(barInfo, `${one.label} (bar)`, { expectActions: one.expectActions });

    // 2) Keyboard + offsetTop (if it has an input field)
    if (one.field) {
      const target = one.field(sheet);
      await target.waitFor();
      await target.focus();
      await setViewport(330, 120);
      const kbInfo = await inspectSheet(sheet);
      assertHeaderAndActionsInSight(kbInfo, `${one.label} (keyboard)`, { expectActions: one.expectActions });
      assert.ok(kbInfo.active, `${one.label} (keyboard): lost focus`);
      const lowerBound = kbInfo.actions ? kbInfo.actions.top : kbInfo.visBottom;
      assert.ok(
        kbInfo.active.box.top >= kbInfo.head.bottom - 1 && kbInfo.active.box.bottom <= lowerBound + 1,
        `${one.label} (keyboard): field [${kbInfo.active.box.top}..${kbInfo.active.box.bottom}] outside [${kbInfo.head.bottom}..${lowerBound}]`,
      );
      assert.ok(kbInfo.active.hit, `${one.label} (keyboard): field covered`);
    }

    await close();
  }
}

const TESTS = { capture1Keyboard, capture2FloatingBar, allWindows };
const only = process.env.ONLY?.split(',');
const app = await startApp();
try {
  for (const name of engines) {
    const browser = await playwright[name].launch();
    try {
      for (const [title, test] of Object.entries(TESTS)) {
        if (only && !only.includes(title)) continue;
        try {
          await test(browser, app.url);
          console.log(name, title, 'ok');
        } catch (error) {
          console.log(name, title, 'FAIL:', error.message);
          process.exitCode = 1;
        }
      }
    } finally {
      await browser.close();
    }
  }
} finally {
  app.stop();
}
