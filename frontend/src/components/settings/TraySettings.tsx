import { useEffect, useState } from 'react';
import type { DesktopPrefs } from '../../api/types';
import { useUi } from '../../state/ui';

type Mode = 'auto' | 'on' | 'off';
const toMode = (v: boolean | null | undefined): Mode => (v === true ? 'on' : v === false ? 'off' : 'auto');

/** "Minimize to System Tray on close" (desktop app only). Automatic = on while any schedule is enabled. */
export function TraySettings() {
  const toast = useUi((s) => s.toast);
  const [prefs, setPrefs] = useState<DesktopPrefs | null>(null);
  const bridge = window.cowork;

  useEffect(() => {
    void bridge?.getDesktopPrefs?.().then(setPrefs);
  }, [bridge]);

  if (!bridge?.setDesktopPrefs) {
    return <p className="text-xs text-slate-500">The system tray and background schedules are available in the desktop app.</p>;
  }
  const mode = toMode(prefs?.closeToTray);
  const save = async (m: Mode) => {
    const r = await bridge.setDesktopPrefs!({ closeToTray: m === 'auto' ? null : m === 'on' });
    setPrefs(r);
    toast('success', 'Saved');
  };

  return (
    <div className="space-y-2 text-sm">
      <label className="flex items-center justify-between gap-3 py-1">
        <span>
          Minimize to System Tray on close
          <span className="block text-xs text-slate-500">
            Keeps Star Desk (and your schedules) running after you close the window. Quit from the tray icon.
          </span>
        </span>
        <select className="input !w-auto !py-1 text-xs" value={mode} onChange={(e) => void save(e.target.value as Mode)} aria-label="Minimize to tray">
          <option value="auto">Automatic{prefs?.hasSchedules ? ' (on)' : ' (off)'}</option>
          <option value="on">On</option>
          <option value="off">Off</option>
        </select>
      </label>
      <p className="text-[11px] text-slate-400">Automatic turns this on while any schedule is enabled.</p>
      {prefs && prefs.trayAvailable === false && (
        <p className="text-[11px] text-amber-600">This desktop has no system tray, so closing the window quits Star Desk.</p>
      )}
    </div>
  );
}
