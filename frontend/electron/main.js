// Electron main process for the Jarvis HUD.
//
// Hardened defaults:
//   * contextIsolation: true   — renderer never sees Node primitives
//   * sandbox: true            — Chromium sandbox for the renderer
//   * nodeIntegration: false   — `require` is unreachable from the page
//   * webSecurity: true        — keep CSP / same-origin enforcement on
//
// The main process is the only place that talks to the OS keychain (via the
// FastAPI backend) and brokers access for the renderer through the
// `preload.js` contextBridge.

import { app, BrowserWindow, shell, ipcMain, dialog } from 'electron';
import { spawn } from 'node:child_process';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const VITE_DEV_URL = process.env.JARVIS_VITE_URL || null;
const BACKEND_HOST = process.env.JARVIS_BACKEND_HOST || '127.0.0.1';
const BACKEND_PORT = Number(process.env.JARVIS_BACKEND_PORT || 8000);
const BACKEND_BASE = `http://${BACKEND_HOST}:${BACKEND_PORT}`;

let backendProc = null;
let mainWindow = null;

function startBackendIfRequested() {
  if (!process.env.JARVIS_AUTOSTART_BACKEND) return;
  const projectRoot = path.resolve(__dirname, '..', '..');
  const venvPy = path.join(projectRoot, '.venv', 'bin', 'python');
  const py = process.env.JARVIS_PYTHON || venvPy;
  backendProc = spawn(
    py,
    ['-m', 'uvicorn', 'backend.main:app', '--host', BACKEND_HOST, '--port', String(BACKEND_PORT)],
    {
      cwd: projectRoot,
      stdio: 'inherit',
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
    },
  );
  backendProc.on('exit', (code) => {
    console.log(`[jarvis] backend exited with code ${code}`);
    backendProc = null;
  });
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 720,
    backgroundColor: '#000308',
    titleBarStyle: 'hiddenInset',
    vibrancy: 'ultra-dark',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      spellcheck: false,
    },
  });

  // Disable navigation outside the renderer entry point — defence against
  // accidental link clicks redirecting the app to a remote origin.
  mainWindow.webContents.on('will-navigate', (event, url) => {
    const allowed = VITE_DEV_URL ? [VITE_DEV_URL] : [];
    if (!allowed.includes(url)) {
      event.preventDefault();
      shell.openExternal(url).catch(() => {});
    }
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url).catch(() => {});
    return { action: 'deny' };
  });

  if (VITE_DEV_URL) {
    mainWindow.loadURL(VITE_DEV_URL);
  } else {
    mainWindow.loadFile(path.join(__dirname, '..', 'dist', 'index.html'));
  }
}

// IPC allow-list. Renderer messages outside this set are dropped.
const IPC_HANDLERS = {
  'app:getBackendBase': () => BACKEND_BASE,
  'app:getPlatform': () => process.platform,
  'app:openExternal': async (_evt, url) => {
    if (typeof url !== 'string') return false;
    if (!/^https?:\/\//i.test(url)) return false;
    await shell.openExternal(url);
    return true;
  },
  'app:notify': (_evt, payload) => {
    if (!mainWindow) return false;
    if (typeof payload?.title !== 'string' || typeof payload?.body !== 'string') return false;
    dialog.showMessageBox(mainWindow, {
      type: 'info',
      title: payload.title.slice(0, 80),
      message: payload.body.slice(0, 280),
      buttons: ['OK'],
    });
    return true;
  },
};

for (const [channel, handler] of Object.entries(IPC_HANDLERS)) {
  ipcMain.handle(channel, handler);
}

app.whenReady().then(() => {
  startBackendIfRequested();
  createWindow();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

app.on('before-quit', () => {
  if (backendProc) {
    try {
      backendProc.kill('SIGTERM');
    } catch {
      // ignore — process may already be gone
    }
  }
});

// Hard-disable a couple of features Jarvis must never use.
app.commandLine.appendSwitch('disable-features', 'OutOfBlinkCors,SpeechSynthesis');
app.disableHardwareAcceleration = false; // keep GPU on for Three.js
