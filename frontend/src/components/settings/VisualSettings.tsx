/** v2.10.1 (SPEC §42.7): Settings → Visual mode — on-screen browser and app control. */
import { useEffect, useState } from 'react';
import type { Settings } from '../../api/types';
import { api, errMsg } from '../../api/client';
import { isLocked } from '../../state/enterprise';
import { SLOW_MO_CHOICES, visualSettings } from '../../state/visualGuard';
import { useUi } from '../../state/ui';
import { LockNote } from './EnterpriseSettings';

type Patch = (p: unknown, msg?: string) => Promise<void> | void;

export function VisualSettings({ settings, patch }: { settings: Settings; patch: Patch }) {
  const toast = useUi((s) => s.toast);
  const v = visualSettings(settings);
  const locked = isLocked(settings.policy, 'visual.enabled');
  const [path, setPath] = useState(v.browser_path);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => setPath(v.browser_path), [v.browser_path]);

  const forget = async () => {
    setBusy(true);
    try {
      await api.visualForgetSignins();
      toast('success', 'Portal sign-ins forgotten — you will sign in again next time');
      setConfirm(false);
    } catch (e) {
      toast('error', errMsg(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 text-sm" aria-label="Visual mode settings">
      <label className="flex items-center justify-between gap-3">
        <span>
          Allow Visual mode
          <span className="block text-xs text-slate-500">
            The 🖱️ Visual toggle and Visual flows: Star Desk works a web portal in a visible browser window, or a desktop app (also needs Desktop apps on),
            while you watch. Press Esc twice to stop at any time. Never used by schedules, watched folders, email triggers or Teams.
          </span>
        </span>
        <LockNote show={locked} />
        <input type="checkbox" className="h-4 w-4 accent-indigo-600" aria-label="Allow Visual mode" checked={v.enabled} disabled={locked}
          onChange={(e) => void patch({ visual: { enabled: e.target.checked } }, e.target.checked ? 'Visual mode allowed' : 'Visual mode off')} />
      </label>
      {v.enabled && (
        <div className="space-y-3 text-xs text-slate-600">
          <label className="flex items-center justify-between gap-3">
            <span>
              Slow motion between steps
              <span className="block text-slate-500">Easier to follow; slower. Each Visual flow can set its own.</span>
            </span>
            <select className="input !w-auto !py-0.5 text-xs" aria-label="Default slow motion" value={v.slow_mo}
              onChange={(e) => void patch({ visual: { slow_mo: Number(e.target.value) } }, 'Slow motion saved')}>
              {SLOW_MO_CHOICES.map((c) => (
                <option key={c.ms} value={c.ms}>{c.label}</option>
              ))}
            </select>
          </label>
          <div>
            <label className="font-medium text-slate-700" htmlFor="visual-browser-path">Browser</label>
            <div className="text-slate-500">Empty: Microsoft Edge, else Google Chrome. Or the full path of msedge.exe or chrome.exe.</div>
            <div className="mt-1 flex gap-2">
              <input id="visual-browser-path" className="input !py-1 text-xs" placeholder="C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
                value={path} onChange={(e) => setPath(e.target.value)} />
              <button className="btn-secondary !py-0.5 text-xs" disabled={path.trim() === v.browser_path}
                onClick={() => void patch({ visual: { browser_path: path.trim() } }, path.trim() ? 'Browser saved' : 'Using Edge / Chrome')}>
                Save
              </button>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <span className="flex-1">
              <span className="font-medium text-slate-700">Portal sign-ins</span>
              <span className="block text-slate-500">The visual browser remembers the portals you signed in to. Star Desk never sees or stores the passwords.</span>
            </span>
            {confirm ? (
              <span className="flex items-center gap-2">
                Forget all?
                <button className="btn-secondary !py-0.5 text-xs" onClick={() => setConfirm(false)} disabled={busy}>Keep</button>
                <button className="btn-primary !bg-red-600 !py-0.5 text-xs !text-white" onClick={() => void forget()} disabled={busy}>Forget</button>
              </span>
            ) : (
              <button className="btn-secondary !py-0.5 text-xs" onClick={() => setConfirm(true)}>Forget portal sign-ins</button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
