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
