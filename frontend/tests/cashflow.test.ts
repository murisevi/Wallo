import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { Window } from 'happy-dom';
import { buildCashflowGraph, CENTER_ID, type CashflowGraph } from '@/lib/cashflow';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import type { CashflowCategory, CashflowResponse } from '@/types/reports';
import { waitFor } from './browser';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function cat(id: string | null, label: string, amount: string, color = '#3B82F6'): CashflowCategory {
  return { category_id: id, label, amount, color };
}

function cents(amount: number): number {
  return Math.round(amount * 100);
}

function assertBalancedAtRealScale(graph: CashflowGraph): number {
  const leftNodes = graph.nodes.filter((n) => n.column === 'left');
  const centerNodes = graph.nodes.filter((n) => n.column === 'center');
  const rightNodes = graph.nodes.filter((n) => n.column === 'right');

  assert.equal(centerNodes.length, 1);
  assert.ok(leftNodes.length > 0);
  assert.ok(rightNodes.length > 0);

  const center = centerNodes[0];
  assert.equal(center.id, CENTER_ID);

  const byId = new Map(graph.nodes.map((n) => [n.id, n]));
  const leftLinks = graph.links.filter((l) => l.target === CENTER_ID);
  const rightLinks = graph.links.filter((l) => l.source === CENTER_ID);
  assert.equal(leftLinks.length, leftNodes.length);
  assert.equal(rightLinks.length, rightNodes.length);

  // Real scale: every link carries the exact amount of its outer node (no stretching).
  for (const link of leftLinks) {
    assert.ok(link.value > 0);
    assert.equal(cents(link.value), cents(byId.get(link.source)!.amount));
  }
  for (const link of rightLinks) {
    assert.ok(link.value > 0);
    assert.equal(cents(link.value), cents(byId.get(link.target)!.amount));
  }

  const leftSum = leftLinks.reduce((acc, l) => acc + cents(l.value), 0);
  const rightSum = rightLinks.reduce((acc, l) => acc + cents(l.value), 0);
  assert.equal(leftSum, cents(center.amount));
  assert.equal(rightSum, cents(center.amount));
  return leftSum;
}

describe('buildCashflowGraph', () => {
  it('draws surplus with Invertido and Queda en cuentas at real scale (E1)', () => {
    const graph = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '3000.00', '#10B981')],
      expenses: [cat('exp-1', 'Vivienda', '1200.00', '#EF4444')],
      unassigned_refunds: '0',
      invested: '500.00',
      left_in_accounts: '1300.00',
    });
    assert.ok(graph);
    assert.equal(assertBalancedAtRealScale(graph), 300_000);
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'left').map((n) => [n.label, n.amount]),
      [['Sueldo', 3000]],
    );
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'right').map((n) => [n.label, n.amount]),
      [
        ['Vivienda', 1200],
        ['Invertido', 500],
        ['Queda en cuentas', 1300],
      ],
    );
  });

  it('draws deficit and high investment using De tus ahorros (example 5.2)', () => {
    const graph = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '3000.00', '#10B981')],
      expenses: [cat('exp-1', 'Vivienda', '2500.00', '#EF4444')],
      unassigned_refunds: '0',
      invested: '1000.00',
      left_in_accounts: '-500.00',
    });
    assert.ok(graph);
    assert.equal(assertBalancedAtRealScale(graph), 350_000);
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'left').map((n) => [n.label, n.amount]),
      [
        ['Sueldo', 3000],
        ['De tus ahorros', 500],
      ],
    );
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'right').map((n) => [n.label, n.amount]),
      [
        ['Vivienda', 2500],
        ['Invertido', 1000],
      ],
    );
  });

  it('draws single-sided periods without going empty', () => {
    const noIncome = buildCashflowGraph({
      income: [],
      expenses: [cat('exp-1', 'Alimentación', '450.00')],
      unassigned_refunds: '0',
      invested: '200.00',
      left_in_accounts: '-650.00',
    });
    assert.ok(noIncome);
    assert.equal(assertBalancedAtRealScale(noIncome), 65_000);
    assert.deepEqual(
      noIncome.nodes.filter((n) => n.column === 'left').map((n) => [n.label, n.amount]),
      [['De tus ahorros', 650]],
    );

    const noExpenses = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '2000.00', '#10B981')],
      expenses: [],
      unassigned_refunds: '0',
      invested: '0',
      left_in_accounts: '2000.00',
    });
    assert.ok(noExpenses);
    assert.equal(assertBalancedAtRealScale(noExpenses), 200_000);
    assert.deepEqual(
      noExpenses.nodes.filter((n) => n.column === 'right').map((n) => [n.label, n.amount]),
      [['Queda en cuentas', 2000]],
    );
  });

  it('moves negative categories, unassigned refunds and investment withdrawals to the left', () => {
    const graph = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '2000.00', '#10B981')],
      expenses: [
        cat('exp-1', 'Alimentación', '600.00'),
        cat('exp-2', 'Ropa y calzado', '-120.00', '#EC4899'),
      ],
      unassigned_refunds: '50.00',
      invested: '-300.00',
      left_in_accounts: '1870.00',
    });
    assert.ok(graph);
    assert.equal(assertBalancedAtRealScale(graph), 247_000);
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'left').map((n) => [n.label, n.amount]),
      [
        ['Sueldo', 2000],
        ['Devolución: Ropa y calzado', 120],
        ['Devoluciones sin asignar', 50],
        ['Retirada de inversión', 300],
      ],
    );
    assert.deepEqual(
      graph.nodes.filter((n) => n.column === 'right').map((n) => [n.label, n.amount]),
      [
        ['Alimentación', 600],
        ['Queda en cuentas', 1870],
      ],
    );
  });

  it('groups >=2 small categories as "Resto (N categorías)" without swallowing structural nodes or a lone small category', () => {
    const grouped = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '4000.00', '#10B981')],
      expenses: [
        cat('e1', 'Vivienda', '1500.00'),
        cat('e2', 'A', '10.00'),
        cat('e3', 'B', '10.00'),
        cat('e4', 'C', '5.00'),
        cat('e5', 'D', '5.00'),
      ],
      unassigned_refunds: '0',
      invested: '20.00', // < 1.5%, must still stay visible as Invertido
      left_in_accounts: '2450.00',
    });
    assert.ok(grouped);
    assert.equal(assertBalancedAtRealScale(grouped), 400_000);
    assert.deepEqual(
      grouped.nodes.filter((n) => n.column === 'right').map((n) => [n.label, n.amount]),
      [
        ['Vivienda', 1500],
        ['Resto (4 categorías)', 30],
        ['Invertido', 20],
        ['Queda en cuentas', 2450],
      ],
    );

    // One small category is kept by name rather than hidden inside "Resto (1 categoría)".
    const loneSmall = buildCashflowGraph({
      income: [cat('inc-1', 'Sueldo', '4000.00', '#10B981')],
      expenses: [cat('e1', 'Vivienda', '1500.00'), cat('e2', 'Café', '5.00')],
      unassigned_refunds: '0',
      invested: '0',
      left_in_accounts: '2495.00',
    });
    assert.ok(loneSmall);
    assert.equal(assertBalancedAtRealScale(loneSmall), 400_000);
    assert.ok(loneSmall.nodes.some((n) => n.label === 'Café' && n.amount === 5));
  });

  it('returns null for an empty period', () => {
    assert.equal(
      buildCashflowGraph({
        income: [],
        expenses: [],
        unassigned_refunds: '0',
        invested: '0',
        left_in_accounts: '0',
      }),
      null,
    );
  });

  it('always balances to the exact cent at real scale across 1,000 random periods', () => {
    // Simple deterministic LCG so test runs are reproducible.
    let state = 123456789;
    const rand = () => {
      state = (1664525 * state + 1013904223) >>> 0;
      return state / 0x100000000;
    };
    const randInt = (min: number, max: number) =>
      Math.floor(rand() * (max - min + 1)) + min;

    for (let trial = 0; trial < 1000; trial++) {
      const nIncome = randInt(0, 10);
      const nExpense = randInt(0, 14);
      const income: CashflowCategory[] = [];
      let incomeCents = 0;
      for (let i = 0; i < nIncome; i++) {
        const c = randInt(1, 500_000);
        incomeCents += c;
        income.push(cat(i === 0 ? null : `inc-${i}`, `Ingreso ${i}`, (c / 100).toFixed(2)));
      }
      const expenses: CashflowCategory[] = [];
      let expenseCents = 0;
      for (let i = 0; i < nExpense; i++) {
        const c = randInt(-150_000, 300_000);
        if (c === 0) continue;
        expenseCents += c;
        expenses.push(cat(i === 0 ? null : `exp-${i}`, `Gasto ${i}`, (c / 100).toFixed(2)));
      }
      const unassignedCents = rand() < 0.4 ? randInt(0, 50_000) : 0;
      const investedCents = rand() < 0.6 ? randInt(-200_000, 300_000) : 0;
      const leftInAccountsCents =
        incomeCents - (expenseCents - unassignedCents) - investedCents;

      const data: CashflowResponse = {
        income,
        expenses,
        unassigned_refunds: (unassignedCents / 100).toFixed(2),
        invested: (investedCents / 100).toFixed(2),
        left_in_accounts: (leftInAccountsCents / 100).toFixed(2),
      };

      const graph = buildCashflowGraph(data);
      const hasAny =
        income.length > 0 ||
        expenses.length > 0 ||
        unassignedCents !== 0 ||
        investedCents !== 0;

      if (!hasAny) {
        assert.equal(graph, null);
      } else {
        assert.ok(graph);
        assertBalancedAtRealScale(graph);
        // Structural nodes must never be swallowed by Resto.
        if (investedCents > 0) assert.ok(graph.nodes.some((n) => n.id === 'invested'));
        if (investedCents < 0) {
          assert.ok(graph.nodes.some((n) => n.id === 'investment_withdrawal'));
        }
        if (leftInAccountsCents > 0) {
          assert.ok(graph.nodes.some((n) => n.id === 'left_in_accounts'));
        }
        if (leftInAccountsCents < 0) {
          assert.ok(graph.nodes.some((n) => n.id === 'from_savings'));
        }
      }
    }
  });
});

it('masks every Sankey node amount and tooltip when privacy mode is active', async () => {
  const win = new Window({ url: 'http://wallo.test/reports' });
  const doc = win.document;

  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }

  const globals: Record<string, unknown> = {
    window: win,
    document: doc,
    localStorage: win.localStorage,
    HTMLElement: win.HTMLElement,
    SVGElement: win.SVGElement,
    Node: win.Node,
    Element: win.Element,
    Event: win.Event,
    MouseEvent: win.MouseEvent,
    ResizeObserver: ResizeObserverStub,
    getComputedStyle: win.getComputedStyle.bind(win),
  };
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }

  setAmountsHidden(true);

  const { createRoot } = await import('react-dom/client');
  const { default: CashflowSankeyChart } = await import(
    '@/components/features/CashflowSankeyChart'
  );

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root: Root = createRoot(container as unknown as Element);

  try {
    await act(async () => {
      root.render(
        React.createElement(CashflowSankeyChart, {
          data: {
            income: [cat('inc-1', 'Sueldo', '3456.78', '#10B981')],
            expenses: [cat('exp-1', 'Vivienda', '1234.56', '#EF4444')],
            unassigned_refunds: '0',
            invested: '567.89',
            left_in_accounts: '1654.33',
          },
        }),
      );
    });

    await waitFor(() => container.querySelectorAll('svg rect').length >= 4);

    // Trigger mouseenter on a node to reveal its floating tooltip.
    const nodeGroup = container.querySelector('svg g');
    assert.ok(nodeGroup);
    await act(async () => {
      nodeGroup.dispatchEvent(
        new win.MouseEvent('mouseover', { bubbles: true, clientX: 200, clientY: 200 }),
      );
    });

    const fullText = container.textContent ?? '';
    assert.match(fullText, /••••/);
    assert.match(fullText, /Invertido/);
    assert.match(fullText, /Queda en cuentas/);
    for (const leaked of ['3456', '3.456', '1234', '1.234', '567', '568', '1654', '1.654']) {
      assert.ok(!fullText.includes(leaked), `Found unmasked amount ${leaked} in: ${fullText}`);
    }
  } finally {
    await act(async () => {
      root.unmount();
    });
    setAmountsHidden(false);
    await win.happyDOM.close();
  }
});
