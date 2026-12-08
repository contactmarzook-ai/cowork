import { useEffect, useState } from 'react';
import type { DesktopPrefs } from '../../api/types';
import { useUi } from '../../state/ui';

/** Hotkey for the Quick-Prompt bar + floating pill toggle (stored by Electron in desktop.json). */
export function LiveOfficeSettings() {
  const toast = useUi((s) => s.toast);
  const [prefs, setPrefs] = useState<DesktopPrefs | null>(null);
  const [hotkey, setHotkey] = useState('');
  const bridge = window.cowork;

  useEffect(() => {
    void bridge?.getDesktopPrefs?.().then((p) => {
      setPrefs(p);
      setHotkey(p.hotkey);
    });
  }, [bridge]);

  if (!bridge?.setDesktopPrefs) {
    return <p className="text-xs text-slate-500">The Quick-Prompt bar and the floating button are available in the desktop app.</p>;
  }

  const save = async (patch: Partial<DesktopPrefs>) => {
    const r = await bridge.setDesktopPrefs!(patch);
    setPrefs(r);
    setHotkey(r.hotkey);
    if (r.hotkeyError) toast('error', r.hotkeyError);
    else toast('success', 'Saved');
  };

  const pretty = (k: string) => k.replace('CommandOrControl', 'Ctrl').replace(/\+/g, ' + ');

  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-slate-500">
        Work on the Excel workbook, PowerPoint slide, Word document or Outlook email that is open right now. Edits appear
        immediately and are never saved for you.
      </p>
      <label className="block">
        <span className="text-xs text-slate-600">Quick-Prompt shortcut (current: {prefs ? pretty(prefs.hotkey) : '…'})</span>
        <div className="mt-1 flex gap-2">
          <input
            className="flex-1 rounded-md border border-slate-300 px-2 py-1 font-mono text-xs"
            value={hotkey}
            onChange={(e) => setHotkey(e.target.value)}
            placeholder="CommandOrControl+Shift+Space"
            aria-label="Quick-Prompt shortcut"
          />
          <button className="btn-secondary !py-1 text-xs" disabled={!hotkey.trim() || hotkey === prefs?.hotkey} onClick={() => void save({ hotkey })}>
            Set
          </button>
          <button className="btn-ghost !py-1 text-xs" onClick={() => void save({ hotkey: 'CommandOrControl+Shift+Space' })}>
            Reset
          </button>
        </div>
        <span className="text-[11px] text-slate-400">Examples: CommandOrControl+Shift+Space, Alt+Space, CommandOrControl+Alt+K</span>
      </label>
      <label className="flex items-center justify-between gap-3 py-1">
        <span>
          Floating star button
          <span className="block text-xs text-slate-500">Shows in the screen corner while an Office file is open.</span>
        </span>
        <input
          type="checkbox"
          className="h-4 w-4"
          checked={!!prefs?.pill}
          onChange={(e) => void save({ pill: e.target.checked })}
          aria-label="Floating button"
        />
      </label>
    </div>
  );
}
