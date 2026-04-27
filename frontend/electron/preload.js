// Preload script — the only bridge between the sandboxed renderer and the
// Electron main process. Only the explicitly exposed API surface is reachable
// from the page.
//
// SECURITY:
//   * contextBridge.exposeInMainWorld is the *single* boundary.
//   * Every IPC channel is a string literal; renderer cannot inject names.
//   * All payloads are validated on both sides; type-mismatched calls
//     throw before crossing the boundary.

const { contextBridge, ipcRenderer } = require('electron');

const ALLOWED = new Set([
  'app:getBackendBase',
  'app:getPlatform',
  'app:openExternal',
  'app:notify',
]);

function safeInvoke(channel, ...args) {
  if (!ALLOWED.has(channel)) {
    return Promise.reject(new Error(`Channel not allowed: ${channel}`));
  }
  return ipcRenderer.invoke(channel, ...args);
}

contextBridge.exposeInMainWorld('jarvis', {
  getBackendBase: () => safeInvoke('app:getBackendBase'),
  getPlatform: () => safeInvoke('app:getPlatform'),
  openExternal: (url) => {
    if (typeof url !== 'string') return Promise.reject(new Error('url must be a string'));
    return safeInvoke('app:openExternal', url);
  },
  notify: (title, body) => {
    if (typeof title !== 'string' || typeof body !== 'string') {
      return Promise.reject(new Error('title and body must be strings'));
    }
    return safeInvoke('app:notify', { title, body });
  },
});
