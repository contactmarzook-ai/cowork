import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { RagStatus, RagWorkspaceStatus } from '../api/types';
import { useUi } from './ui';

interface RagState {
  status: RagStatus | null;
  refresh(): Promise<void>;
  index(wsId: string): Promise<void>;
  remove(wsId: string): Promise<void>;
}

let timer: ReturnType<typeof setTimeout> | null = null;

const busy = (s: RagStatus | null) =>
  !!s && Object.values(s.workspaces).some((w) => w.state === 'indexing' || w.state === 'queued');

/** Search-index status; polls every 1.5 s while something is indexing. */
export const useRag = create<RagState>((set, get) => ({
  status: null,
  async refresh() {
    try {
      const status = await api.ragStatus();
      const wasBusy = busy(get().status);
      set({ status });
      if (wasBusy && !busy(status)) {
        const done = Object.values(status.workspaces).filter((w) => w.enabled && w.state === 'done');
        if (done.length) useUi.getState().toast('success', 'Search index is up to date');
      }
      if (timer) clearTimeout(timer);
      timer = busy(status) ? setTimeout(() => void get().refresh(), 1500) : null;
    } catch {
      /* engine restarting */
    }
  },
  async index(wsId) {
    try {
      set({ status: await api.ragIndex(wsId) });
      await get().refresh();
    } catch (e) {
      useUi.getState().toast('error', errMsg(e));
    }
  },
  async remove(wsId) {
    try {
      set({ status: await api.ragRemove(wsId) });
    } catch (e) {
      useUi.getState().toast('error', errMsg(e));
    }
  },
}));

/** One-line status for a workspace: "indexing 12/40…", "indexed · 182 passages", "" when not enabled. */
export function ragLabel(w: RagWorkspaceStatus | undefined): string {
  if (!w || !w.enabled) return '';
  if (w.state === 'queued') return 'waiting to index…';
  if (w.state === 'indexing') return `indexing ${w.files_done}/${w.files_total}…`;
  if (w.state === 'error') return `index error${w.error ? `: ${w.error}` : ''}`;
  if (w.state === 'cancelled') return 'indexing stopped';
  return `indexed · ${w.chunks.toLocaleString()} passage${w.chunks === 1 ? '' : 's'}`;
}
