import { app, BrowserWindow, dialog, globalShortcut, ipcMain, nativeTheme, screen, shell, type OpenDialogOptions } from 'electron';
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

// ---------- v1.3 rename: data lives in %APPDATA%\StarDesk (SPEC §19) ----------
// Must run before anything touches userData (single-instance lock, logs, caches).
function useStarDeskDataDir(): void {
  const appData = app.getPath('appData');
  const target = path.join(appData, 'StarDesk');
  const legacy = path.join(appData, 'CoworkDesktop');
  if (!fs.existsSync(target) && fs.existsSync(legacy)) {
    try {
      fs.renameSync(legacy, target);
    } catch {
      try {
        fs.cpSync(legacy, target, { recursive: true });
      } catch {
        /* fall back to a fresh folder */
      }
    }
  }
  fs.mkdirSync(target, { recursive: true });
  app.setPath('userData', target);
}
if (!isDev || process.env.STARDESK_USERDATA === '1') useStarDeskDataDir();
app.setName('Star Desk');
if (process.platform === 'win32') app.setAppUserModelId('com.stardesk.app');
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
    title: 'Star Desk',
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#0b1222' : '#f8fafc',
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
    // helper windows must not keep the app alive
    quickWindow?.destroy();
    pillWindow?.destroy();
    if (pillTimer) clearInterval(pillTimer);
    pillTimer = null;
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

  // ---- v1.3 Live Office companion ----
  ipcMain.handle('cowork:getDesktopPrefs', () => prefs);
  ipcMain.handle('cowork:setDesktopPrefs', (_e, patch: Partial<DesktopPrefs>) => {
    const next: DesktopPrefs = { ...prefs };
    if (patch && typeof patch.hotkey === 'string' && patch.hotkey.trim()) next.hotkey = patch.hotkey.trim();
    if (patch && typeof patch.pill === 'boolean') next.pill = patch.pill;
    const hotkeyError = next.hotkey !== prefs.hotkey ? registerHotkey(next.hotkey) : null;
    if (hotkeyError) next.hotkey = prefs.hotkey; // keep the working one
    prefs = next;
    savePrefs();
    updatePillPolling();
    return { ...prefs, hotkeyError };
  });
  // Light / dark theme: the renderer's choice also drives native chrome (title bar, dialogs, scrollbars)
  ipcMain.handle('cowork:setTheme', (_e, pref: string) => {
    nativeTheme.themeSource = pref === 'light' || pref === 'dark' ? pref : 'system';
    mainWindow?.setBackgroundColor(nativeTheme.shouldUseDarkColors ? '#0b1222' : '#f8fafc');
  });
  ipcMain.handle('quick:hide', () => quickWindow?.hide());
  ipcMain.handle('quick:resize', (_e, h: number) => {
    if (!quickWindow || typeof h !== 'number' || !Number.isFinite(h)) return;
    const [w] = quickWindow.getSize();
    // a non-resizable window can't shrink on some platforms (size hints are pinned): unlock briefly
    quickWindow.setResizable(true);
    quickWindow.setSize(w, Math.max(QUICK_MIN_H, Math.min(QUICK_MAX_H, Math.round(h))));
    quickWindow.setResizable(false);
  });
  ipcMain.handle('quick:expand', (_e, threadId: string | null) => {
    quickWindow?.hide();
    if (!mainWindow) createWindow();
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
      if (typeof threadId === 'string' && threadId) mainWindow.webContents.send('open-thread', threadId);
    }
  });
  ipcMain.handle('pill:click', () => toggleQuick());
}

// ---------- v1.3 Quick-Prompt bar, global shortcut, floating pill (SPEC §18.4) ----------

interface DesktopPrefs {
  hotkey: string;
  pill: boolean;
}
const QUICK_W = 640;
const QUICK_MIN_H = 96;
const QUICK_MAX_H = 460;
const PILL_SIZE = 56;
const PILL_POLL_MS = 4000;
let prefs: DesktopPrefs = { hotkey: 'CommandOrControl+Shift+Space', pill: false };
let registeredHotkey: string | null = null;
let quickWindow: BrowserWindow | null = null;
let pillWindow: BrowserWindow | null = null;
let pillTimer: NodeJS.Timeout | null = null;

function prefsPath(): string {
  return path.join(app.getPath('userData'), 'desktop.json');
}

function loadPrefs(): void {
  try {
    const raw = JSON.parse(fs.readFileSync(prefsPath(), 'utf-8'));
    if (typeof raw.hotkey === 'string' && raw.hotkey) prefs.hotkey = raw.hotkey;
    if (typeof raw.pill === 'boolean') prefs.pill = raw.pill;
  } catch {
    /* defaults */
  }
}

function savePrefs(): void {
  try {
    fs.writeFileSync(prefsPath(), JSON.stringify(prefs, null, 2));
  } catch (err) {
    log(`could not save desktop prefs: ${String(err)}`);
  }
}

/** Returns an error message, or null when the shortcut is registered. */
function registerHotkey(accel: string): string | null {
  try {
    if (registeredHotkey) globalShortcut.unregister(registeredHotkey);
    const ok = globalShortcut.register(accel, toggleQuick);
    if (!ok) {
      if (registeredHotkey) globalShortcut.register(registeredHotkey, toggleQuick);
      return `${accel} is already used by another app. Pick a different shortcut.`;
    }
    registeredHotkey = accel;
    log(`quick prompt shortcut: ${accel}`);
    return null;
  } catch (err) {
    if (registeredHotkey) globalShortcut.register(registeredHotkey, toggleQuick);
    return `"${accel}" is not a valid shortcut (${String(err)})`;
  }
}

function loadPage(win: BrowserWindow, page: 'quick' | 'pill'): void {
  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) void win.loadURL(`${devUrl.replace(/\/$/, '')}/${page}.html`);
  else void win.loadFile(path.join(__dirname, '..', 'dist', `${page}.html`));
}

function lockDown(win: BrowserWindow): void {
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', (e) => e.preventDefault());
}

function createQuickWindow(): BrowserWindow {
  const win = new BrowserWindow({
    width: QUICK_W,
    height: QUICK_MIN_H,
    frame: false,
    transparent: true,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    show: false,
    title: 'Star Desk',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.setAlwaysOnTop(true, 'floating');
  lockDown(win);
  loadPage(win, 'quick');
  win.on('closed', () => {
    quickWindow = null;
  });
  return win;
}

function toggleQuick(): void {
  if (!quickWindow) quickWindow = createQuickWindow();
  const win = quickWindow;
  if (win.isVisible() && win.isFocused()) {
    win.hide();
    return;
  }
  // centre horizontally, upper third of the display under the mouse
  const d = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).workArea;
  win.setPosition(Math.round(d.x + (d.width - QUICK_W) / 2), Math.round(d.y + d.height * 0.22));
  const show = () => {
    win.show();
    win.focus();
    win.webContents.send('quick-shown');
  };
  if (win.webContents.isLoading()) win.webContents.once('did-finish-load', show);
  else show();
}

function createPillWindow(): BrowserWindow {
  const d = screen.getPrimaryDisplay().workArea;
  const win = new BrowserWindow({
    width: PILL_SIZE + 8,
    height: PILL_SIZE + 8,
    x: d.x + d.width - PILL_SIZE - 28,
    y: d.y + d.height - PILL_SIZE - 28,
    frame: false,
    transparent: true,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    focusable: false,
    show: false,
    hasShadow: false,
    title: 'Star Desk',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.setAlwaysOnTop(true, 'floating');
  lockDown(win);
  loadPage(win, 'pill');
  win.on('closed', () => {
    pillWindow = null;
  });
  return win;
}

async function pollOffice(): Promise<void> {
  if (backendStatus !== 'ready') return;
  try {
    const res = await fetch(`${baseUrl()}/api/office/active`, {
      headers: { 'X-Cowork-Token': backendToken },
      signal: AbortSignal.timeout(3000),
    });
    const a = (await res.json()) as { available?: boolean; label?: string | null; apps?: Record<string, { title?: string }> };
    const open = !!a.available && Object.values(a.apps ?? {}).some((x) => !!x?.title);
    if (open) {
      if (!pillWindow) pillWindow = createPillWindow();
      pillWindow.webContents.send('pill-state', { label: a.label ?? null });
      if (!pillWindow.isVisible()) pillWindow.showInactive();
    } else {
      pillWindow?.hide();
    }
  } catch {
    /* backend busy — try again next tick */
  }
}

function updatePillPolling(): void {
  if (prefs.pill && !pillTimer) {
    pillTimer = setInterval(() => void pollOffice(), PILL_POLL_MS);
    void pollOffice();
  } else if (!prefs.pill && pillTimer) {
    clearInterval(pillTimer);
    pillTimer = null;
    pillWindow?.destroy();
    pillWindow = null;
  }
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
    loadPrefs();
    createWindow();
    const err = registerHotkey(prefs.hotkey);
    if (err) log(`quick prompt shortcut not registered: ${err}`);
    updatePillPolling();
    await startBackend();
  });

  app.on('will-quit', () => globalShortcut.unregisterAll());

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

  // the quick bar / pill are helper windows: closing the main window quits the app
  app.on('window-all-closed', () => app.quit());
}
