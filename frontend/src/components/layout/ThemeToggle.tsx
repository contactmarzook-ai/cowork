import { useEffect, useState } from 'react';
import { getThemePref, nextThemePref, onThemeChange, setThemePref, type ThemePref } from '../../theme';

const ICON: Record<ThemePref, string> = { system: '🖥️', light: '☀️', dark: '🌙' };
const LABEL: Record<ThemePref, string> = { system: 'Theme: follow Windows', light: 'Theme: light', dark: 'Theme: dark' };

export function useThemePref(): [ThemePref, (p: ThemePref) => void] {
  const [pref, setPref] = useState<ThemePref>(getThemePref);
  useEffect(() => onThemeChange(setPref), []);
  return [pref, setThemePref];
}

/** Header button: cycles follow-Windows → light → dark. */
export function ThemeToggle() {
  const [pref, set] = useThemePref();
  const next = nextThemePref(pref);
  return (
    <button className="btn-ghost !px-2" onClick={() => set(next)} aria-label={LABEL[pref]} title={`${LABEL[pref]} — click for ${LABEL[next].slice(7)}`}>
      {ICON[pref]}
    </button>
  );
}

/** Segmented control for the Settings drawer. */
export function ThemePicker() {
  const [pref, set] = useThemePref();
  return (
    <div className="inline-flex rounded-md border border-slate-300 p-0.5" role="radiogroup" aria-label="Theme">
      {(['system', 'light', 'dark'] as const).map((p) => (
        <button
          key={p}
          role="radio"
          aria-checked={pref === p}
          className={`rounded px-3 py-1 text-xs ${pref === p ? 'bg-slate-900 text-surface' : 'text-slate-600 hover:bg-slate-100'}`}
          onClick={() => set(p)}
        >
          {ICON[p]} {p === 'system' ? 'Windows' : p === 'light' ? 'Light' : 'Dark'}
        </button>
      ))}
    </div>
  );
}
