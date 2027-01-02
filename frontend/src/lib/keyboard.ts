/** Less than this is a bar of the browser, not a keyboard. */
const MIN_KEYBOARD_PX = 100;

interface Viewport {
  height: number;
  offsetTop: number;
  scale: number;
}

/**
 * The keyboard of a phone covers the page instead of making it smaller, and the browser may
 * also move the page up. Returns how much of the bottom is hidden and the height that is left
 * in sight, or null without a keyboard. A page that is zoomed in is not one.
 */
export function keyboardOver(
  pageHeight: number,
  { height, offsetTop, scale }: Viewport,
): { hidden: number; visible: number } | null {
  if (scale > 1.01 || pageHeight - height < MIN_KEYBOARD_PX) return null;
  return {
    hidden: Math.max(0, Math.round(pageHeight - height - offsetTop)),
    visible: Math.round(height),
  };
}

/**
 * In Safari and in-app browsers (SFSafariViewController), a floating bottom toolbar can cover
 * the bottom of the fixed containing block while no keyboard is open. Anything >= MIN_KEYBOARD_PX
 * is ignored here so WebKit bug 323322 (a phantom keyboard without a focused field) does not
 * lift sheets into mid-air.
 */
export function bottomBarOver(
  pageHeight: number,
  { height, offsetTop, scale }: Viewport,
): { hidden: number; visible: number } | null {
  if (scale > 1.01) return null;
  const hidden = Math.round(pageHeight - height - offsetTop);
  if (hidden <= 1 || hidden >= MIN_KEYBOARD_PX) return null;
  return {
    hidden,
    visible: Math.round(height),
  };
}

/**
 * After the keyboard has been used, iOS may leave the visible part some pixels down the page
 * for good. What is fixed then shows that much higher: the header, out of the screen, and the
 * menu, with a gap below (https://bugs.webkit.org/show_bug.cgi?id=322900 and 297779). Returns
 * how much it is, 0 when all is well or the page is zoomed in.
 */
export function raisedBy({ offsetTop, scale }: Pick<Viewport, 'offsetTop' | 'scale'>): number {
  return scale > 1.01 ? 0 : Math.max(0, Math.round(offsetTop));
}
