import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { Schedule, ScheduleInput } from '../api/types';
import { useUi } from './ui';

export const FALLBACK_PRESETS = ['Every weekday at 09:00', 'Every Friday at 17:00', 'Daily at 18:00', 'Monthly on the 1st at 09:00'];

/** A schedule being created (id null) or edited. */
export interface ScheduleDraft extends ScheduleInput {
  id: string | null;
}

interface SchedulesState {
  schedules: Schedule[];
  paused: boolean;
  presets: string[];
  loaded: boolean;
  editing: ScheduleDraft | null;
  refresh(): Promise<void>;
  setPaused(p: boolean): Promise<void>;
  openEditor(d: ScheduleDraft): void;
  closeEditor(): void;
  save(d: ScheduleDraft): Promise<boolean>;
  toggle(s: Schedule): Promise<void>;
  runNow(s: Schedule): Promise<void>;
  remove(s: Pick<Schedule, 'id'>): Promise<void>;
}

const fail = (e: unknown) => useUi.getState().toast('error', errMsg(e));

export const useSchedules = create<SchedulesState>((set, get) => ({
  schedules: [],
  paused: false,
  presets: FALLBACK_PRESETS,
  loaded: false,
  editing: null,
  async refresh() {
    try {
      const [schedules, state] = await Promise.all([api.schedules(), api.schedulerState()]);
      set({ schedules, paused: state.paused, presets: state.presets?.length ? state.presets : FALLBACK_PRESETS, loaded: true });
    } catch {
      set({ loaded: true });
    }
  },
  async setPaused(p) {
    try {
      const st = await api.setSchedulerPaused(p);
      set({ paused: st.paused });
      void window.cowork?.schedulesChanged?.();
      useUi.getState().toast('info', st.paused ? 'Schedules paused' : 'Schedules resumed');
    } catch (e) {
      fail(e);
    }
  },
  openEditor: (d) => set({ editing: d }),
  closeEditor: () => set({ editing: null }),
  async save(d) {
    const { id, ...body } = d;
    try {
      if (id) await api.updateSchedule(id, body);
      else await api.createSchedule(body);
      set({ editing: null });
      useUi.getState().toast('success', id ? 'Schedule updated' : `Scheduled “${body.name}”`);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
  async toggle(s) {
    try {
      await api.updateSchedule(s.id, { enabled: !s.enabled });
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
    } catch (e) {
      fail(e);
    }
  },
  async runNow(s) {
    try {
      await api.runScheduleNow(s.id);
      useUi.getState().toast('info', `Running “${s.name}” now…`);
      set({ schedules: get().schedules.map((x) => (x.id === s.id ? { ...x, running: true } : x)) });
    } catch (e) {
      fail(e);
    }
  },
  async remove(s) {
    try {
      await api.deleteSchedule(s.id);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
    } catch (e) {
      fail(e);
    }
  },
}));

/** "Today 09:00", "Tomorrow 17:00", "Fri 18 Dec 09:00" — relative to `now`. */
export function fmtWhen(iso: string | null, now: Date = new Date()): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  const hm = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false });
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(d) - day(now)) / 86400000);
  if (diff === 0) return `Today ${hm}`;
  if (diff === 1) return `Tomorrow ${hm}`;
  if (diff === -1) return `Yesterday ${hm}`;
  return `${d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })} ${hm}`;
}

/** Short label + colour class for a schedule's last outcome. */
export function statusBadge(s: Pick<Schedule, 'running' | 'last_status'>): { label: string; cls: string } | null {
  if (s.running || s.last_status === 'running') return { label: 'running', cls: 'text-indigo-600' };
  const st = s.last_status;
  if (!st) return null;
  if (st === 'ok') return { label: 'done', cls: 'text-emerald-600' };
  if (st === 'needs_approval') return { label: 'needs approval', cls: 'text-amber-600' };
  if (st === 'missed') return { label: 'missed', cls: 'text-slate-400' };
  if (st === 'rate limited') return { label: 'paused by rate limit', cls: 'text-amber-600' };
  if (st.startsWith('failed')) return { label: 'failed', cls: 'text-red-600' };
  return { label: st, cls: 'text-slate-500' };
}

/** Whether the value is one of the presets (else it is shown as a custom cron). */
export function isPreset(value: string, presets: string[]): boolean {
  return presets.some((p) => p.toLowerCase() === value.trim().toLowerCase());
}
