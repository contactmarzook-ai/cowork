import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { HotFolder, HotFolderInput } from '../api/types';
import { useUi } from './ui';

/** A hot-folder rule being created (id null) or edited (SPEC §23.1). */
export interface HotFolderDraft extends HotFolderInput {
  id: string | null;
}

interface HotFoldersState {
  rules: HotFolder[];
  loaded: boolean;
  editing: HotFolderDraft | null;
  refresh(): Promise<void>;
  openEditor(d: HotFolderDraft): void;
  closeEditor(): void;
  save(d: HotFolderDraft): Promise<boolean>;
  toggle(r: HotFolder): Promise<void>;
  remove(r: Pick<HotFolder, 'id' | 'name'>): Promise<boolean>;
}

const fail = (e: unknown) => useUi.getState().toast('error', errMsg(e));

export const useHotFolders = create<HotFoldersState>((set, get) => ({
  rules: [],
  loaded: false,
  editing: null,
  async refresh() {
    try {
      set({ rules: await api.hotFolders(), loaded: true });
    } catch {
      set({ loaded: true });
    }
  },
  openEditor: (d) => set({ editing: d }),
  closeEditor: () => set({ editing: null }),
  async save(d) {
    const { id, ...body } = d;
    try {
      if (id) await api.updateHotFolder(id, body);
      else await api.createHotFolder(body);
      set({ editing: null });
      useUi.getState().toast('success', id ? 'Hot folder updated' : `Watching “${body.name}”`);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
  async toggle(r) {
    try {
      await api.updateHotFolder(r.id, { enabled: !r.enabled });
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
    } catch (e) {
      fail(e);
    }
  },
  async remove(r) {
    try {
      await api.deleteHotFolder(r.id);
      set({ editing: null });
      useUi.getState().toast('info', `Stopped watching “${r.name}”`);
      await get().refresh();
      void window.cowork?.schedulesChanged?.();
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
}));

/** "📂 Invoices · In · *.pdf → Extract invoices" — the one-line summary shown in the Left Pane. */
export function hotFolderLine(r: Pick<HotFolder, 'folder_path' | 'glob_pattern'>, skillName?: string): string {
  const folder = r.folder_path.split(/[\\/]/).filter(Boolean).pop() ?? r.folder_path;
  return `${folder} · ${r.glob_pattern || '*'}${skillName ? ` → ${skillName}` : ''}`;
}

/** Client-side checks before saving; the backend validates again. */
export function draftProblem(d: HotFolderInput): string | null {
  if (!d.name.trim()) return 'Give the rule a name';
  if (!d.folder_path.trim()) return 'Pick a folder to watch';
  if (!d.skill_id) return 'Pick a skill to run';
  if (!(d.debounce_seconds >= 1 && d.debounce_seconds <= 300)) return 'Wait time must be 1–300 seconds';
  return null;
}
