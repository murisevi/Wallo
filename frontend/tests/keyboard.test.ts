import assert from 'node:assert/strict';
import { it } from 'node:test';
import { bottomBarOver, keyboardOver, raisedBy } from '@/lib/keyboard';

it('says what the keyboard hides and what is left in sight', () => {
  assert.deepEqual(keyboardOver(844, { height: 508, offsetTop: 0, scale: 1 }), { hidden: 336, visible: 508 });
});

it('takes off what the browser has already moved the page up', () => {
  assert.deepEqual(keyboardOver(844, { height: 508, offsetTop: 200, scale: 1 }), { hidden: 136, visible: 508 });
  assert.deepEqual(keyboardOver(844, { height: 508, offsetTop: 340, scale: 1 }), { hidden: 0, visible: 508 });
});

it('does not take for a keyboard a bar of the browser or a page that is zoomed in', () => {
  assert.equal(keyboardOver(844, { height: 844, offsetTop: 0, scale: 1 }), null);
  assert.equal(keyboardOver(844, { height: 760, offsetTop: 0, scale: 1 }), null);
  assert.equal(keyboardOver(844, { height: 422, offsetTop: 100, scale: 2 }), null);
});

it('detects a floating browser bar at the bottom without triggering on phantom keyboards', () => {
  assert.deepEqual(bottomBarOver(844, { height: 767, offsetTop: 0, scale: 1 }), { hidden: 77, visible: 767 });
  assert.deepEqual(bottomBarOver(844, { height: 743, offsetTop: 24, scale: 1 }), { hidden: 77, visible: 743 });
  assert.equal(bottomBarOver(844, { height: 844, offsetTop: 0, scale: 1 }), null);
  assert.equal(bottomBarOver(812, { height: 744, offsetTop: 68, scale: 1 }), null);
  assert.equal(bottomBarOver(812, { height: 512, offsetTop: 0, scale: 1 }), null);
  assert.equal(bottomBarOver(844, { height: 767, offsetTop: 0, scale: 2 }), null);
});

it('says how much iOS has raised what is fixed, but not because of the zoom', () => {
  assert.equal(raisedBy({ offsetTop: 0, scale: 1 }), 0);
  assert.equal(raisedBy({ offsetTop: 67.99, scale: 1 }), 68);
  assert.equal(raisedBy({ offsetTop: -12, scale: 1 }), 0);
  assert.equal(raisedBy({ offsetTop: 100, scale: 2 }), 0);
});
