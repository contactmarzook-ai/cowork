import { useEffect, useState } from 'react';
import { fmtTimer, prettyAccel, useMeeting } from '../../state/meeting';

/** Header control: "Record meeting", or a red timer with Stop while recording (SPEC §26.3). */
export function RecordButton() {
  const m = useMeeting();
  const [accel, setAccel] = useState('');
  useEffect(() => {
    void window.cowork?.getDesktopPrefs?.().then((p) => setAccel(prettyAccel(p.recordHotkey)));
  }, []);
  if (!m.supported) return null;
  if (m.state === 'recording') {
    return (
      <button
        className="flex items-center gap-1.5 rounded-full bg-red-600 px-3 py-1 text-xs font-medium text-white shadow-sm hover:bg-red-700"
        onClick={() => void window.cowork?.meeting?.stop(true)}
        title="Stop the recording and make the minutes"
        data-testid="record-stop"
      >
        <span className="h-2 w-2 animate-pulse rounded-full bg-white" aria-hidden />
        <span className="tabular-nums">{fmtTimer(m.elapsedMs)}</span>
        <span className="border-l border-white/40 pl-1.5">Stop &amp; Summarize</span>
      </button>
    );
  }
  return (
    <button
      className="flex items-center gap-1.5 rounded-full border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50"
      onClick={() => void window.cowork?.meeting?.start()}
      title={`Record a Teams, Meet or Zoom call on this PC${accel ? ` (${accel})` : ''}`}
      data-testid="record-start"
    >
      <span className="h-2 w-2 rounded-full bg-red-500" aria-hidden />
      Record meeting
    </button>
  );
}
