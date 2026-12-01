// First-run setup: everything Bitakora needs, downloaded and installed for the current user (no admin rights).
// Windows and macOS.
//   1. uv (Astral) -> a private Python 3.12 + the backend's packages (CUDA ones only with an NVIDIA GPU)
//   2. Ollama (if missing) + the language models that fit this computer
//   3. Whisper and voice-separation models, the notes folder and the first settings
const { app, net } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { spawn, execFile } = require('child_process');

const IS_MAC = process.platform === 'darwin';
const UV_RELEASES = 'https://github.com/astral-sh/uv/releases/latest/download';
const UV_URL = IS_MAC
  ? `${UV_RELEASES}/uv-${process.arch === 'arm64' ? 'aarch64' : 'x86_64'}-apple-darwin.tar.gz`
  : `${UV_RELEASES}/uv-x86_64-pc-windows-msvc.zip`;
const OLLAMA_URL = IS_MAC ? 'https://ollama.com/download/Ollama-darwin.zip' : 'https://ollama.com/download/OllamaSetup.exe';
const OLLAMA_API = 'http://127.0.0.1:11434';
const EMBED_MODEL = 'bge-m3';

// macOS: ~/Library/Application Support (the backend's config.py uses the same folder).
const roaming = (!IS_MAC && process.env.APPDATA) || app.getPath('appData');
const local = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
// Installs from before the rename keep their data in "MeetingNotes".
const DATA_DIR = fs.existsSync(path.join(roaming, 'MeetingNotes', 'meetings.db'))
  ? path.join(roaming, 'MeetingNotes') : path.join(roaming, 'Bitakora');
const RUNTIME_DIR = IS_MAC ? path.join(DATA_DIR, 'runtime') : path.join(local, 'Bitakora');
const SETUP_LOG = path.join(DATA_DIR, 'setup.log');

const backendDir = () => (app.isPackaged
  ? path.join(process.resourcesPath, 'backend')
  : path.join(__dirname, '..', '..', 'backend'));

/** The Python inside a virtual environment folder. */
const venvPython = (dir) => (IS_MAC ? path.join(dir, 'bin', 'python') : path.join(dir, 'Scripts', 'python.exe'));
const RUNTIME_PYTHON = venvPython(path.join(RUNTIME_DIR, 'python'));

/** The backend's Python: a developer's backend/.venv, else the one this setup creates. */
function pythonPath() {
  const dev = venvPython(path.join(backendDir(), '.venv'));
  if (!app.isPackaged && fs.existsSync(dev)) return dev;
  return RUNTIME_PYTHON;
}

/** macOS: the system audio helper (app/native/mac), packaged next to the backend. */
function audiotapPath() {
  if (!IS_MAC) return null;
  return app.isPackaged
    ? path.join(process.resourcesPath, 'bin', 'bitakora-audiotap')
    : path.join(__dirname, '..', 'native', 'mac', 'build', 'bitakora-audiotap');
}

function readSettings() {
  try { return JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'settings.json'), 'utf-8')); } catch { return {}; }
}

/** Setup is needed when there is no Python for the backend, or a first install never finished. */
function needsSetup() {
  if (!fs.existsSync(pythonPath())) return true;
  const existingData = fs.existsSync(path.join(DATA_DIR, 'meetings.db'));
  return !existingData && !readSettings().setup_done;
}

function log(line) {
  fs.mkdirSync(DATA_DIR, { recursive: true });
  fs.appendFileSync(SETUP_LOG, `${new Date().toISOString()} ${line}\n`);
}

const children = new Set(); // installers running now: stopped if the setup window is closed

/** Stops whatever the setup started (closing the window mid-install must not leave pip or Ollama running). */
function stopChildren() {
  for (const p of children) { try { p.kill(); } catch { /* already gone */ } }
  children.clear();
}

/** Runs a program; each stdout/stderr line goes to onLine. Rejects with the last lines on a non-zero exit. */
function run(cmd, args, { cwd, onLine, env } = {}) {
  return new Promise((resolve, reject) => {
    log(`$ ${cmd} ${args.join(' ')}`);
    const p = spawn(cmd, args, {
      cwd, windowsHide: true, env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1', ...env },
    });
    children.add(p);
    p.on('close', () => children.delete(p));
    const tail = [];
    const feed = (d) => d.toString().split(/\r?\n|\r/).filter(Boolean).forEach((l) => {
      log(l);
      tail.push(l);
      if (tail.length > 15) tail.shift();
      onLine?.(l);
    });
    p.stdout.on('data', feed);
    p.stderr.on('data', feed);
    p.on('error', reject);
    p.on('exit', (code) => (code === 0 ? resolve() : reject(new Error(`${path.basename(cmd)} terminó con código ${code}:\n${tail.join('\n')}`))));
  });
}

/**
 * Downloads with Chromium's network stack (net.fetch), which follows the Windows proxy settings: Node's own
 * fetch ignores them and failed on corporate networks. A full disk rejects instead of hanging.
 */
async function download(url, dest, onPct) {
  let res;
  try {
    res = await net.fetch(url, { redirect: 'follow' });
  } catch (e) {
    throw new Error(`Sin conexión para descargar ${url}: ${e.message}`);
  }
  if (!res.ok) throw new Error(`No se pudo descargar ${url} (${res.status})`);
  const total = Number(res.headers.get('content-length')) || 0;
  const tmp = `${dest}.part`;
  const out = fs.createWriteStream(tmp);
  const failed = new Promise((_, reject) => out.on('error', reject));
  failed.catch(() => {});
  let done = 0;
  try {
    for await (const chunk of res.body) {
      if (!out.write(chunk)) await Promise.race([new Promise((r) => out.once('drain', r)), failed]);
      done += chunk.length;
      if (total) onPct?.(Math.round((done * 100) / total));
    }
    await Promise.race([new Promise((r) => out.end(r)), failed]);
  } catch (e) {
    out.destroy();
    fs.rmSync(tmp, { force: true });
    throw new Error(e.code === 'ENOSPC' ? 'No queda espacio en el disco.' : `Error al descargar ${url}: ${e.message}`);
  }
  fs.renameSync(tmp, dest);
}

async function ensureUv(step) {
  const uv = path.join(RUNTIME_DIR, 'uv', IS_MAC ? 'uv' : 'uv.exe');
  if (fs.existsSync(uv)) return uv;
  fs.mkdirSync(path.dirname(uv), { recursive: true });
  const archive = path.join(RUNTIME_DIR, IS_MAC ? 'uv.tar.gz' : 'uv.zip');
  await download(UV_URL, archive, (p) => step('Descargando el instalador de Python (uv)', p));
  if (IS_MAC) {
    // The archive holds uv-<arch>-apple-darwin/uv.
    await run('/usr/bin/tar', ['-xzf', archive, '-C', path.dirname(uv), '--strip-components', '1']);
  } else {
    await run(path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'tar.exe'), ['-xf', archive, '-C', path.dirname(uv)]);
  }
  fs.rmSync(archive, { force: true });
  if (!fs.existsSync(uv)) throw new Error(`No se encontró ${path.basename(uv)} tras descomprimirlo`);
  return uv;
}

async function ollamaUp() {
  try { return (await fetch(`${OLLAMA_API}/api/version`, { signal: AbortSignal.timeout(2000) })).ok; } catch { return false; }
}

// macOS: Ollama.app in /Applications or ~/Applications (where this setup puts it), or Homebrew's ollama.
const MAC_OLLAMA_APP = path.join(os.homedir(), 'Applications', 'Ollama.app');

function ollamaExe() {
  const candidates = IS_MAC
    ? [path.join('/Applications', 'Ollama.app', 'Contents', 'Resources', 'ollama'),
      path.join(MAC_OLLAMA_APP, 'Contents', 'Resources', 'ollama'), '/opt/homebrew/bin/ollama', '/usr/local/bin/ollama']
    : [path.join(local, 'Programs', 'Ollama', 'ollama.exe'), path.join(process.env.ProgramFiles || '', 'Ollama', 'ollama.exe')];
  // Installed with winget, scoop or in another folder: whatever is on the PATH.
  for (const dir of (process.env.PATH || '').split(path.delimiter)) if (dir) candidates.push(path.join(dir, IS_MAC ? 'ollama' : 'ollama.exe'));
  return candidates.find((p) => fs.existsSync(p));
}

async function installOllama(step) {
  if (IS_MAC) {
    // The app, unzipped into ~/Applications (no admin rights); its server is started headless (startOllama).
    const zip = path.join(RUNTIME_DIR, 'Ollama-darwin.zip');
    fs.mkdirSync(RUNTIME_DIR, { recursive: true });
    await download(OLLAMA_URL, zip, (p) => step('Descargando Ollama (modelos de lenguaje en local)', p));
    step('Instalando Ollama', null);
    fs.mkdirSync(path.dirname(MAC_OLLAMA_APP), { recursive: true });
    await run('/usr/bin/ditto', ['-x', '-k', zip, path.dirname(MAC_OLLAMA_APP)]);
    fs.rmSync(zip, { force: true });
    return;
  }
  const installer = path.join(RUNTIME_DIR, 'OllamaSetup.exe');
  await download(OLLAMA_URL, installer, (p) => step('Descargando Ollama (modelos de lenguaje en local)', p));
  step('Instalando Ollama', null);
  await run(installer, ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-']);
  fs.rmSync(installer, { force: true });
}

/**
 * Starts Ollama's server if it is installed and not running; true once it answers. The Windows installer starts
 * Ollama at login, nothing does on a Mac (it runs headless): the app calls this on every start.
 */
async function startOllama(exe = ollamaExe()) {
  if (await ollamaUp()) return true;
  if (!exe) return false;
  spawn(exe, ['serve'], { detached: true, stdio: 'ignore', windowsHide: true }).unref();
  for (let i = 0; i < 60 && !(await ollamaUp()); i += 1) await new Promise((r) => setTimeout(r, 1000));
  return ollamaUp();
}

async function ensureOllama(step) {
  if (await ollamaUp()) return;
  let exe = ollamaExe();
  if (!exe) {
    await installOllama(step);
    exe = ollamaExe();
    if (!exe) throw new Error('Ollama no se ha instalado. Instálalo desde https://ollama.com y vuelve a intentarlo.');
  }
  if (!(await startOllama(exe))) throw new Error('Ollama no responde en el puerto 11434.');
}

async function pullModel(model, step) {
  const tags = await (await fetch(`${OLLAMA_API}/api/tags`)).json().catch(() => ({ models: [] }));
  if ((tags.models || []).some((m) => m.name === model || m.name === `${model}:latest`)) return;
  const res = await fetch(`${OLLAMA_API}/api/pull`, { method: 'POST', body: JSON.stringify({ model, stream: true }) });
  if (!res.ok) throw new Error(`Ollama no pudo descargar ${model}`);
  let buf = '';
  const dec = new TextDecoder();
  for await (const chunk of res.body) {
    buf += dec.decode(chunk, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!line) continue;
      const ev = JSON.parse(line);
      if (ev.error) throw new Error(`Ollama (${model}): ${ev.error}`);
      step(`Descargando el modelo ${model}`, ev.total ? Math.round(((ev.completed || 0) * 100) / ev.total) : null);
    }
  }
}

/** Python helper (backend/bootstrap.py); its JSON progress lines go to step(). Returns the last line. */
async function bootstrap(args, step) {
  let last = '';
  await run(pythonPath(), ['bootstrap.py', ...args], {
    cwd: backendDir(),
    onLine: (l) => {
      last = l;
      try { const ev = JSON.parse(l); if (ev.msg) step(ev.msg, ev.pct); } catch { /* plain output */ }
    },
  });
  return last;
}

// ---------- models: only the ones chosen on the setup screen are downloaded ----------
const catalog = () => JSON.parse(fs.readFileSync(path.join(backendDir(), 'models.json'), 'utf-8'));

/** NVIDIA memory in GB (0 without an NVIDIA GPU), read before Python exists. Async: it can take seconds. */
let vramCache = null;
function nvidiaVramGb() {
  if (vramCache) return vramCache;
  if (process.platform !== 'win32') return (vramCache = Promise.resolve(0));
  const exe = path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'nvidia-smi.exe');
  vramCache = new Promise((resolve) => {
    execFile(fs.existsSync(exe) ? exe : 'nvidia-smi', ['--query-gpu=memory.total', '--format=csv,noheader,nounits'],
      { windowsHide: true, timeout: 10000 }, (err, out) => {
        // "[N/A]" or other text on some drivers: only numbers count.
        const mb = err ? [] : String(out).split(/\s+/).map(Number).filter((n) => Number.isFinite(n) && n > 0);
        resolve(mb.length ? Math.max(...mb) / 1024 : 0);
      });
  });
  return vramCache;
}

const RAM_GB = os.totalmem() / 1024 ** 3;
const APPLE_SILICON = IS_MAC && (process.arch === 'arm64' || /apple/i.test(os.cpus()[0]?.model || ''));

/** Memory the language models can use, comparable to NVIDIA VRAM: on Apple Silicon Ollama uses the unified
 * memory, of which macOS lets the GPU take about two thirds (same rule as backend/hardware.py). */
const llmMemoryGb = (vram) => (APPLE_SILICON ? RAM_GB * 0.6 : vram);

/** Models that fit this computer (same rule as backend/models.py). */
function recommendedModels(vram) {
  const c = catalog();
  const mem = llmMemoryGb(vram);
  const pick = (items) => (items.find((m) => (m.min_vram || 0) <= mem) || items[items.length - 1]).id;
  // On a Mac Whisper runs on the CPU (faster-whisper has no Metal backend).
  const whisper = IS_MAC ? { whisper_model: 'small', final_model: RAM_GB >= 15 ? 'large-v3-turbo' : 'medium' } : {
    whisper_model: vram >= 4 ? 'large-v3-turbo' : 'small',
    final_model: vram >= 7 ? 'large-v3' : (vram >= 4 ? 'large-v3-turbo' : 'medium'),
  };
  return { llm_model: pick(c.llm), fast_llm_model: pick(c.fast_llm), ...whisper, final_pass: true };
}

/**
 * Installs everything. choices: {name, vault_path, startup, models: {llm_model, fast_llm_model, whisper_model,
 * final_model, final_pass}}. step(label, pct|null) reports progress; phase(n) marks which of the 4 phases runs.
 */
/**
 * The Windows proxy (as Chromium resolves it) for uv, pip and the Python downloads, which only read the
 * HTTPS_PROXY variable: without it they fail on corporate networks.
 */
async function applySystemProxy() {
  if (process.env.HTTPS_PROXY || process.env.https_proxy) return;
  try {
    const { session } = require('electron');
    const rule = await session.defaultSession.resolveProxy('https://pypi.org');
    const m = /PROXY\s+([^;\s]+)/i.exec(rule || '');
    if (m) {
      process.env.HTTPS_PROXY = process.env.HTTP_PROXY = `http://${m[1]}`;
      log(`proxy del sistema: ${m[1]}`);
    }
  } catch { /* no proxy information */ }
}

async function runSetup(choices, step, phase) {
  log(`=== setup ${app.getVersion()} ${JSON.stringify(choices)}`);
  await applySystemProxy();
  phase(0);
  const py = pythonPath();
  if (!fs.existsSync(py)) {
    const uv = await ensureUv(step);
    step('Preparando Python 3.12', null);
    // Bitakora's own Python: one installed by the user could be uninstalled later and break the app.
    await run(uv, ['venv', '--python', '3.12', '--python-preference', 'only-managed', '--seed', path.join(RUNTIME_DIR, 'python')], {
      env: { UV_PYTHON_INSTALL_DIR: path.join(RUNTIME_DIR, 'pythons') },
    });
  }
  const vram = await nvidiaVramGb();
  const gpu = vram >= 4; // CUDA: Windows with an NVIDIA card only
  const models = { ...recommendedModels(vram), ...(choices.models || {}) };
  step('Instalando los componentes de Bitakora (la primera vez tarda unos minutos)', null);
  await installPackages(gpu, step);

  phase(1);
  await ensureOllama(step);
  for (const m of [...new Set([models.llm_model, models.fast_llm_model, EMBED_MODEL])]) await pullModel(m, step);

  phase(2);
  const mem = llmMemoryGb(vram);
  const ctx = mem >= 11 ? 24576 : (mem >= 7 ? 16384 : 8192);
  await bootstrap(['settings', JSON.stringify({
    ...models, whisper_device: gpu ? 'cuda' : 'cpu', llm_ctx: ctx, user_name: choices.name || 'Yo', vault_path: choices.vault_path,
  })], step);
  await bootstrap(['models'], step);

  phase(3);
  // At login it starts in the tray / menu bar: --hidden on Windows, openAsHidden (and wasOpenedAtLogin) on macOS.
  if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: !!choices.startup, openAsHidden: true, args: ['--hidden'] });
  await bootstrap(['settings', JSON.stringify({ setup_done: true })], step);
  log('=== setup done');
}

// ---------- Python packages after an app update ----------
// A new version may need new or newer packages: what was installed is stamped with a hash of the requirement files.
const STAMP = path.join(RUNTIME_DIR, 'packages.json');

function requirementsDigest(cuda) {
  const h = require('crypto').createHash('sha256');
  for (const f of ['requirements.txt', ...(cuda ? ['requirements-cuda.txt'] : [])]) h.update(fs.readFileSync(path.join(backendDir(), f)));
  return h.digest('hex');
}

async function installPackages(cuda, step) {
  const uv = await ensureUv(step);
  const reqs = ['-r', 'requirements.txt', ...(cuda ? ['-r', 'requirements-cuda.txt'] : [])];
  await run(uv, ['pip', 'install', '--python', pythonPath(), ...reqs], {
    cwd: backendDir(), onLine: (l) => { if (/^(Downloading|Prepared|Installed|Resolved)/.test(l)) step(`Instalando componentes: ${l}`, null); },
  });
  fs.writeFileSync(STAMP, JSON.stringify({ cuda, digest: requirementsDigest(cuda), version: app.getVersion() }));
}

/** True when this version's requirements differ from what is installed (not for a developer's backend/.venv). */
function packagesOutdated() {
  if (pythonPath() !== RUNTIME_PYTHON || !fs.existsSync(pythonPath())) return false;
  try {
    const s = JSON.parse(fs.readFileSync(STAMP, 'utf-8'));
    return s.digest !== requirementsDigest(s.cuda);
  } catch {
    return true; // installed before stamps existed
  }
}

async function updatePackages(step) {
  await applySystemProxy();
  let cuda = readSettings().whisper_device === 'cuda';
  try { cuda = JSON.parse(fs.readFileSync(STAMP, 'utf-8')).cuda; } catch { /* no stamp yet: go by the settings */ }
  log(`=== updating packages for ${app.getVersion()}`);
  await installPackages(cuda, step);
}

// ---------- what this computer already has (nothing is downloaded twice) ----------
async function ollamaModels() {
  try {
    const tags = await (await fetch(`${OLLAMA_API}/api/tags`, { signal: AbortSignal.timeout(3000) })).json();
    return (tags.models || []).flatMap((m) => [m.name, m.name.replace(/:latest$/, '')]);
  } catch { return null; } // Ollama not running
}

/** Whisper models already in the Hugging Face cache (faster-whisper downloads them there). */
function whisperCached(ids) {
  const hub = process.env.HF_HUB_CACHE
    || path.join(process.env.HF_HOME || path.join(os.homedir(), '.cache', 'huggingface'), 'hub');
  let dirs = [];
  try { dirs = fs.readdirSync(hub); } catch { /* no cache yet */ }
  const has = (id) => dirs.some((d) => d.endsWith(`--faster-whisper-${id}`)
    && fs.existsSync(path.join(hub, d, 'snapshots')) && fs.readdirSync(path.join(hub, d, 'snapshots')).length > 0);
  return Object.fromEntries(ids.map((id) => [id, has(id)]));
}

/** Defaults shown on the setup screen, before anything is installed, plus what is already on this computer. */
async function defaults() {
  const docs = app.getPath('documents');
  const vram = await nvidiaVramGb();
  const c = catalog();
  let installed = await ollamaModels();
  const running = installed !== null;
  const ollamaExeFound = !!ollamaExe();
  return {
    name: os.userInfo().username, vault_path: path.join(docs, 'Bitakora'), startup: true, log: SETUP_LOG,
    catalog: c, vram_gb: Math.round(vram * 10) / 10, models: recommendedModels(vram),
    mac: IS_MAC, ram_gb: Math.round(RAM_GB),
    have: {
      python: fs.existsSync(pythonPath()),
      ollama: running || ollamaExeFound,
      ollama_running: running,
      ollama_models: installed || [],
      whisper: whisperCached(c.whisper.map((m) => m.id)),
    },
  };
}

module.exports = {
  stopChildren, needsSetup, runSetup, defaults, pythonPath, backendDir, audiotapPath, packagesOutdated, updatePackages,
  startOllama, DATA_DIR,
};
