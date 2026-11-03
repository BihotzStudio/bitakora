const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('setup', {
  defaults: () => ipcRenderer.invoke('setup-defaults'),
  pickFolder: (current) => ipcRenderer.invoke('setup-pick-folder', current),
  start: (choices) => ipcRenderer.invoke('setup-start', choices),
  update: () => ipcRenderer.invoke('update-run'),
  skipUpdate: () => ipcRenderer.invoke('update-skip'),
  onStep: (cb) => ipcRenderer.on('setup-step', (_e, s) => cb(s)),
  onPhase: (cb) => ipcRenderer.on('setup-phase', (_e, n) => cb(n)),
});
