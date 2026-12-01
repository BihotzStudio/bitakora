const { contextBridge, ipcRenderer } = require('electron');

// html.platform-darwin / platform-win32: the window controls sit in different corners (styles.css).
window.addEventListener('DOMContentLoaded', () => document.documentElement.classList.add(`platform-${process.platform}`));

contextBridge.exposeInMainWorld('desktop', {
  platform: process.platform,
  focus: () => ipcRenderer.invoke('focus'),
  openExternal: (url) => ipcRenderer.invoke('open-external', url),
  // Token for the local API (see main.cjs).
  apiToken: ipcRenderer.sendSync('api-token'),
  // A new version was downloaded in the background: it installs when the app closes, or now on request.
  updateState: () => ipcRenderer.invoke('update-state'),
  installUpdate: () => ipcRenderer.invoke('update-install'),
  onUpdateReady: (cb) => {
    const listener = (_e, version) => cb(version);
    ipcRenderer.on('update-ready', listener);
    return () => ipcRenderer.removeListener('update-ready', listener);
  },
  // The local engine could not start or keeps crashing.
  onBackendDown: (cb) => {
    const listener = (_e, msg) => cb(msg);
    ipcRenderer.on('backend-down', listener);
    return () => ipcRenderer.removeListener('backend-down', listener);
  },
  // The floating button asks the app to start taking notes for the current call.
  onTakeNotes: (cb) => {
    const listener = (_e, call) => cb(call);
    ipcRenderer.on('take-notes', listener);
    return () => ipcRenderer.removeListener('take-notes', listener);
  },
});
