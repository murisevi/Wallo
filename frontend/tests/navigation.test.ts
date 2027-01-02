import assert from 'node:assert/strict';
import { it } from 'node:test';
import { activeTab, MORE, pageTitle, TABS, TOP_MENU } from '@/lib/navigation';

it('marks the tab of the section, also inside it', () => {
  assert.equal(activeTab('/dashboard'), '/dashboard');
  assert.equal(activeTab('/transactions'), '/transactions');
  assert.equal(activeTab('/investments'), '/investments');
  assert.equal(activeTab('/reports/2026'), '/reports');
});

it('marks "Más" for what is in it, and nothing outside the sections', () => {
  for (const path of ['/budgets', '/goals', '/recurring', '/settings', '/settings/callback']) {
    assert.equal(activeTab(path), 'more', path);
  }
  assert.equal(activeTab('/banking/connect'), null);
  assert.equal(activeTab('/reportsx'), null);
});

it('gives each page the name of its section', () => {
  assert.equal(pageTitle('/transactions'), 'Movimientos');
  assert.equal(pageTitle('/settings/callback'), 'Ajustes');
  assert.equal(pageTitle('/banking/connect'), 'Conectar banco');
});

it('reaches every section from a phone, once', () => {
  const onPhone = [...TABS, ...MORE].map(({ href }) => href);
  assert.equal(new Set(onPhone).size, onPhone.length);
  for (const { href } of TOP_MENU) assert.ok(onPhone.includes(href), href);
});
