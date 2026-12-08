import { contextBridge, ipcRenderer, webUtils } from 'electron';

type BackendStatus = 'starting' | 'ready' | 'crashed' | 'stopped';

const api = {
  getBackend: (): Promise<{ baseUrl: string; token: string; status: BackendStatus }> =>
    ipcRenderer.invoke('cowork:getBackend'),
  pickFolder: (): Promise<string[]> => ipcRenderer.invoke('cowork:pickFolder'),
  pickFiles: (filters?: { name: string; extensions: string[] }[]): Promise<string[]> =>
    ipcRenderer.invoke('cowork:pickFiles', filters),
  revealInExplorer: (p: string): Promise<void> => ipcRenderer.invoke('cowork:revealInExplorer', p),
  openPath: (p: string): Promise<void> => ipcRenderer.invoke('cowork:openPath', p),
  getAppInfo: (): Promise<{ version: string; isPackaged: boolean; userDataDir: string }> =>
    ipcRenderer.invoke('cowork:getAppInfo'),
  restartBackend: (): Promise<void> => ipcRenderer.invoke('cowork:restartBackend'),
  onBackendStatus: (cb: (s: BackendStatus) => void): (() => void) => {
    const listener = (_e: unknown, s: BackendStatus) => cb(s);
    ipcRenderer.on('backend-status', listener);
    return () => ipcRenderer.removeListener('backend-status', listener);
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
