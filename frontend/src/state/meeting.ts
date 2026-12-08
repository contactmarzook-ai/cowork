import { useEffect, useState } from 'react';
import { api, errMsg } from '../api/client';
import type { MeetingState } from '../api/types';
import { useChat } from './chat';
import { useUi } from './ui';

/** Live meeting recorder helpers (SPEC §26.3). The recording itself is owned by Electron's main process. */

export const IDLE: MeetingState = { state: 'idle', session_id: null, started_at: null, started_ms: null };

/** 252 000 ms → "04:12", 3 725 000 → "1:02:05". */
export function fmtTimer(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(s / 3600);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0');
  const ss = String(s % 60).padStart(2, '0');
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** "Ctrl+Alt+R" from an Electron accelerator. */
export function prettyAccel(a?: string | null): string {
  return (a ?? '').replace('CommandOrControl', 'Ctrl').replace(/\+/g, '+');
}

/** 754.2 s → "12 min 34 s". */
export function fmtDuration(sec?: number | null): string {
  if (sec === null || sec === undefined) return '—';
  const s = Math.round(sec);
  if (s < 60) return `${s} s`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h} h ${m} min` : `${m} min ${s % 60} s`;
}

/** The recorder state from the main process, with a timer that ticks every second while recording. */
export function useMeeting(): MeetingState & { elapsedMs: number; supported: boolean } {
  const bridge = window.cowork?.meeting;
  const [st, setSt] = useState<MeetingState>(IDLE);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!bridge) return;
    void bridge.get().then(setSt);
    return bridge.onState(setSt);
  }, [bridge]);
  useEffect(() => {
    if (st.state !== 'recording') return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [st.state]);
  const elapsedMs = st.state === 'recording' && st.started_ms ? now - st.started_ms : 0;
  return { ...st, elapsedMs, supported: !!bridge };
}

let pending: string | null = null;

/** Auto-MoM: run the minutes skill on a finished recording (waits if a task is still running). */
export async function summarizeRecording(sessionId: string): Promise<void> {
  const chat = useChat.getState();
  const toast = useUi.getState().toast;
  if (chat.running) {
    if (pending !== sessionId) toast('info', 'The meeting minutes will start when the current task finishes.');
    pending = sessionId;
    const unsub = useChat.subscribe((s) => {
      if (!s.running && pending === sessionId) {
        unsub();
        pending = null;
        void summarizeRecording(sessionId);
      }
    });
    return;
  }
  try {
    const prep = await api.meetingPrepare(sessionId);
    await useChat.getState().runSkill(prep.skill, prep.inputs, []);
  } catch (e) {
    toast('error', `Meeting minutes: ${errMsg(e)}`);
  }
}
