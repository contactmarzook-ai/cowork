import { useCallback, useEffect, useState } from 'react';
import { api, errMsg, native } from '../../api/client';
import type { DesktopPrefs, MeetingDevices, MeetingSession, Settings } from '../../api/types';
import { fmtDuration, prettyAccel, summarizeRecording, useMeeting } from '../../state/meeting';
import { useUi } from '../../state/ui';

const DEFAULT_RECORD = 'CommandOrControl+Alt+R';

/** Settings → Meeting recorder (SPEC §26.3): devices, shortcut, minutes folder, raw audio, recent recordings. */
export function MeetingSettings({ settings, patch }: { settings: Settings; patch: (p: unknown, msg?: string) => Promise<void> }) {
  const toast = useUi((s) => s.toast);
  const setSettingsOpen = useUi((s) => s.setSettingsOpen);
  const meeting = useMeeting();
  const [devices, setDevices] = useState<MeetingDevices | null>(null);
  const [items, setItems] = useState<MeetingSession[] | null>(null);
  const [prefs, setPrefs] = useState<DesktopPrefs | null>(null);
  const [hotkey, setHotkey] = useState('');
  const m = settings.meetings ?? { max_minutes: 240, delete_audio_after: false, minutes_workspace_id: null };
  const [maxMin, setMaxMin] = useState(String(m.max_minutes));
  const bridge = window.cowork;

  const load = useCallback(async () => {
    try {
      const [d, l] = await Promise.all([api.meetingDevices(), api.meetings(10)]);
      setDevices(d);
      setItems(l.items);
    } catch (e) {
      toast('error', `Meeting recorder: ${errMsg(e)}`);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load, meeting.state]);
  useEffect(() => {
    void bridge?.getDesktopPrefs?.().then((p) => {
      setPrefs(p);
      setHotkey(p.recordHotkey ?? DEFAULT_RECORD);
    });
  }, [bridge]);

  const savePrefs = async (p: Partial<DesktopPrefs>, msg = 'Saved') => {
    if (!bridge?.setDesktopPrefs) return;
    const r = await bridge.setDesktopPrefs(p);
    setPrefs(r);
    setHotkey(r.recordHotkey ?? DEFAULT_RECORD);
    if (r.recordHotkeyError) toast('error', r.recordHotkeyError);
    else toast('success', msg);
  };

  const remove = async (s: MeetingSession) => {
    if (!confirm('Delete this recording and its transcript? Minutes already saved in your folders stay.')) return;
    try {
      await api.meetingDelete(s.session_id);
      await load();
    } catch (e) {
      toast('error', errMsg(e));
    }
  };

  const minutes = (s: MeetingSession) => {
    setSettingsOpen(false);
    void summarizeRecording(s.session_id);
  };

  const dev = (label: string, d: MeetingDevices['microphone']) => (
    <div className="flex items-center gap-2 text-xs">
      <span className={`h-2 w-2 shrink-0 rounded-full ${d ? 'bg-emerald-500' : 'bg-slate-300'}`} aria-hidden />
      <span className="w-28 shrink-0 text-slate-500">{label}</span>
      <span className="min-w-0 truncate text-slate-700" title={d?.name}>
        {d ? d.name : 'Not found'}
      </span>
    </div>
  );

  const workspaces = settings.workspaces ?? [];
  return (
    <div className="space-y-3 text-sm">
      <p className="text-xs text-slate-500">
        Record a Teams, Google Meet or Zoom call on this PC — your microphone and the meeting sound, no extra drivers. When you
        stop, Star Desk transcribes it here (labelled <b>[Me]</b> / <b>[Others]</b>) and drafts the minutes and a follow-up email.
        Nothing is uploaded. Always tell participants before you record.
      </p>
      <div className="space-y-1 rounded-md bg-slate-50 p-2" aria-label="Audio devices">
        {devices ? (
          <>
            {dev('Microphone (Me)', devices.microphone)}
            {dev('Speakers (Others)', devices.loopback)}
            {devices.mode === 'demo' && <div className="text-[11px] text-slate-400">Demo audio (records silence) — real capture needs Windows.</div>}
            {!devices.available && devices.reason && <div className="text-[11px] text-red-600">{devices.reason}</div>}
          </>
        ) : (
          <div className="h-8 animate-pulse rounded bg-slate-100" />
        )}
      </div>

      {bridge?.setDesktopPrefs && (
        <label className="block">
          <span className="text-xs text-slate-600">Start / stop shortcut (current: {prefs ? prettyAccel(prefs.recordHotkey ?? DEFAULT_RECORD) : '…'})</span>
          <div className="mt-1 flex gap-2">
            <input
              className="flex-1 rounded-md border border-slate-300 px-2 py-1 font-mono text-xs"
              value={hotkey}
              onChange={(e) => setHotkey(e.target.value)}
              aria-label="Record meeting shortcut"
            />
            <button
              className="btn-secondary !py-1 text-xs"
              disabled={!hotkey.trim() || hotkey === prefs?.recordHotkey}
              onClick={() => void savePrefs({ recordHotkey: hotkey })}
            >
              Set
            </button>
            <button className="btn-ghost !py-1 text-xs" onClick={() => void savePrefs({ recordHotkey: DEFAULT_RECORD })}>
              Reset
            </button>
          </div>
          <span className="text-[11px] text-slate-400">Also in the tray menu and by right-clicking the floating button.</span>
        </label>
      )}

      <label className="flex items-center justify-between gap-3">
        <span className="text-xs text-slate-600">Save minutes in</span>
        <select
          className="max-w-[60%] rounded-md border border-slate-300 px-2 py-1 text-xs"
          value={m.minutes_workspace_id ?? ''}
          onChange={(e) => void patch({ meetings: { minutes_workspace_id: e.target.value || null } }, 'Saved')}
          aria-label="Folder for meeting minutes"
        >
          <option value="">{workspaces[0] ? `${workspaces[0].label} (first approved folder)` : 'Add an approved folder first'}</option>
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.label}
            </option>
          ))}
        </select>
      </label>
      <p className="-mt-2 text-[11px] text-slate-400">In a "Meeting minutes" folder inside it.</p>

      <label className="flex items-center justify-between gap-3">
        <span className="text-xs text-slate-600">Stop a recording automatically after</span>
        <span className="flex items-center gap-1 text-xs">
          <input
            className="w-16 rounded-md border border-slate-300 px-2 py-1 text-right text-xs"
            value={maxMin}
            onChange={(e) => setMaxMin(e.target.value.replace(/\D/g, ''))}
            onBlur={() => {
              const n = Number(maxMin);
              if (n && n !== m.max_minutes) void patch({ meetings: { max_minutes: n } }, `Recordings stop after ${n} minutes`);
            }}
            aria-label="Maximum recording length in minutes"
          />
          minutes
        </span>
      </label>

      <label className="flex items-center justify-between gap-3">
        <span>
          <span className="text-xs text-slate-600">Delete the audio after it is transcribed</span>
          <span className="block text-[11px] text-slate-400">Keeps only the transcript and the minutes.</span>
        </span>
        <input
          type="checkbox"
          className="h-4 w-4"
          checked={m.delete_audio_after}
          onChange={(e) => void patch({ meetings: { delete_audio_after: e.target.checked } }, 'Saved')}
          aria-label="Delete audio after transcription"
        />
      </label>

      {prefs?.meetingConsent && (
        <button className="btn-ghost !px-0 text-[11px]" onClick={() => void savePrefs({ meetingConsent: false }, 'The reminder will show again')}>
          Show the "tell participants" reminder again
        </button>
      )}

      <div>
        <div className="mb-1 text-xs font-medium text-slate-600">Recent recordings</div>
        {items && !items.length && <div className="text-xs text-slate-400">No recordings yet.</div>}
        <ul className="space-y-1" aria-label="Recent recordings">
          {items?.map((s) => (
            <li key={s.session_id} className="flex items-center gap-2 rounded-md border border-slate-200 px-2 py-1.5 text-xs">
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium text-slate-700">
                  {s.started_at ? new Date(s.started_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : s.session_id}
                  {s.title ? ` · ${s.title}` : ''}
                </div>
                <div className="text-[11px] text-slate-400">
                  {s.status === 'recording' ? 'Recording…' : fmtDuration(s.duration_sec)}
                  {s.status === 'recovered' ? ' · recovered after an unexpected stop' : ''}
                  {s.has_transcript ? ' · transcribed' : ''}
                  {!s.has_audio && s.has_transcript ? ' · audio deleted' : ''}
                </div>
              </div>
              {s.status !== 'recording' && (
                <button className="btn-secondary shrink-0 !px-2 !py-0.5 text-[11px]" onClick={() => minutes(s)}>
                  Make minutes
                </button>
              )}
              {bridge && (
                <button className="btn-ghost shrink-0 !px-1.5 !py-0.5 text-[11px]" onClick={() => native.reveal(s.folder)} title="Show in folder">
                  📂
                </button>
              )}
              {s.status !== 'recording' && (
                <button className="btn-ghost shrink-0 !px-1.5 !py-0.5 text-[11px]" onClick={() => void remove(s)} aria-label="Delete recording" title="Delete">
                  🗑
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
