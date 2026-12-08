/** Light / dark theme (Star Desk night mode). Stored per machine; follows Windows when set to "system". */
export type ThemePref = 'system' | 'light' | 'dark';
const KEY = 'stardesk.theme';
const ORDER: ThemePref[] = ['system', 'light', 'dark'];

const store = (): Storage | null => (typeof localStorage !== 'undefined' ? localStorage : null);
const media = (): MediaQueryList | null =>
  typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

export function getThemePref(): ThemePref {
  const v = store()?.getItem(KEY);
  return v === 'light' || v === 'dark' ? v : 'system';
}

export function resolveTheme(pref: ThemePref, systemDark: boolean): 'light' | 'dark' {
  return pref === 'system' ? (systemDark ? 'dark' : 'light') : pref;
}

export function nextThemePref(pref: ThemePref): ThemePref {
  return ORDER[(ORDER.indexOf(pref) + 1) % ORDER.length];
}

export function applyTheme(pref: ThemePref = getThemePref()): 'light' | 'dark' {
  if (typeof window !== 'undefined') void window.cowork?.setTheme?.(pref)?.catch(() => undefined);
  const t = resolveTheme(pref, !!media()?.matches);
  if (typeof document !== 'undefined') {
    document.documentElement.classList.toggle('dark', t === 'dark');
    document.documentElement.dataset.theme = t;
  }
  return t;
}

const listeners = new Set<(p: ThemePref) => void>();

export function setThemePref(pref: ThemePref): void {
  store()?.setItem(KEY, pref);
  applyTheme(pref);
  listeners.forEach((l) => l(pref));
}

export function onThemeChange(fn: (p: ThemePref) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** Call once per window: applies the theme now and keeps it in sync with Windows and the other Star Desk windows. */
export function initTheme(): void {
  applyTheme();
  media()?.addEventListener?.('change', () => applyTheme());
  if (typeof window !== 'undefined')
    window.addEventListener('storage', (e) => {
      if (e.key === KEY) {
        const p = getThemePref();
        applyTheme(p);
        listeners.forEach((l) => l(p));
      }
    });
}
