import assert from 'node:assert/strict';
import { it } from 'node:test';
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { Window } from 'happy-dom';
import { setAmountsHidden } from '@/lib/hidden-amounts';
import type { BalanceEvolutionResponse } from '@/types/reports';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

async function renderBalanceChart(
  data: BalanceEvolutionResponse,
  hidden = false,
): Promise<{ text: string; unmount: () => Promise<void> }> {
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
    Node: win.Node,
    Element: win.Element,
    Event: win.Event,
    ResizeObserver: ResizeObserverStub,
    getComputedStyle: win.getComputedStyle.bind(win),
  };
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }

  setAmountsHidden(hidden);

  const { createRoot } = await import('react-dom/client');
  const { default: BalanceEvolutionChart } = await import(
    '@/components/features/BalanceEvolutionChart'
  );

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root: Root = createRoot(container as unknown as Element);

  await act(async () => {
    root.render(React.createElement(BalanceEvolutionChart, { data }));
  });

  const text = container.textContent ?? '';
  return {
    text,
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      setAmountsHidden(false);
      await win.happyDOM.close();
    },
  };
}

it('shows an empty message without error for a completely future period', async () => {
  const mounted = await renderBalanceChart({
    period: '2028-01-01 — 2028-03-31',
    data_points: [],
    start_balance: '2500.00',
    end_balance: '2500.00',
    total_change: '0.00',
    total_change_percent: 0,
  });
  try {
    assert.match(mounted.text, /No hay datos para el período seleccionado/);
  } finally {
    await mounted.unmount();
  }
});

it('uses Liquidez labels instead of Patrimonio and masks amounts when privacy mode is on', async () => {
  const data: BalanceEvolutionResponse = {
    period: '2026-04-01 — 2026-06-30',
    data_points: [
      { date: '2026-04-01', label: 'ABR', balance: '2000.00', change_percent: 5 },
      { date: '2026-05-01', label: 'MAY', balance: '2345.67', change_percent: 17.28 },
    ],
    start_balance: '1900.00',
    end_balance: '2345.67',
    total_change: '445.67',
    total_change_percent: 23.46,
  };

  const visible = await renderBalanceChart(data, false);
  try {
    assert.match(visible.text, /Liquidez inicial/);
    assert.match(visible.text, /Liquidez final/);
    assert.doesNotMatch(visible.text, /Patrimonio/);
    assert.match(visible.text, /2345,67/);
  } finally {
    await visible.unmount();
  }

  const hidden = await renderBalanceChart(data, true);
  try {
    assert.match(hidden.text, /Liquidez inicial/);
    assert.doesNotMatch(hidden.text, /2345,67/);
    assert.doesNotMatch(hidden.text, /1900,00/);
    assert.doesNotMatch(hidden.text, /445,67/);
  } finally {
    await hidden.unmount();
  }
});
