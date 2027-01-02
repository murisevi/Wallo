/**
 * Going back while a window has something that is not saved, or is doing something.
 *
 * A browser says that the user has gone back when it has already done it. So while there is
 * something to lose, there is one more step in the history, with the same address and the same
 * state: going back only uses it up, and the window asks as if the user had closed it. The step
 * says nothing of what is written, and it is taken away when there is nothing else to lose.
 */

interface BackGuard {
  /** What the window does when the user goes back. */
  ask: () => void;
}

/** Of our own steps, whether the browser still has to make one, and where to. */
type Step = 'forward' | 'back' | null;

/** If the browser says nothing of a step in this time, it is not going to. */
const STEP_MS = 1000;

const guards: BackGuard[] = [];
const waiting = new Set<() => void>();
let step: Step = null;
let stepTimer: ReturnType<typeof setTimeout> | undefined;
/** What the step that is being taken away shows, or null if the pages have to hear of it. */
let leftPlace: string | null = null;
let listeningIn: Window | null = null;

function isExtraStep(): boolean {
  const { state } = window.history;
  return typeof state === 'object' && state !== null && 'walloGuard' in state;
}

/** What a step shows: a sheet has the address of its page, and Next changes its own part. */
function place(): string {
  const { state } = window.history;
  const ours = Object.entries(state ?? {}).filter(
    ([key]) => key !== 'walloGuard' && !key.startsWith('__'),
  );
  return JSON.stringify([window.location.href, ours]);
}

function take(next: Exclude<Step, null>, isHeard = false): void {
  step = next;
  leftPlace = isHeard ? null : place();
  clearTimeout(stepTimer);
  stepTimer = setTimeout(() => {
    step = null;
    settle();
  }, STEP_MS);
  if (next === 'forward') window.history.forward();
  else window.history.back();
}

/** Leaves the history as it has to be now, and then does what was waiting for it. */
function settle(): void {
  if (step) return;
  if (guards.length > 0) {
    if (isExtraStep()) return;
    window.history.pushState({ ...window.history.state, walloGuard: true }, '', window.location.href);
  } else if (isExtraStep()) {
    take('back');
  } else {
    const actions = [...waiting];
    waiting.clear();
    for (const action of actions) action();
  }
}

/** Before Next and the pages: nothing has changed for them. */
function handlePopState(event: PopStateEvent): void {
  if (step) {
    const wanted = step;
    // Unless the user has gone back too, and it is already another step.
    if (wanted === 'forward' || place() === leftPlace) event.stopImmediatePropagation();
    // The user went back again, or several steps at once.
    if (wanted === 'forward' && !isExtraStep()) {
      take('forward');
      return;
    }
    step = null;
    clearTimeout(stepTimer);
    settle();
  } else if (guards.length > 0 && !isExtraStep()) {
    event.stopImmediatePropagation();
    take('forward');
    guards.at(-1)?.ask();
  } else if (guards.length === 0 && isExtraStep()) {
    // One that was left behind, going forward or before a reload: the one below is the good one.
    event.stopImmediatePropagation();
    take('back', true);
  }
}

/** As soon as there is a page: before a reload, one of these steps may have been left. */
export function watchBack(): void {
  if (listeningIn === window) return;
  listeningIn = window;
  window.addEventListener('popstate', handlePopState, { capture: true });
  settle();
}

/** From now until the function that it returns is called, going back only calls `ask`. */
export function guardBack(ask: () => void): () => void {
  watchBack();
  const guard = { ask };
  guards.push(guard);
  settle();
  return () => {
    const index = guards.indexOf(guard);
    if (index === -1) return;
    guards.splice(index, 1);
    // Another one may take its place at once.
    queueMicrotask(settle);
  };
}

/**
 * For what reads or changes the history: at once if nothing is guarded, or else when it ends,
 * and the same function only once. With `force`, what is guarded is already being left.
 */
export function whenUnguarded(action: () => void, { force = false } = {}): void {
  watchBack();
  if (force) guards.length = 0;
  waiting.add(action);
  settle();
}
