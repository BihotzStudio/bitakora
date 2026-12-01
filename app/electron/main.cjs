const { app, BrowserWindow, Tray, Menu, nativeImage, nativeTheme, ipcMain, shell, dialog, systemPreferences } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');

const isDev = process.env.VITE_DEV === '1';
const IS_MAC = process.platform === 'darwin';
// The Windows startup shortcut passes --hidden: start in the tray, just listening for meetings. On a Mac the login
// item can't pass arguments: it starts hidden when macOS says it opened it at login (set once the app is ready).
let startHidden = process.argv.includes('--hidden');
let win = null;
let tray = null;
let backend = null;
let quitting = false;

// The app was called "Notas": installs from then keep their profile folder (window state, local preferences).
// BITAKORA_PROFILE (with APPDATA/LOCALAPPDATA pointing elsewhere) runs a clean install next to the real one, for testing.
const legacyProfile = path.join(app.getPath('appData'), 'Notas');
app.setPath('userData', process.env.BITAKORA_PROFILE
  || (fs.existsSync(legacyProfile) ? legacyProfile : path.join(app.getPath('appData'), 'Bitakora', 'electron')));
// A second launch (shortcut clicked again) only brings the running window forward: it must not start
// another backend, which would fail on the port and replace the API token file.
const isPrimary = app.requestSingleInstanceLock();
if (!isPrimary) app.quit();
const APP_ID = 'com.bitakora.app';
app.setAppUserModelId(APP_ID);

const setup = require('./setup.cjs');

// The backend only answers requests carrying this token (new on every launch), so web pages open in a browser
// cannot read meetings from 127.0.0.1. The renderer gets it through the preload.
const API = 'http://127.0.0.1:8765';
const API_TOKEN = require('crypto').randomBytes(32).toString('base64url');
const apiFetch = (p, opts = {}) => fetch(`${API}${p}`, { ...opts, headers: { ...(opts.headers || {}), 'X-Bitakora-Token': API_TOKEN } });
ipcMain.on('api-token', (e) => { e.returnValue = API_TOKEN; });

/**
 * A backend left running by a previous Bitakora that was killed (crash, Task Manager) still holds the port with
 * an old token: the new one could not start and the app would wait forever. Only Bitakora's own server.py,
 * started from this backend folder, is stopped.
 */
function stopStaleBackends() {
  if (process.platform !== 'win32') {
    stopStaleBackendsPosix();
    return;
  }
  const dir = setup.backendDir().replace(/'/g, "''");
  const script = "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*server.py*' "
    + `-and ($_.CommandLine -like '*${dir}*' -or (Split-Path $_.ExecutablePath -Parent) -like '*Bitakora*' -or $_.CommandLine -like '*meeting-notes*') } `
    + '| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }';
  try {
    require('child_process').execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script],
      { windowsHide: true, timeout: 15000 });
  } catch { /* nothing to stop, or PowerShell unavailable */ }
}

/** macOS: the same, from the process list (python running server.py from this backend or a Bitakora folder). */
function stopStaleBackendsPosix() {
  const dir = setup.backendDir();
  let out = '';
  try {
    out = require('child_process').execFileSync('/bin/ps', ['-axww', '-o', 'pid=,command='], { encoding: 'utf-8', timeout: 10000 });
  } catch { return; }
  for (const line of out.split('\n')) {
    const m = /^\s*(\d+)\s+(.*)$/.exec(line);
    if (!m || Number(m[1]) === process.pid) continue;
    const cmd = m[2];
    if (/python/i.test(cmd) && cmd.includes('server.py')
      && (cmd.includes(dir) || /bitakora|meeting-notes/i.test(cmd))) {
      try { process.kill(Number(m[1]), 'SIGKILL'); } catch { /* already gone */ }
    }
  }
}

let backendLog = null;
let backendRestarts = [];

function logBackend(line) {
  if (!backendLog) {
    // Also keep a log file: the app usually runs from a shortcut, with no console to read errors from.
    const logPath = path.join(setup.DATA_DIR, 'backend.log');
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    if (fs.existsSync(logPath) && fs.statSync(logPath).size > 5 * 1024 * 1024) fs.renameSync(logPath, `${logPath}.1`);
    backendLog = fs.createWriteStream(logPath, { flags: 'a' });
    backendLog.on('error', () => {});
  }
  backendLog.write(line);
}

function backendFailed(message) {
  logBackend(`${new Date().toISOString().slice(11, 19)} ${message}\n`);
  win?.webContents.send('backend-down', message);
}

function startBackend(isRestart = false) {
  const root = setup.backendDir();
  const py = setup.pythonPath();
  if (!fs.existsSync(py)) {
    backendFailed(`Falta Python en ${py}. Reinstala Bitakora.`);
    return;
  }
  if (!isRestart) stopStaleBackends();
  logBackend(`\n=== ${new Date().toISOString()} backend start\n`);
  backend = spawn(py, ['server.py'], {
    cwd: root,
    windowsHide: true,
    env: {
      ...process.env, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8', BITAKORA_TOKEN: API_TOKEN,
      ...(IS_MAC ? { BITAKORA_AUDIOTAP: setup.audiotapPath() } : {}),
    },
  });
  const tee = (stream) => (d) => {
    stream.write(`[py] ${d}`);
    logBackend(`${new Date().toISOString().slice(11, 19)} ${d}`);
  };
  backend.stdout.on('data', tee(process.stdout));
  backend.stderr.on('data', tee(process.stderr));
  // E.g. an antivirus blocking python.exe: report it instead of crashing the app.
  backend.on('error', (e) => backendFailed(`No se pudo arrancar el motor local: ${e.message}`));
  backend.on('exit', (code) => {
    backend = null;
    if (quitting) return;
    // A crash restarts it (at most 3 times in 2 minutes, so a broken install doesn't loop forever).
    const now = Date.now();
    backendRestarts = [...backendRestarts.filter((t) => now - t < 120000), now];
    if (backendRestarts.length <= 3) {
      logBackend(`backend terminó (código ${code}): reiniciando\n`);
      setTimeout(() => { if (!quitting) startBackend(true); }, 2000);
    } else {
      backendFailed(`El motor local se ha detenido varias veces (código ${code}). Mira backend.log en ${setup.DATA_DIR}.`);
    }
  });
}

// Logo files generated by app/assets/make-icons.ps1 from icon.svg.
const ASSETS = path.join(__dirname, '..', 'assets');
const appIcon = () => nativeImage.createFromPath(path.join(ASSETS, process.platform === 'win32' ? 'icon.ico' : 'icon.png'));
// Windows: the .ico, so the tray gets the 16 px drawing instead of a blurry 32 px PNG scaled down.
// macOS: a template image (black + alpha, with an @2x), which the menu bar tints for light and dark mode.
function trayIcon() {
  if (IS_MAC) {
    const img = nativeImage.createFromPath(path.join(ASSETS, 'trayTemplate.png'));
    img.setTemplateImage(true);
    return img;
  }
  return nativeImage.createFromPath(path.join(ASSETS, process.platform === 'win32' ? 'icon.ico' : 'tray.png'));
}

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
}

// Window buttons drawn over the page: same colors as the app background in light and dark mode.
function titleBarColors() {
  return nativeTheme.shouldUseDarkColors
    ? { color: '#262626', symbolColor: '#d0d0d0', height: 42 }
    : { color: '#fbfaf7', symbolColor: '#55524b', height: 42 };
}

nativeTheme.on('updated', () => {
  if (win) {
    if (!IS_MAC) win.setTitleBarOverlay(titleBarColors());
    win.setBackgroundColor(nativeTheme.shouldUseDarkColors ? '#262626' : '#fbfaf7');
  }
});

function createWindow() {
  win = new BrowserWindow({
    width: 1240,
    height: 820,
    minWidth: 820,
    minHeight: 560,
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#262626' : '#fbfaf7',
    // Windows: the page is drawn under the title bar with the window buttons on the right. macOS: the traffic
    // lights over the sidebar's top bar (styles.css leaves room for them under html.platform-darwin).
    ...(IS_MAC
      ? { titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 14, y: 14 } }
      : { titleBarStyle: 'hidden', titleBarOverlay: titleBarColors() }),
    icon: appIcon(),
    show: !startHidden,
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, sandbox: true },
  });
  if (isDev) win.loadURL('http://localhost:5173');
  else win.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));

  // Closing hides to the tray so meeting detection keeps running.
  win.on('close', (e) => {
    if (!quitting) {
      e.preventDefault();
      win.hide();
    }
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    openSafe(url);
    return { action: 'deny' };
  });
  // The page never navigates away from the app (a link in the notes opens in the browser instead).
  win.webContents.on('will-navigate', (e, url) => {
    if (url !== win.webContents.getURL()) { e.preventDefault(); openSafe(url); }
  });
}

// Links from the notes, chat or calendar open outside the app, but only web, mail and Obsidian links:
// never file:// or other protocol handlers a crafted note could abuse.
const SAFE_PROTOCOLS = new Set(['https:', 'http:', 'mailto:', 'obsidian:']);
function openSafe(url) {
  try {
    if (SAFE_PROTOCOLS.has(new URL(url).protocol)) return shell.openExternal(url);
  } catch { /* not a URL */ }
  return Promise.resolve();
}

// ---------- floating button: start/stop transcribing while a call is going on ----------
const WIDGET_W = 96;
const WIDGET_H = 56;
const widgetPosFile = () => path.join(app.getPath('userData'), 'widget.json');
let widget = null;
let widgetState = {};
let widgetPending = null; // 'start' | 'stop' until the backend reports the change
let floatingEnabled = true;

function widgetPosition() {
  try {
    const p = JSON.parse(fs.readFileSync(widgetPosFile(), 'utf-8'));
    const { screen } = require('electron');
    const area = screen.getDisplayMatching({ x: p.x, y: p.y, width: WIDGET_W, height: WIDGET_H }).workArea;
    if (p.x >= area.x && p.y >= area.y && p.x + WIDGET_W <= area.x + area.width && p.y + WIDGET_H <= area.y + area.height) return p;
  } catch { /* first time, or the screen it was on is gone */ }
  const { screen } = require('electron');
  const area = screen.getPrimaryDisplay().workArea;
  return { x: area.x + area.width - WIDGET_W - 16, y: area.y + area.height - WIDGET_H - 16 };
}

function createWidget() {
  const pos = widgetPosition();
  widget = new BrowserWindow({
    ...pos, width: WIDGET_W, height: WIDGET_H, frame: false, transparent: true, resizable: false,
    maximizable: false, minimizable: false, fullscreenable: false, skipTaskbar: true, show: false,
    alwaysOnTop: true, title: 'Bitakora', // shown with showInactive(): it doesn't take the focus from the call
    webPreferences: { preload: path.join(__dirname, 'widget-preload.cjs'), contextIsolation: true, sandbox: true },
  });
  widget.setAlwaysOnTop(true, 'floating');
  // macOS: also over a call in full screen (its own Space) and on every desktop.
  if (IS_MAC) widget.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  widget.loadFile(path.join(__dirname, 'widget.html'));
  widget.webContents.on('did-finish-load', () => sendWidgetState());
  widget.on('moved', () => {
    const [x, y] = widget.getPosition();
    fs.writeFile(widgetPosFile(), JSON.stringify({ x, y }), () => {});
  });
  widget.on('closed', () => { widget = null; });
}

function sendWidgetState() {
  if (widget) widget.webContents.send('widget-state', { ...widgetState, pending: widgetPending });
}

async function pollWidget() {
  let h;
  try {
    h = await (await apiFetch('/health', { signal: AbortSignal.timeout(2000) })).json();
  } catch {
    h = null; // backend starting or gone
  }
  const recording = !!h?.recording;
  const call = h?.call || null;
  if (widgetPending === 'start' && recording) widgetPending = null;
  if (widgetPending === 'stop' && !recording) widgetPending = null;
  widgetState = { call, recording, since: h?.recording_since || null };
  const wanted = floatingEnabled && !!h && (call || recording || widgetPending);
  if (wanted) {
    if (!widget) createWidget();
    sendWidgetState();
    if (!widget.isVisible()) widget.showInactive();
  } else if (widget && widget.isVisible()) {
    widget.hide();
  }
}

// Every 2 s; every second while a start/stop is waiting for the backend, so the button comes back sooner.
function scheduleWidgetPoll() {
  setTimeout(() => pollWidget().finally(scheduleWidgetPoll), widgetPending ? 1000 : 2000);
}

async function refreshWidgetSetting() {
  try {
    const s = await (await apiFetch('/settings', { signal: AbortSignal.timeout(2000) })).json();
    floatingEnabled = s.floating_button !== false;
    stopOnSleep = s.stop_on_sleep !== false;
  } catch { /* keep the last value */ }
}

// Going to sleep ends the meeting (like Granola): the audio devices stop anyway and the notes get written.
let stopOnSleep = true;
async function onSuspend() {
  if (!stopOnSleep) return;
  try {
    const h = await (await apiFetch('/health', { signal: AbortSignal.timeout(1500) })).json();
    if (h.recording) await apiFetch('/record/stop?source=suspend', { method: 'POST', signal: AbortSignal.timeout(1500) });
  } catch { /* backend not reachable */ }
}

let widgetActionId = 0;
ipcMain.handle('widget-action', async (_e, action) => {
  const id = ++widgetActionId;
  if (action === 'start' && win) {
    // The main window creates the meeting (title from the calendar event or the call window) and starts.
    widgetPending = 'start';
    win.webContents.send('take-notes', widgetState.call || {});
  } else if (action === 'stop') {
    widgetPending = 'stop';
    try {
      await apiFetch('/record/stop?source=widget', { method: 'POST' });
    } catch {
      widgetPending = null;
    }
  }
  sendWidgetState();
  // Give up on a start/stop the backend never confirmed, so the button doesn't stay disabled.
  // Only for this action: a later click has its own timer.
  setTimeout(() => { if (widgetPending && widgetActionId === id) { widgetPending = null; sendWidgetState(); } }, 30000);
});

// Quitting kills the backend: warn if it is recording or still writing notes.
async function confirmQuit() {
  let state = {};
  try {
    state = await (await apiFetch('/health', { signal: AbortSignal.timeout(2000) })).json();
  } catch { /* backend not running */ }
  const reason = state.recording ? 'Hay una reunión grabándose: se detendrá la grabación.'
    : state.busy ? 'Se están generando la transcripción final o las notas. Se terminarán la próxima vez que abras la app.' : null;
  if (reason) {
    const choice = dialog.showMessageBoxSync({
      type: 'warning', buttons: ['Salir igualmente', 'Cancelar'], defaultId: 1, cancelId: 1,
      title: 'Bitakora', message: '¿Salir de Bitakora?', detail: reason,
    });
    if (choice !== 0) return;
  }
  quitting = true;
  app.quit();
}

app.on('second-instance', showWindow);
// macOS: clicking the Dock icon with no window showing brings the hidden window back.
app.on('activate', () => { if (appStarted) showWindow(); });

/** macOS menu bar: without an Edit menu, Cmd+C / Cmd+V / Cmd+Z do nothing in text fields. Cmd+Q asks first,
 * like the tray's Salir, when a meeting is recording. */
function setMacMenu() {
  if (!IS_MAC) return;
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    {
      label: app.name,
      submenu: [
        { role: 'about', label: 'Acerca de Bitakora' },
        { type: 'separator' },
        { role: 'hide', label: 'Ocultar Bitakora' },
        { role: 'hideOthers', label: 'Ocultar otros' },
        { role: 'unhide', label: 'Mostrar todo' },
        { type: 'separator' },
        { label: 'Salir de Bitakora', accelerator: 'Cmd+Q', click: confirmQuit },
      ],
    },
    {
      label: 'Edición',
      submenu: [
        { role: 'undo', label: 'Deshacer' }, { role: 'redo', label: 'Rehacer' }, { type: 'separator' },
        { role: 'cut', label: 'Cortar' }, { role: 'copy', label: 'Copiar' }, { role: 'paste', label: 'Pegar' },
        { role: 'pasteAndMatchStyle', label: 'Pegar sin formato' }, { role: 'selectAll', label: 'Seleccionar todo' },
      ],
    },
    {
      label: 'Ventana',
      submenu: [
        { role: 'minimize', label: 'Minimizar' }, { role: 'zoom', label: 'Zoom' },
        { label: 'Cerrar ventana', accelerator: 'Cmd+W', click: () => BrowserWindow.getFocusedWindow()?.close() },
        ...(isDev ? [{ type: 'separator' }, { role: 'reload' }, { role: 'toggleDevTools' }] : []),
      ],
    },
  ]));
}

/**
 * macOS privacy permissions, for Bitakora (the backend and its audio helper run on its behalf):
 * - Micrófono: asked here, so the system prompt names Bitakora and appears before the first meeting.
 * - Grabación de pantalla y audio del sistema: needed for what the others say. There is no API to ask for it:
 *   macOS asks the first time the audio helper starts. Until it is granted, only the microphone is transcribed,
 *   so the first run explains it once and offers to open the settings.
 */
async function macPermissions() {
  if (!IS_MAC) return;
  try {
    if (systemPreferences.getMediaAccessStatus('microphone') !== 'granted') await systemPreferences.askForMediaAccess('microphone');
  } catch { /* older macOS */ }
  const flag = path.join(app.getPath('userData'), 'screen-permission-explained');
  if (fs.existsSync(flag) || systemPreferences.getMediaAccessStatus('screen') === 'granted') return;
  fs.writeFileSync(flag, new Date().toISOString());
  const choice = await dialog.showMessageBox({
    type: 'info', buttons: ['Abrir Ajustes', 'Más tarde'], defaultId: 0, cancelId: 1, title: 'Bitakora',
    message: 'Permiso para oír a los demás',
    detail: 'Para transcribir lo que dicen los demás en una llamada, Bitakora necesita el permiso «Grabación de pantalla '
      + 'y audio del sistema» (solo usa el audio; nada sale de tu Mac). macOS lo pedirá en la primera reunión, o puedes '
      + 'activarlo ya en Ajustes del Sistema > Privacidad y seguridad. Sin él, solo se transcribe tu micrófono.',
  });
  if (choice.response === 0) shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture');
}

// ---------- first run: install the backend, Ollama and the models ----------
let setupWin = null;

function createSetupWindow(mode = 'setup') {
  setupWin = new BrowserWindow({
    // Tall enough for the whole form; on small screens only the form scrolls (vertically).
    width: 660, height: mode === 'update' ? 360 : Math.min(820, require('electron').screen.getPrimaryDisplay().workAreaSize.height - 60),
    useContentSize: true, resizable: false, maximizable: false,
    title: 'Bitakora', icon: appIcon(),
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#262626' : '#fbfaf7', autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, 'setup-preload.cjs'), contextIsolation: true, sandbox: true },
  });
  setupWin.loadFile(path.join(__dirname, 'setup.html'), { query: { mode, version: app.getVersion() } });
  // Closing it mid-install stops the installers it started (pip, Ollama setup) along with the app.
  setupWin.on('closed', () => { setupWin = null; if (!quitting && !win) { setup.stopChildren(); app.quit(); } });
}

// Setup handlers only answer the setup window (the main window never needs them).
const fromSetup = (e) => !!setupWin && e.sender === setupWin.webContents;
let appStarted = false;

ipcMain.handle('setup-defaults', (e) => (fromSetup(e) ? setup.defaults() : null));
ipcMain.handle('setup-pick-folder', async (_e, current) => {
  const r = await dialog.showOpenDialog(setupWin, { defaultPath: current, properties: ['openDirectory', 'createDirectory'] });
  return r.canceled ? null : r.filePaths[0];
});
ipcMain.handle('setup-start', async (e, choices) => {
  if (!fromSetup(e)) return { ok: false, error: 'No permitido' };
  const send = (ch, data) => setupWin?.webContents.send(ch, data);
  try {
    await setup.runSetup(choices, (label, pct) => send('setup-step', { label, pct }), (n) => send('setup-phase', n));
    startApp(true);
    setupWin?.destroy();
    return { ok: true };
  } catch (e) {
    return { ok: false, error: e.message, log: path.join(setup.DATA_DIR, 'setup.log') };
  }
});

function startApp(show = false) {
  if (appStarted) return;
  appStarted = true;
  // macOS: nothing starts Ollama at login (the Windows installer does): start it if it isn't running.
  if (IS_MAC) setup.startOllama().catch(() => {});
  startBackend();
  createWindow();
  if (show) showWindow();
  if (!startHidden || show) macPermissions();
  tray = new Tray(trayIcon());
  tray.setToolTip('Bitakora — detección de reuniones activa');
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Abrir Bitakora', click: showWindow },
    { type: 'separator' },
    { label: 'Salir', click: confirmQuit },
  ]));
  tray.on('click', showWindow);
  refreshWidgetSetting();
  setInterval(refreshWidgetSetting, 15000);
  scheduleWidgetPoll();
  require('electron').powerMonitor.on('suspend', onSuspend);
}

// After an update that changed the backend's requirements: install them before starting the backend.
ipcMain.handle('update-run', async (e) => {
  if (!fromSetup(e)) return { ok: false, error: 'No permitido' };
  try {
    await setup.updatePackages((label, pct) => setupWin?.webContents.send('setup-step', { label, pct }));
    startApp(!startHidden);
    setupWin?.destroy();
    return { ok: true };
  } catch (e) {
    return { ok: false, error: e.message, log: path.join(setup.DATA_DIR, 'setup.log') };
  }
});
// Offline after an update (e.g. at login before Wi-Fi): open with the packages already installed and
// try again on the next start.
ipcMain.handle('update-skip', (e) => {
  if (!fromSetup(e)) return { ok: false };
  startApp(!startHidden);
  setupWin?.destroy();
  return { ok: true };
});

// ---------- automatic updates (GitHub Releases, installer builds only) ----------
let updateReady = null;

/**
 * macOS only installs an update signed with the same Developer ID: an ad-hoc build (released without Apple's
 * certificate) would download every new version and then fail. Those are updated by hand from the releases page.
 */
let macSignedCache = null;
function macUpdatable() {
  if (!IS_MAC) return Promise.resolve(true);
  if (!macSignedCache) {
    const bundle = path.resolve(process.execPath, '..', '..', '..');
    macSignedCache = new Promise((resolve) => {
      require('child_process').execFile('/usr/bin/codesign', ['-dv', '--verbose=2', bundle], { timeout: 10000 },
        (_err, stdout, stderr) => resolve(/Authority=Developer ID Application/.test(`${stdout}${stderr}`)));
    });
  }
  return macSignedCache;
}

async function checkForUpdates() {
  let s = {};
  try { s = JSON.parse(fs.readFileSync(path.join(setup.DATA_DIR, 'settings.json'), 'utf-8')); } catch { /* defaults */ }
  if (s.auto_update === false) return;
  if (!(await macUpdatable())) return;
  autoUpdater().checkForUpdates().catch((e) => console.error('update check failed:', e.message));
}

let _updater = null;
function autoUpdater() {
  if (_updater) return _updater;
  _updater = require('electron-updater').autoUpdater;
  _updater.autoDownload = true;
  _updater.autoInstallOnAppQuit = true; // downloaded in the background, installed the next time the app closes
  // A failed check or download (offline) is retried at the next check; never an error dialog.
  _updater.on('error', (e) => console.error('update error:', e?.message || e));
  _updater.on('update-downloaded', (info) => {
    updateReady = info.version;
    win?.webContents.send('update-ready', info.version);
  });
  return _updater;
}

ipcMain.handle('update-state', () => updateReady);
ipcMain.handle('update-install', async () => {
  // Never in the middle of a recording or while the notes are being written.
  try {
    const h = await (await apiFetch('/health', { signal: AbortSignal.timeout(2000) })).json();
    if (h.recording || h.busy) return { ok: false, reason: h.recording ? 'Hay una reunión grabándose.' : 'Se están escribiendo unas notas.' };
  } catch { /* backend down: safe to restart */ }
  quitting = true;
  autoUpdater().quitAndInstall(true, true);
  return { ok: true };
});

// Run from source, Electron adds a Start Menu shortcut "Electron.lnk" for its notifications, with this app's ID
// and Electron's logo; the taskbar takes the icon from it. Give it Bitakora's (installed builds use Bitakora.exe).
function fixDevShortcutIcon() {
  if (process.platform !== 'win32' || app.isPackaged) return;
  const lnk = path.join(app.getPath('appData'), 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'Electron.lnk');
  const icon = path.join(ASSETS, 'icon.ico');
  try {
    const s = shell.readShortcutLink(lnk);
    if (s.appUserModelId === APP_ID && s.icon !== icon) shell.writeShortcutLink(lnk, 'update', { icon, iconIndex: 0 });
  } catch { /* not created yet */ }
}

app.whenReady().then(() => {
  if (!isPrimary) return;
  if (IS_MAC) {
    try { startHidden ||= app.getLoginItemSettings().wasOpenedAtLogin; } catch { /* not available */ }
    setMacMenu();
    // Run from source the Dock shows Electron's logo.
    if (!app.isPackaged) app.dock?.setIcon(appIcon());
  }
  fixDevShortcutIcon();
  setTimeout(fixDevShortcutIcon, 60 * 1000);  // in case this run's first notification creates it
  if (setup.needsSetup()) createSetupWindow();
  else if (setup.packagesOutdated()) {
    createSetupWindow('update');
  } else startApp();
  if (app.isPackaged) {
    setTimeout(checkForUpdates, 30 * 1000);
    setInterval(checkForUpdates, 6 * 3600 * 1000);
  }
});

ipcMain.handle('focus', () => showWindow());
ipcMain.handle('open-external', (_e, url) => openSafe(url));

app.on('before-quit', () => {
  quitting = true;
  if (backend) backend.kill();
});
app.on('window-all-closed', () => {});
