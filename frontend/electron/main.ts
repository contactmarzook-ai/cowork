import {
  app,
  BrowserWindow,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  nativeImage,
  nativeTheme,
  Notification,
  screen,
  shell,
  Tray,
  type OpenDialogOptions,
} from 'electron';
import { spawn, execFile, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { STOP_URL, VISUAL_POLL_MS, badgeClickable, badgeUrl, createDoublePress } from '../src/state/visualGuard';

type BackendStatus = 'starting' | 'ready' | 'crashed' | 'stopped';

// first launch: Windows Defender scans the frozen Python bundle (COWORK_HEALTH_TIMEOUT_MS: tests only)
const HEALTH_TIMEOUT_MS = Number(process.env.COWORK_HEALTH_TIMEOUT_MS) || 180_000;
const MAX_RESTARTS = 3;

let mainWindow: BrowserWindow | null = null;
let backend: ChildProcess | null = null;
let backendPort = 0;
const backendToken = randomBytes(32).toString('hex');
let backendStatus: BackendStatus = 'starting';
let restarts = 0;
let quitting = false;
let logStream: fs.WriteStream | null = null;

// ---------- startup splash (SPEC §28) ----------
type SplashPhase = 'starting' | 'restarting' | 'ready' | 'error';
type StartupStep = 'launch' | 'boot' | 'imports' | 'data' | 'services' | 'ready';
const launchedAt = Date.now();
const SPLASH_MIN_MS = 700;
let splashWindow: BrowserWindow | null = null;
let splashShownAt = 0;
let splashPhase: SplashPhase = 'starting';
let splashStep: StartupStep = 'launch';
let splashError: string | null = null;
let mainReadyToShow = false;
let splashFinishing = false;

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

function splashSnapshot() {
  return {
    phase: splashPhase,
    step: splashStep,
    elapsedMs: Date.now() - launchedAt,
    attempt: restarts,
    maxAttempts: MAX_RESTARTS,
    version: app.getVersion(),
    error: splashError,
  };
}

function sendSplash(patch: { phase?: SplashPhase; step?: StartupStep; error?: string | null }): void {
  if (patch.phase) splashPhase = patch.phase;
  if (patch.step) splashStep = patch.step;
  if (patch.error !== undefined) splashError = patch.error;
  if (splashWindow && !splashWindow.isDestroyed()) splashWindow.webContents.send('splash-state', splashSnapshot());
}

function createSplash(): void {
  splashWindow = new BrowserWindow({
    width: 440,
    height: 330,
    frame: false,
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: false,
    center: true,
    show: false,
    title: 'Star Desk',
    icon: appIconPath(),
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#212120' : '#ffffff',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  splashWindow.setMenuBarVisibility(false);
  splashWindow.once('ready-to-show', () => {
    splashShownAt = Date.now();
    splashWindow?.show();
  });
  splashWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  splashWindow.webContents.on('will-navigate', (e) => e.preventDefault());
  // closing the splash (Alt+F4) before the app is ready quits, like closing the main window
  splashWindow.on('close', () => {
    if (!splashFinishing && !quitting && !mainWindow?.isVisible()) app.quit();
  });
  splashWindow.on('closed', () => {
    splashWindow = null;
  });
  const devUrl = process.env.VITE_DEV_SERVER_URL;
  if (devUrl) void splashWindow.loadURL(new URL('splash.html', devUrl).toString());
  else void splashWindow.loadFile(path.join(__dirname, '..', 'dist', 'splash.html'));
}

/** Backend ready: show the main window once it has painted, then close the splash. */
function finishSplash(): void {
  sendSplash({ phase: 'ready', step: 'ready', error: null });
  const tryShow = () => {
    if (!mainReadyToShow) return;
    const wait = splashWindow ? Math.max(0, SPLASH_MIN_MS - (Date.now() - splashShownAt)) : 0;
    setTimeout(() => {
      if (!process.argv.includes('--hidden')) mainWindow?.show();
      splashFinishing = true;
      const sw = splashWindow;
      setTimeout(() => sw?.destroy(), 150);
    }, wait);
  };
  if (mainReadyToShow) tryShow();
  else mainWindow?.once('ready-to-show', tryShow);
}

function onBackendLine(line: string): void {
  const m = /^@@startup (boot|imports|data|services)\s*$/.exec(line.trim());
  if (m && splashPhase !== 'ready') sendSplash({ phase: 'starting', step: m[1] as StartupStep });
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
  if (splashPhase !== 'ready') sendSplash({ phase: restarts > 0 ? 'restarting' : 'starting', step: 'launch', error: null });
  try {
    backend = spawn(cmd, args, { cwd, env, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  } catch (err) {
    log(`spawn failed: ${String(err)}`);
    setStatus('crashed');
    return;
  }
  backend.stdout?.on('data', (d: Buffer) => {
    const text = d.toString();
    log(`[backend] ${text.trimEnd()}`);
    for (const line of text.split(/\r?\n/)) onBackendLine(line);
  });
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
      if (splashPhase !== 'ready') sendSplash({ phase: 'restarting' });
      setTimeout(() => void startBackend(), 1000);
    } else if (splashPhase !== 'ready') {
      sendSplash({ phase: 'error', error: `The local engine stopped (exit code ${code ?? signal}). Try again; if it keeps happening, open the log and send it to your IT team.` });
    }
  });

  const ok = await waitForHealth(HEALTH_TIMEOUT_MS);
  if (proc !== backend) return;
  if (ok) {
    setStatus('ready');
    if (splashPhase !== 'ready') finishSplash();
  } else {
    log('backend did not become healthy in time');
    setStatus('crashed');
    if (splashPhase !== 'ready' && backend && backend.exitCode === null)
      sendSplash({ phase: 'error', error: `The local engine did not answer within ${Math.round(HEALTH_TIMEOUT_MS / 1000)} seconds. Try again, or restart the PC if it is very busy.` });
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
    icon: appIconPath(),
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#212120' : '#ffffff',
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
  mainWindow.once('ready-to-show', () => {
    mainReadyToShow = true;
    // while the splash is up, the main window waits for the engine (finishSplash shows it)
    if (!splashWindow && !process.argv.includes('--hidden')) mainWindow?.show();
  });
  // v1.5: closing the window keeps Star Desk in the system tray so schedules keep running
  mainWindow.on('close', (e) => {
    if (quitting || !shouldCloseToTray()) return;
    e.preventDefault();
    mainWindow?.hide();
    if (!prefs.trayNoticeShown) {
      prefs.trayNoticeShown = true;
      savePrefs();
      notify('Star Desk is still running', 'Your schedules keep running in the system tray. Right-click the ★ icon to quit.');
    }
  });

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
  ipcMain.handle('cowork:quitForUpdate', () => {
    quitting = true;
    setTimeout(() => app.quit(), 300);
  });
  ipcMain.handle('cowork:openPath', async (_e, p: string) => {
    if (typeof p === 'string' && p) await shell.openPath(p);
  });
  ipcMain.handle('cowork:getAppInfo', () => ({
    version: app.getVersion(),
    isPackaged: app.isPackaged,
    userDataDir: app.getPath('userData'),
  }));
  ipcMain.handle('splash:ready', () => sendSplash({}));
  ipcMain.handle('splash:action', async (_e, a: string) => {
    if (a === 'quit') app.quit();
    else if (a === 'log') void shell.openPath(path.join(app.getPath('userData'), 'logs', 'electron-backend.log'));
    else if (a === 'retry') {
      restarts = 0;
      sendSplash({ phase: 'starting', step: 'launch', error: null });
      await stopBackend();
      await startBackend();
    }
  });
  ipcMain.handle('cowork:restartBackend', async () => {
    restarts = 0;
    await stopBackend();
    await startBackend();
  });

  // ---- v1.3 Live Office companion ----
  ipcMain.handle('cowork:getDesktopPrefs', () => ({ ...prefs, trayAvailable: !!tray, hasSchedules: schedulerState.has_enabled }));
  ipcMain.handle('cowork:setDesktopPrefs', (_e, patch: Partial<DesktopPrefs>) => {
    const next: DesktopPrefs = { ...prefs };
    if (patch && typeof patch.hotkey === 'string' && patch.hotkey.trim()) next.hotkey = patch.hotkey.trim();
    if (patch && typeof patch.pill === 'boolean') next.pill = patch.pill;
    if (patch && 'closeToTray' in patch && (patch.closeToTray === null || typeof patch.closeToTray === 'boolean'))
      next.closeToTray = patch.closeToTray;
    if (patch && typeof patch.recordHotkey === 'string' && patch.recordHotkey.trim()) next.recordHotkey = patch.recordHotkey.trim();
    if (patch && typeof patch.meetingConsent === 'boolean') next.meetingConsent = patch.meetingConsent;
    const hotkeyError = next.hotkey !== prefs.hotkey ? registerHotkey(next.hotkey) : null;
    if (hotkeyError) next.hotkey = prefs.hotkey; // keep the working one
    const recordHotkeyError = next.recordHotkey !== prefs.recordHotkey ? registerRecordHotkey(next.recordHotkey) : null;
    if (recordHotkeyError) next.recordHotkey = prefs.recordHotkey;
    prefs = next;
    savePrefs();
    updatePillPolling();
    updateTrayMenu();
    return { ...prefs, hotkeyError, recordHotkeyError, trayAvailable: !!tray, hasSchedules: schedulerState.has_enabled };
  });
  // Light / dark theme: the renderer's choice also drives native chrome (title bar, dialogs, scrollbars)
  ipcMain.handle('cowork:setTheme', (_e, pref: string) => {
    nativeTheme.themeSource = pref === 'light' || pref === 'dark' ? pref : 'system';
    const t = pref === 'light' || pref === 'dark' ? pref : 'system';
    if (prefs.theme !== t) {
      prefs.theme = t;
      savePrefs();
    }
    mainWindow?.setBackgroundColor(nativeTheme.shouldUseDarkColors ? '#212120' : '#ffffff');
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
    showMain(typeof threadId === 'string' && threadId ? threadId : null);
  });
  // the renderer changed schedules: re-evaluate close-to-tray and the tray's Pause item
  ipcMain.handle('cowork:schedulesChanged', () => refreshSchedulerState());
  ipcMain.handle('pill:click', () => (meeting.state === 'recording' ? void stopMeeting(true) : toggleQuick()));
  ipcMain.handle('pill:menu', () => showPillMenu());
  // ---- live meeting recorder (SPEC §26.3) ----
  ipcMain.handle('meeting:get', () => meeting);
  ipcMain.handle('meeting:start', () => startMeeting());
  ipcMain.handle('meeting:stop', (_e, summarize?: boolean) => stopMeeting(summarize !== false));
}

// ---------- v1.3 Quick-Prompt bar, global shortcut, floating pill (SPEC §18.4) ----------

interface DesktopPrefs {
  hotkey: string;
  pill: boolean;
  /** v1.5: null = automatic (on while any schedule is enabled) */
  closeToTray: boolean | null;
  trayNoticeShown?: boolean;
  /** SPEC §26.3: global shortcut that starts / stops a meeting recording */
  recordHotkey: string;
  /** the "tell participants before recording" reminder was acknowledged with "Don't show again" */
  meetingConsent?: boolean;
  /** SPEC §28: last theme choice, so the splash and the window paint in the right colours from the first frame */
  theme?: 'system' | 'light' | 'dark';
}
const QUICK_W = 640;
const QUICK_MIN_H = 96;
const QUICK_MAX_H = 460;
const PILL_SIZE = 56;
const PILL_POLL_MS = 4000;
// Ctrl+Alt+R, not Ctrl+Shift+R: browsers use Ctrl+Shift+R for "hard reload" and a global shortcut would steal it
const DEFAULT_RECORD_HOTKEY = 'CommandOrControl+Alt+R';
let prefs: DesktopPrefs = { hotkey: 'CommandOrControl+Shift+Space', pill: false, closeToTray: null, recordHotkey: DEFAULT_RECORD_HOTKEY };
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
    if (typeof raw.closeToTray === 'boolean') prefs.closeToTray = raw.closeToTray;
    if (raw.trayNoticeShown === true) prefs.trayNoticeShown = true;
    if (typeof raw.recordHotkey === 'string' && raw.recordHotkey) prefs.recordHotkey = raw.recordHotkey;
    if (raw.meetingConsent === true) prefs.meetingConsent = true;
    if (raw.theme === 'light' || raw.theme === 'dark' || raw.theme === 'system') prefs.theme = raw.theme;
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
    updateTrayMenu();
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
    } else if (meeting.state !== 'recording') {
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
    if (meeting.state !== 'recording') {
      pillWindow?.destroy();
      pillWindow = null;
    }
  }
}

// ---------- visual control guard (SPEC §42.6): badge + double-Esc kill switch ----------
// While a Visual run is moving the mouse or driving the browser, a small always-on-top badge says so and a global
// Esc hotkey is armed: two presses within 600 ms abort every visual run at once (the backend cancels the chat or
// flow run and closes the visual browser). Esc is only taken over while visual control is active. Playwright and
// the desktop runner never press Esc at the OS level, so a run cannot stop itself by accident.
const BADGE_W = 600;
const BADGE_H = 52;
let visualBadge: BrowserWindow | null = null;
let badgeShown = ''; // the badge page now loaded (avoid reloading it every poll)
let visualArmed = false;
let visualPolling = false;
const escPressed = createDoublePress();

function showVisualBadge(text: string, clickable: boolean): void {
  if (!visualBadge) {
    const d = screen.getPrimaryDisplay().workArea;
    const win = new BrowserWindow({
      width: BADGE_W,
      height: BADGE_H,
      x: Math.round(d.x + (d.width - BADGE_W) / 2),
      y: d.y + 12,
      frame: false,
      transparent: true,
      resizable: false,
      movable: false,
      alwaysOnTop: true,
      skipTaskbar: true,
      focusable: false,
      show: false,
      hasShadow: false,
      title: 'Star Desk visual control',
      webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, javascript: false },
    });
    win.setAlwaysOnTop(true, 'screen-saver');
    // the badge's Stop link: no script runs in the badge, so its click arrives as a navigation we refuse and act on
    win.webContents.on('will-navigate', (e, url) => {
      e.preventDefault();
      if (url.startsWith(STOP_URL)) void abortVisual();
    });
    lockDown(win);
    win.on('closed', () => {
      visualBadge = null;
      badgeShown = '';
    });
    visualBadge = win;
  }
  // desktop runs: clicks go through to the app underneath (see badgeClickable)
  visualBadge.setIgnoreMouseEvents(!clickable);
  const url = badgeUrl(text, false, clickable);
  if (url !== badgeShown) {
    badgeShown = url;
    void visualBadge.loadURL(url);
  }
  if (!visualBadge.isVisible()) visualBadge.showInactive();
}

async function abortVisual(): Promise<void> {
  log('visual control: Esc pressed twice — stopping');
  badgeShown = badgeUrl('', true);
  void visualBadge?.loadURL(badgeShown);
  try {
    await backendFetch('/api/visual/abort', { method: 'POST', body: JSON.stringify({ reason: 'Esc pressed twice' }) });
  } catch (err) {
    log(`visual abort failed: ${String(err)}`);
  }
  void pollVisual();
}

function armVisual(on: boolean): void {
  if (on && !visualArmed) {
    visualArmed = globalShortcut.register('Escape', () => {
      if (escPressed()) void abortVisual();
    });
    if (!visualArmed) log('visual control: could not take the Esc key; use the Stop button');
  } else if (!on && visualArmed) {
    globalShortcut.unregister('Escape');
    visualArmed = false;
  }
}

async function pollVisual(): Promise<void> {
  if (backendStatus !== 'ready' || visualPolling) return;
  visualPolling = true;
  try {
    const r = await backendFetch('/api/visual/state', { signal: AbortSignal.timeout(2000) });
    const st = (await r.json()) as { active?: boolean; badge?: string; sessions?: { kinds?: string[] }[] };
    if (st.active) {
      armVisual(true);
      showVisualBadge(st.badge || 'Star Desk is controlling the mouse — press Esc twice to stop.', badgeClickable(st.sessions));
    } else {
      armVisual(false);
      visualBadge?.hide();
      badgeShown = '';
    }
  } catch {
    /* backend busy — next tick */
  } finally {
    visualPolling = false;
  }
}

// ---------- live meeting recorder (SPEC §26.3) ----------

interface MeetingState {
  state: 'idle' | 'recording' | 'transcribing';
  session_id: string | null;
  started_at: string | null;
  /** wall-clock start in ms (for the renderer's ticking timer) */
  started_ms: number | null;
  error?: string | null;
}
let meeting: MeetingState = { state: 'idle', session_id: null, started_at: null, started_ms: null };
let meetingTimer: NodeJS.Timeout | null = null;
let registeredRecordHotkey: string | null = null;

function broadcastMeeting(): void {
  for (const w of [mainWindow, quickWindow, pillWindow]) {
    if (w && !w.isDestroyed()) w.webContents.send('meeting-state', meeting);
  }
  updateTrayMenu();
}

function setMeeting(next: Partial<MeetingState>): void {
  meeting = { ...meeting, ...next };
  if (meeting.state === 'recording') {
    // the pill is the always-visible recording indicator, even when no Office file is open
    if (!pillWindow) pillWindow = createPillWindow();
    const show = () => {
      pillWindow?.webContents.send('meeting-state', meeting);
      if (pillWindow && !pillWindow.isVisible()) pillWindow.showInactive();
    };
    if (pillWindow.webContents.isLoading()) pillWindow.webContents.once('did-finish-load', show);
    else show();
    // follow the backend: its safety timer may stop a forgotten recording
    if (!meetingTimer) meetingTimer = setInterval(() => void syncMeeting(), 5000);
  } else {
    if (meetingTimer) clearInterval(meetingTimer);
    meetingTimer = null;
    if (!prefs.pill) {
      pillWindow?.destroy();
      pillWindow = null;
    } else void pollOffice();
  }
  broadcastMeeting();
}

async function syncMeeting(): Promise<void> {
  if (backendStatus !== 'ready') return;
  try {
    const st = (await (await backendFetch('/api/meetings/status')).json()) as { state: string; session_id: string | null; last?: { session_id?: string; auto_stopped?: boolean } };
    if (meeting.state === 'recording' && st.state !== 'recording') {
      setMeeting({ state: 'idle', session_id: null, started_at: null, started_ms: null });
      if (st.last?.auto_stopped && st.last.session_id) {
        notify('Recording stopped', 'The meeting reached the maximum recording length. Open Star Desk to make the minutes.');
        void summarizeMeeting(st.last.session_id);
      }
    }
  } catch {
    /* backend busy */
  }
}

async function askConsent(): Promise<boolean> {
  if (prefs.meetingConsent) return true;
  const opts = {
    type: 'info' as const,
    title: 'Record meeting',
    message: 'Tell everyone in the meeting before you record.',
    detail:
      'Star Desk records your microphone and the meeting sound from this PC. The audio stays on this PC and is transcribed here when you stop.',
    buttons: ['Start recording', 'Cancel'],
    defaultId: 0,
    cancelId: 1,
    checkboxLabel: "Don't show this again",
  };
  const r = mainWindow && mainWindow.isVisible() ? await dialog.showMessageBox(mainWindow, opts) : await dialog.showMessageBox(opts);
  if (r.response !== 0) return false;
  if (r.checkboxChecked) {
    prefs.meetingConsent = true;
    savePrefs();
  }
  return true;
}

async function startMeeting(): Promise<MeetingState> {
  if (meeting.state === 'recording') return meeting;
  if (backendStatus !== 'ready') {
    setMeeting({ error: 'Star Desk is still starting. Try again in a moment.' });
    return meeting;
  }
  if (!(await askConsent())) return meeting;
  try {
    const res = await backendFetch('/api/meetings/start', { method: 'POST', body: '{}' });
    const body = (await res.json()) as { session_id?: string; started_at?: string; error?: { message?: string } };
    if (!res.ok || !body.session_id) throw new Error(body.error?.message ?? `HTTP ${res.status}`);
    log(`meeting recording started ${body.session_id}`);
    setMeeting({ state: 'recording', session_id: body.session_id, started_at: body.started_at ?? null, started_ms: Date.now(), error: null });
  } catch (err) {
    log(`meeting start failed: ${String(err)}`);
    setMeeting({ error: String((err as Error).message ?? err) });
    notify('Could not start recording', String((err as Error).message ?? err));
  }
  return meeting;
}

async function stopMeeting(summarize: boolean): Promise<MeetingState> {
  if (meeting.state !== 'recording') return meeting;
  let sid: string | null = meeting.session_id;
  try {
    const res = await backendFetch('/api/meetings/stop', { method: 'POST', body: '{}', signal: AbortSignal.timeout(20000) });
    const body = (await res.json()) as { session_id?: string; error?: { message?: string } };
    if (!res.ok) throw new Error(body.error?.message ?? `HTTP ${res.status}`);
    sid = body.session_id ?? sid;
    log(`meeting recording stopped ${sid}`);
  } catch (err) {
    log(`meeting stop failed: ${String(err)}`);
    notify('Could not stop recording cleanly', String((err as Error).message ?? err));
  }
  setMeeting({ state: 'idle', session_id: null, started_at: null, started_ms: null });
  if (summarize && sid) await summarizeMeeting(sid);
  return meeting;
}

/** Auto-MoM: open the main window and let it run the minutes skill on the recording (SPEC §26.3). */
async function summarizeMeeting(sid: string): Promise<void> {
  showMain();
  const send = () => mainWindow?.webContents.send('meeting-summarize', sid);
  if (mainWindow?.webContents.isLoading()) mainWindow.webContents.once('did-finish-load', send);
  else send();
}

function toggleMeeting(): void {
  if (meeting.state === 'recording') void stopMeeting(true);
  else void startMeeting();
}

function registerRecordHotkey(accel: string): string | null {
  try {
    if (registeredRecordHotkey) globalShortcut.unregister(registeredRecordHotkey);
    const ok = globalShortcut.register(accel, toggleMeeting);
    if (!ok) {
      if (registeredRecordHotkey) globalShortcut.register(registeredRecordHotkey, toggleMeeting);
      return `${accel} is already used by another app. Pick a different shortcut.`;
    }
    registeredRecordHotkey = accel;
    log(`record meeting shortcut: ${accel}`);
    updateTrayMenu();
    return null;
  } catch (err) {
    if (registeredRecordHotkey) globalShortcut.register(registeredRecordHotkey, toggleMeeting);
    return `"${accel}" is not a valid shortcut (${String(err)})`;
  }
}

function accelLabel(a: string | null): string {
  return a ? a.replace('CommandOrControl', 'Ctrl') : '';
}

function showPillMenu(): void {
  const rec = meeting.state === 'recording';
  const menu = Menu.buildFromTemplate([
    rec
      ? { label: 'Stop & Summarize', click: () => void stopMeeting(true) }
      : { label: `Record meeting\t${accelLabel(registeredRecordHotkey)}`, click: () => void startMeeting() },
    ...(rec ? [{ label: 'Stop without minutes', click: () => void stopMeeting(false) }] : []),
    { type: 'separator' as const },
    { label: `Quick-Prompt\t${accelLabel(registeredHotkey)}`, click: () => toggleQuick() },
    { label: 'Open Star Desk', click: () => showMain() },
  ]);
  menu.popup(pillWindow ? { window: pillWindow } : undefined);
}

// ---------- v1.5 system tray, schedules state, desktop notifications (SPEC §20.2/§20.3) ----------

let tray: Tray | null = null;
let schedulerState = { paused: false, has_enabled: false };
let eventsAbort: AbortController | null = null;

function shouldCloseToTray(): boolean {
  if (!tray) return false; // no tray (e.g. a Linux desktop without one): closing quits as before
  if (meeting.state === 'recording') return true; // keep recording in the tray
  return prefs.closeToTray ?? schedulerState.has_enabled;
}

function showMain(threadId?: string | null): void {
  if (!mainWindow) createWindow();
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
  if (threadId) {
    const send = () => mainWindow?.webContents.send('open-thread', threadId);
    if (mainWindow.webContents.isLoading()) mainWindow.webContents.once('did-finish-load', send);
    else send();
  }
}

function notify(title: string, body: string, threadId?: string | null): void {
  try {
    if (!Notification.isSupported()) return;
    const n = new Notification({ title, body, icon: appIconPath() });
    n.on('click', () => showMain(threadId));
    n.show();
  } catch (err) {
    log(`notification failed: ${String(err)}`);
  }
}

async function backendFetch(p: string, init?: RequestInit): Promise<Response> {
  return fetch(`${baseUrl()}${p}`, {
    ...init,
    headers: { 'X-Cowork-Token': backendToken, 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    signal: init?.signal ?? AbortSignal.timeout(5000),
  });
}

async function refreshSchedulerState(): Promise<void> {
  if (backendStatus !== 'ready') return;
  try {
    const r = await backendFetch('/api/schedules/state');
    if (r.ok) {
      const st = (await r.json()) as { paused: boolean; has_enabled: boolean };
      schedulerState = { paused: !!st.paused, has_enabled: !!st.has_enabled };
      updateTrayMenu();
    }
  } catch {
    /* backend busy */
  }
}

async function setSchedulesPaused(paused: boolean): Promise<void> {
  try {
    await backendFetch('/api/schedules/state', { method: 'PUT', body: JSON.stringify({ paused }) });
    mainWindow?.webContents.send('schedules-changed');
  } catch (err) {
    log(`could not change schedule state: ${String(err)}`);
  }
  await refreshSchedulerState();
}

/** A file shipped next to the app (extraResources) when packaged, or in frontend/build in development. */
function resourceIcon(name: string): string {
  return app.isPackaged ? path.join(process.resourcesPath, name) : path.join(__dirname, '..', 'build', name);
}

/** The golden sparkle at 512 px: window icon (Linux/dev; Windows uses the exe's icon.ico) and notifications. */
function appIconPath(): string {
  return resourceIcon('icon.png');
}

/**
 * Tray icon (SPEC §25): tray.png is drawn for 16 px with tray@2x.png (32 px) beside it, which Electron
 * picks up automatically on high-DPI screens. Other platforms scale the large icon.
 */
function trayImage(): Electron.NativeImage {
  if (process.platform === 'win32') {
    const img = nativeImage.createFromPath(resourceIcon('tray.png'));
    if (!img.isEmpty()) return img;
  }
  const img = nativeImage.createFromPath(appIconPath());
  return img.isEmpty() ? img : img.resize({ width: 22, height: 22, quality: 'best' });
}

function updateTrayMenu(): void {
  if (!tray) return;
  const accel = registeredHotkey ? registeredHotkey.replace('CommandOrControl', 'Ctrl').replace(/\+/g, '+') : '';
  tray.setToolTip(schedulerState.paused ? 'Star Desk — schedules paused' : 'Star Desk');
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: 'Open Star Desk', click: () => showMain() },
      { label: accel ? `Quick-Prompt\t${accel}` : 'Quick-Prompt', click: () => toggleQuick() },
      meeting.state === 'recording'
        ? { label: 'Stop recording & Summarize', click: () => void stopMeeting(true) }
        : { label: `Record meeting\t${accelLabel(registeredRecordHotkey)}`, click: () => void startMeeting() },
      { type: 'separator' },
      {
        label: 'Pause Schedules',
        type: 'checkbox',
        checked: schedulerState.paused,
        click: (item) => void setSchedulesPaused(item.checked),
      },
      { type: 'separator' },
      { label: 'Quit Star Desk', click: () => app.quit() },
    ]),
  );
}

function createTray(): void {
  if (process.env.STARDESK_NO_TRAY === '1') return;
  try {
    const img = trayImage();
    if (img.isEmpty()) {
      log('tray icon missing; no tray');
      return;
    }
    tray = new Tray(img);
    tray.on('click', () => showMain());
    tray.on('double-click', () => showMain());
    updateTrayMenu();
    log('tray ready');
  } catch (err) {
    tray = null;
    log(`no system tray: ${String(err)}`);
  }
}

/** Follow the backend's /api/events stream: desktop notifications for Tier 3 pauses and failed runs. */
async function followEvents(): Promise<void> {
  while (!quitting) {
    if (backendStatus !== 'ready') {
      await new Promise((r) => setTimeout(r, 2000));
      continue;
    }
    eventsAbort = new AbortController();
    try {
      const res = await fetch(`${baseUrl()}/api/events`, {
        headers: { 'X-Cowork-Token': backendToken, Accept: 'text/event-stream' },
        signal: eventsAbort.signal,
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n');
        let i: number;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i);
          buf = buf.slice(i + 2);
          let event = 'message';
          const data: string[] = [];
          for (const line of chunk.split('\n')) {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
          }
          if (event !== 'notification' || !data.length) continue;
          try {
            const n = JSON.parse(data.join('\n')) as { title?: string; body?: string; thread_id?: string | null };
            notify(n.title || 'Star Desk', n.body || '', n.thread_id);
            void refreshSchedulerState();
          } catch {
            /* malformed event */
          }
        }
      }
    } catch (err) {
      if (quitting) return;
      log(`events stream: ${String(err)}`);
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
}

// ---------- lifecycle ----------

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (splashWindow && !splashWindow.isDestroyed()) splashWindow.focus();
    else showMain();
  });

  app.whenReady().then(async () => {
    openLog();
    registerIpc();
    loadPrefs();
    if (prefs.theme) nativeTheme.themeSource = prefs.theme;
    // the splash paints first; it is skipped for the hidden autostart (SPEC §28)
    if (!process.argv.includes('--hidden')) createSplash();
    createWindow();
    const err = registerHotkey(prefs.hotkey);
    if (err) log(`quick prompt shortcut not registered: ${err}`);
    const recErr = registerRecordHotkey(prefs.recordHotkey);
    if (recErr) log(`record meeting shortcut not registered: ${recErr}`);
    updatePillPolling();
    createTray();
    await startBackend();
    await refreshSchedulerState();
    setInterval(() => void refreshSchedulerState(), 30_000);
    setInterval(() => void pollVisual(), VISUAL_POLL_MS);
    void followEvents();
  });

  app.on('will-quit', () => globalShortcut.unregisterAll());

  app.on('before-quit', (e) => {
    if (quitting) return;
    quitting = true;
    e.preventDefault();
    eventsAbort?.abort();
    tray?.destroy();
    tray = null;
    // finish a running recording so its audio files are complete before the backend stops
    const flush = meeting.state === 'recording'
      ? backendFetch('/api/meetings/stop', { method: 'POST', body: '{}', signal: AbortSignal.timeout(8000) }).catch(() => undefined)
      : Promise.resolve();
    void flush.then(() => stopBackend()).finally(() => {
      setStatus('stopped');
      logStream?.end();
      app.exit(0);
    });
  });

  // the quick bar / pill are helper windows: closing the main window quits the app
  app.on('window-all-closed', () => app.quit());
}
