/** Renderer polling that backs off while the window is hidden in the tray (SPEC §27.3 low-RAM / low-CPU). */

export const HIDDEN_MIN_MS = 60_000;

/** The delay to use now: the normal interval while visible, at least a minute while hidden. */
export function pollDelay(baseMs: number, hidden: boolean): number {
  return hidden ? Math.max(baseMs * 6, HIDDEN_MIN_MS) : baseMs;
}

/** Calls ``fn`` every ``baseMs`` (slower while hidden; once right away when the window shows again).
 *  Returns a stop function — use it as a React effect cleanup. */
export function startPolling(fn: () => void, baseMs: number): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;
  const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden';
  const schedule = () => {
    if (stopped) return;
    timer = setTimeout(() => {
      fn();
      schedule();
    }, pollDelay(baseMs, hidden()));
  };
  const onVisible = () => {
    if (stopped || hidden()) return;
    if (timer) clearTimeout(timer);
    fn();
    schedule();
  };
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisible);
  schedule();
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisible);
  };
}
