import { app, BrowserWindow, dialog, ipcMain, shell, type OpenDialogOptions } from 'electron';
import { spawn, execFile, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';

type BackendStatus = 'starting' | 'ready' | 'crashed' | 'stopped';

const HEALTH_TIMEOUT_MS = 180_000; // first launch: Windows Defender scans the frozen Python bundle
const MAX_RESTARTS = 3;

let mainWindow: BrowserWindow | null = null;
let backend: ChildProcess | null = null;
let backendPort = 0;
const backendToken = randomBytes(32).toString('hex');
let backendStatus: BackendStatus = 'starting';
let restarts = 0;
let quitting = false;
let logStream: fs.WriteStream | null = null;

const isDev = !app.isPackaged;
// dist-electron/ → frontend/ → repo root
const repoRoot = path.resolve(__dirname, '..', '..');

// ---------- helpers ----------

function log(line: string): void {
  const msg = `[${new Date().toISOString()}] ${line}\n`;
  if (isDev) process.stdout.write(msg);
  logStream?.write(msg);
}

function openLog(): void {
  const dir = path.join(app.getPath('userData'), 'logs');
  fs.mkdirSync(dir, { recursive: true });
  logStream = fs.createWriteStream(path.join(dir, 'electron-backend.log'), { flags: 'a' });
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      const port = typeof addr === 'object' && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

function setStatus(s: BackendStatus): void {
  backendStatus = s;
  log(`backend status: ${s}`);
  mainWindow?.webContents.send('backend-status', s);
}

function baseUrl(): string {
  return `http://127.0.0.1:${backendPort}`;
}

function backendCommand(): { cmd: string; args: string[]; cwd: string; env: NodeJS.ProcessEnv } {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    COWORK_TOKEN: backendToken,
    COWORK_PARENT_PID: String(process.pid),
    PYTHONUNBUFFERED: '1',
  };
  if (!isDev) {
    const exe = path.join(process.resourcesPath, 'backend', 'cowork-backend.exe');
    env.COWORK_DATA_DIR = app.getPath('userData');
    env.COWORK_RESOURCES_DIR = process.resourcesPath;
    return { cmd: exe, args: ['--port', String(backendPort)], cwd: path.dirname(exe), env };
  }
  const backendDir = path.join(repoRoot, 'backend');
  const venvPy =
    process.platform === 'win32'
      ? path.join(backendDir, '.venv', 'Scripts', 'python.exe')
      : path.join(backendDir, '.venv', 'bin', 'python');
  const py = fs.existsSync(venvPy) ? venvPy : process.platform === 'win32' ? 'python' : 'python3';
  env.COWORK_DEV = '1';
  env.COWORK_RESOURCES_DIR = path.join(repoRoot, 'resources');
  return { cmd: py, args: [path.join(backendDir, 'main.py'), '--port', String(backendPort)], cwd: backendDir, env };
}

async function waitForHealth(timeoutMs: number): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!backend || backend.exitCode !== null) return false;
    try {
      const res = await fetch(`${baseUrl()}/health`);
      if (res.ok) return true;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  return false;
}

async function startBackend(): Promise<void> {
  backendPort = await freePort();
  const { cmd, args, cwd, env } = backendCommand();
  log(`starting backend: ${cmd} ${args.join(' ')}`);
  setStatus('starting');
  try {
    backend = spawn(cmd, args, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  } catch (err) {
    log(`spawn failed: ${String(err)}`);
    setStatus('crashed');
    return;
  }
  backend.stdout?.on('data', (d: Buffer) => log(`[backend] ${d.toString().trimEnd()}`));
  backend.stderr?.on('data', (d: Buffer) => log(`[backend] ${d.toString().trimEnd()}`));
  backend.on('error', (err) => log(`backend process error: ${String(err)}`));
  const proc = backend;
  backend.on('exit', (code, signal) => {
    log(`backend exited code=${code} signal=${signal}`);
    if (proc !== backend) return;
    backend = null;
    if (quitting) return;
    setStatus('crashed');
    if (restarts < MAX_RESTARTS) {
      restarts += 1;
      log(`restarting backend (attempt ${restarts}/${MAX_RESTARTS})`);
      setTimeout(() => void startBackend(), 1000);
    }
  });

  const ok = await waitForHealth(HEALTH_TIMEOUT_MS);
  if (proc !== backend) return;
  if (ok) {
    setStatus('ready');
  } else {
    log('backend did not become healthy in time');
    setStatus('crashed');
  }
}

function killTree(pid: number): Promise<void> {
  return new Promise((resolve) => {
    if (process.platform === 'win32') {
      execFile('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true }, () => resolve());
    } else {
      try {
        process.kill(pid, 'SIGKILL');
      } catch {
        /* already gone */
      }
      resolve();
    }
  });
}

async function stopBackend(): Promise<void> {
  const proc = backend;
  if (!proc || proc.exitCode !== null) return;
  const exited = new Promise<void>((resolve) => proc.once('exit', () => resolve()));
  try {
    await fetch(`${baseUrl()}/api/system/shutdown`, {
      method: 'POST',
      headers: { 'X-Cowork-Token': backendToken },
      signal: AbortSignal.timeout(2000),
    });
  } catch {
    /* ignore — we kill below */
  }
  const timedOut = await Promise.race([
    exited.then(() => false),
    new Promise<boolean>((r) => setTimeout(() => r(true), 5000)),
  ]);
  if (timedOut && proc.pid) {
    log('backend did not exit in 5s; killing process tree');
    await killTree(proc.pid);
  }
}

// ---------- window ----------

function createWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1400,
    height: 900,
    minWidth: 1100,
    minHeight: 700,
    title: 'CoworkDesktop',
    backgroundColor: '#f8fafc',
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: true,
    },
  });
  mainWindow.setMenuBarVisibility(false);
  mainWindow.once('ready-to-show', () => mainWindow?.show());

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https:')) void shell.openExternal(url);
    return { action: 'deny' };
  });
  mainWindow.webContents.on('will-navigate', (e, url) => {
    const devUrl = process.env.VITE_DEV_SERVER_URL;
    if (devUrl && url.startsWith(devUrl)) return;
    e.preventDefault();
    if (url.startsWith('https:')) void shell.openExternal(url);
  });

  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) void mainWindow.loadURL(devUrl);
  else void mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));

  mainWindow.webContents.on('did-finish-load', () => {
    mainWindow?.webContents.send('backend-status', backendStatus);
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

// ---------- IPC ----------

function registerIpc(): void {
  ipcMain.handle('cowork:getBackend', () => ({ baseUrl: baseUrl(), token: backendToken, status: backendStatus }));
  ipcMain.handle('cowork:pickFolder', async () => {
    const opts: OpenDialogOptions = { properties: ['openDirectory', 'multiSelections', 'createDirectory'] };
    const res = mainWindow ? await dialog.showOpenDialog(mainWindow, opts) : await dialog.showOpenDialog(opts);
    return res.canceled ? [] : res.filePaths;
  });
  ipcMain.handle('cowork:pickFiles', async (_e, filters?: { name: string; extensions: string[] }[]) => {
    const opts: OpenDialogOptions = { properties: ['openFile', 'multiSelections'], filters: filters ?? [] };
    const res = mainWindow ? await dialog.showOpenDialog(mainWindow, opts) : await dialog.showOpenDialog(opts);
    return res.canceled ? [] : res.filePaths;
  });
  ipcMain.handle('cowork:revealInExplorer', (_e, p: string) => {
    if (typeof p === 'string' && p) shell.showItemInFolder(p);
  });
  ipcMain.handle('cowork:openPath', async (_e, p: string) => {
    if (typeof p === 'string' && p) await shell.openPath(p);
  });
  ipcMain.handle('cowork:getAppInfo', () => ({
    version: app.getVersion(),
    isPackaged: app.isPackaged,
    userDataDir: app.getPath('userData'),
  }));
  ipcMain.handle('cowork:restartBackend', async () => {
    restarts = 0;
    await stopBackend();
    await startBackend();
  });
}

// ---------- lifecycle ----------

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    openLog();
    registerIpc();
    createWindow();
    await startBackend();
  });

  app.on('before-quit', (e) => {
    if (quitting) return;
    quitting = true;
    e.preventDefault();
    void stopBackend().finally(() => {
      setStatus('stopped');
      logStream?.end();
      app.exit(0);
    });
  });

  app.on('window-all-closed', () => app.quit());
}
