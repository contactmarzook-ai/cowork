import { contextBridge, ipcRenderer, webUtils } from 'electron';

type BackendStatus = 'starting' | 'ready' | 'crashed' | 'stopped';
type MeetingState = {
  state: 'idle' | 'recording' | 'transcribing';
  session_id: string | null;
  started_at: string | null;
  started_ms: number | null;
  error?: string | null;
};

const api = {
  getBackend: (): Promise<{ baseUrl: string; token: string; status: BackendStatus }> =>
    ipcRenderer.invoke('cowork:getBackend'),
  pickFolder: (): Promise<string[]> => ipcRenderer.invoke('cowork:pickFolder'),
  pickFiles: (filters?: { name: string; extensions: string[] }[]): Promise<string[]> =>
    ipcRenderer.invoke('cowork:pickFiles', filters),
  revealInExplorer: (p: string): Promise<void> => ipcRenderer.invoke('cowork:revealInExplorer', p),
  openPath: (p: string): Promise<void> => ipcRenderer.invoke('cowork:openPath', p),
  // v2.4 (SPEC §35.3): the update installer is running — close everything so it can replace the files
  quitForUpdate: (): Promise<void> => ipcRenderer.invoke('cowork:quitForUpdate'),
  getAppInfo: (): Promise<{ version: string; isPackaged: boolean; userDataDir: string }> =>
    ipcRenderer.invoke('cowork:getAppInfo'),
  restartBackend: (): Promise<void> => ipcRenderer.invoke('cowork:restartBackend'),
  onBackendStatus: (cb: (s: BackendStatus) => void): (() => void) => {
    const listener = (_e: unknown, s: BackendStatus) => cb(s);
    ipcRenderer.on('backend-status', listener);
    return () => ipcRenderer.removeListener('backend-status', listener);
  },
  setTheme: (pref: 'system' | 'light' | 'dark'): Promise<void> => ipcRenderer.invoke('cowork:setTheme', pref),
  getDesktopPrefs: () => ipcRenderer.invoke('cowork:getDesktopPrefs'),
  setDesktopPrefs: (p: {
    hotkey?: string;
    pill?: boolean;
    closeToTray?: boolean | null;
    recordHotkey?: string;
    meetingConsent?: boolean;
  }) =>
    ipcRenderer.invoke('cowork:setDesktopPrefs', p),
  schedulesChanged: (): Promise<void> => ipcRenderer.invoke('cowork:schedulesChanged'),
  onSchedulesChanged: (cb: () => void): (() => void) => {
    const l = () => cb();
    ipcRenderer.on('schedules-changed', l);
    return () => ipcRenderer.removeListener('schedules-changed', l);
  },
  onOpenThread: (cb: (id: string) => void): (() => void) => {
    const l = (_e: unknown, id: string) => cb(id);
    ipcRenderer.on('open-thread', l);
    return () => ipcRenderer.removeListener('open-thread', l);
  },
  quick: {
    hide: (): Promise<void> => ipcRenderer.invoke('quick:hide'),
    expand: (threadId: string | null): Promise<void> => ipcRenderer.invoke('quick:expand', threadId),
    resize: (h: number): Promise<void> => ipcRenderer.invoke('quick:resize', h),
    onShown: (cb: () => void): (() => void) => {
      const l = () => cb();
      ipcRenderer.on('quick-shown', l);
      return () => ipcRenderer.removeListener('quick-shown', l);
    },
  },
  pill: {
    click: (): Promise<void> => ipcRenderer.invoke('pill:click'),
    menu: (): Promise<void> => ipcRenderer.invoke('pill:menu'),
    onState: (cb: (s: { label: string | null }) => void): (() => void) => {
      const l = (_e: unknown, s: { label: string | null }) => cb(s);
      ipcRenderer.on('pill-state', l);
      return () => ipcRenderer.removeListener('pill-state', l);
    },
  },
  // live meeting recorder (SPEC §26.3)
  meeting: {
    get: (): Promise<MeetingState> => ipcRenderer.invoke('meeting:get'),
    start: (): Promise<MeetingState> => ipcRenderer.invoke('meeting:start'),
    stop: (summarize = true): Promise<MeetingState> => ipcRenderer.invoke('meeting:stop', summarize),
    onState: (cb: (s: MeetingState) => void): (() => void) => {
      const l = (_e: unknown, s: MeetingState) => cb(s);
      ipcRenderer.on('meeting-state', l);
      return () => ipcRenderer.removeListener('meeting-state', l);
    },
    onSummarize: (cb: (sessionId: string) => void): (() => void) => {
      const l = (_e: unknown, sid: string) => cb(sid);
      ipcRenderer.on('meeting-summarize', l);
      return () => ipcRenderer.removeListener('meeting-summarize', l);
    },
  },
  // startup splash screen (SPEC §28)
  splash: {
    onState: (cb: (s: any) => void): (() => void) => {
      const l = (_e: unknown, s: any) => cb(s);
      ipcRenderer.on('splash-state', l);
      return () => ipcRenderer.removeListener('splash-state', l);
    },
    ready: (): Promise<void> => ipcRenderer.invoke('splash:ready'),
    action: (a: 'retry' | 'log' | 'quit'): Promise<void> => ipcRenderer.invoke('splash:action', a),
  },
  getPathForFile: (file: File): string => {
    try {
      return webUtils.getPathForFile(file);
    } catch {
      return '';
    }
  },
};

contextBridge.exposeInMainWorld('cowork', api);
