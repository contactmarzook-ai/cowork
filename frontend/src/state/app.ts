import { create } from 'zustand';
import { api, errMsg, resolveConnection } from '../api/client';
import type { BackendStatus, Health, Settings, Workspace } from '../api/types';

interface AppState {
  backendStatus: BackendStatus;
  connected: boolean;
  connectError: string | null;
  health: Health | null;
  onboardingCompleted: boolean | null;
  settings: Settings | null;
  workspaces: Workspace[];
  init(): Promise<void>;
  setBackendStatus(s: BackendStatus): void;
  refreshHealth(): Promise<void>;
  refreshSettings(): Promise<void>;
  refreshWorkspaces(): Promise<void>;
  refreshOnboarding(): Promise<void>;
}

let initStarted = false;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export const useApp = create<AppState>((set, get) => ({
  backendStatus: 'starting',
  connected: false,
  connectError: null,
  health: null,
  onboardingCompleted: null,
  settings: null,
  workspaces: [],

  async init() {
    if (initStarted) return;
    initStarted = true;
    const conn = await resolveConnection();
    if (window.cowork) set({ backendStatus: conn.status });
    // Poll /health until the engine answers (backend may still be booting).
    for (let attempt = 0; ; attempt++) {
      const status = get().backendStatus;
      if (window.cowork && status !== 'ready') {
        if (status === 'crashed' && attempt > 5) {
          set({ connectError: 'The local engine stopped unexpectedly.' });
        }
        await sleep(500);
        if (window.cowork) await resolveConnection(); // port may change after a restart
        continue;
      }
      try {
        const health = await api.health();
        set({ health, connected: true, connectError: null, backendStatus: 'ready' });
        break;
      } catch (e) {
        if (attempt > 10) set({ connectError: errMsg(e) });
        await sleep(1000);
      }
    }
    await Promise.all([get().refreshOnboarding(), get().refreshSettings(), get().refreshWorkspaces()]);
  },

  setBackendStatus(s) {
    set({ backendStatus: s });
    if (s === 'crashed') set({ connected: false });
    if (s === 'ready' && !get().connected) {
      void resolveConnection().then(() => get().refreshHealth());
    }
  },

  async refreshHealth() {
    try {
      const health = await api.health();
      set({ health, connected: true, connectError: null });
    } catch (e) {
      set({ connected: false, connectError: errMsg(e) });
    }
  },
  async refreshSettings() {
    try {
      set({ settings: await api.settings() });
    } catch {
      /* surfaced elsewhere */
    }
  },
  async refreshWorkspaces() {
    try {
      set({ workspaces: await api.workspaces() });
    } catch {
      /* ignore */
    }
  },
  async refreshOnboarding() {
    try {
      const st = await api.onboardingStatus();
      set({ onboardingCompleted: st.completed });
    } catch {
      set({ onboardingCompleted: true });
    }
  },
}));
