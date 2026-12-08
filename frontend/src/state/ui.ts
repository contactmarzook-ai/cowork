import { create } from 'zustand';
import type { Preview } from '../api/types';

export interface Toast {
  id: number;
  kind: 'info' | 'success' | 'error';
  text: string;
}

interface UiState {
  preview: Preview | null;
  previewTitle: string;
  previewLoading: boolean;
  rightTab: 'preview' | 'history';
  settingsOpen: boolean;
  contextFiles: string[];
  toasts: Toast[];
  historyVersion: number;
  setPreview(p: Preview | null, title?: string): void;
  setPreviewLoading(v: boolean): void;
  setRightTab(t: 'preview' | 'history'): void;
  setSettingsOpen(v: boolean): void;
  addContext(paths: string[]): void;
  removeContext(path: string): void;
  clearContext(): void;
  toast(kind: Toast['kind'], text: string): void;
  dismissToast(id: number): void;
  bumpHistory(): void;
}

let toastId = 1;

export const useUi = create<UiState>((set, get) => ({
  preview: null,
  previewTitle: '',
  previewLoading: false,
  rightTab: 'preview',
  settingsOpen: false,
  contextFiles: [],
  toasts: [],
  historyVersion: 0,
  setPreview: (p, title) => set({ preview: p, previewTitle: title ?? '', previewLoading: false, rightTab: 'preview' }),
  setPreviewLoading: (v) => set({ previewLoading: v, rightTab: 'preview' }),
  setRightTab: (t) => set({ rightTab: t }),
  setSettingsOpen: (v) => set({ settingsOpen: v }),
  addContext: (paths) => {
    const cur = new Set(get().contextFiles);
    paths.filter(Boolean).forEach((p) => cur.add(p));
    set({ contextFiles: [...cur] });
  },
  removeContext: (path) => set({ contextFiles: get().contextFiles.filter((p) => p !== path) }),
  clearContext: () => set({ contextFiles: [] }),
  toast: (kind, text) => {
    const id = toastId++;
    set({ toasts: [...get().toasts, { id, kind, text }] });
    setTimeout(() => get().dismissToast(id), kind === 'error' ? 8000 : 4000);
  },
  dismissToast: (id) => set({ toasts: get().toasts.filter((t) => t.id !== id) }),
  bumpHistory: () => set({ historyVersion: get().historyVersion + 1 }),
}));
